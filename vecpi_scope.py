#!/usr/bin/env python3
"""
vecpi_scope.py — PiScope Live CRT Oscilloscope & Curved Vector Visualizer (SDK v1.6.0 Fast Curves)
Streams continuous fast-curve splines (SCS) to piscope.um2 + mirrors to 1080p HDMI TV & /mirror!
"""
import array
from collections import deque
import math
import os
import shutil
import signal
import subprocess
import threading
import time

MODES = ["LISSAJOUS", "SCOPE WAVE", "RADIAL", "SPIROGRAPH", "RIBBONS"]
STATIONS = [
    {"id": "SYNTH",  "name": "NIGHTRIDE FM",  "url": "https://stream.nightride.fm/nightride.mp3",      "bpm": 118.0},
    {"id": "GROOVE", "name": "GROOVE SALAD",  "url": "https://ice2.somafm.com/groovesalad-128-mp3",    "bpm": 102.0},
    {"id": "DEFCON", "name": "DEF CON RADIO", "url": "https://ice2.somafm.com/defcon-128-mp3",         "bpm": 128.0},
    {"id": "SPACE",  "name": "DEEP SPACE 1",  "url": "https://ice2.somafm.com/deepspaceone-128-mp3",   "bpm": 82.0},
    {"id": "DEMO",   "name": "DEMO OSCILL.",  "url": "",                                                "bpm": 112.0},
]

scope_state = {
    "active": False,
    "mode": MODES[0],
    "mode_idx": 0,
    "station": STATIONS[0]["name"],
    "station_idx": 0,
    "stream_url": STATIONS[0]["url"],
    "auto_morph": True,
    "bt_radio": True,
    "freq_a": 3.0,
    "freq_b": 2.0,
}

_serial_write = None
_last_hb = 0.0
_pegged_since = 0.0
_vec_in = {"jx": 0, "jy": 0}
_t0 = time.monotonic()
_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PISCOPE", "bot": "", "ts": 0.0}
_radio_lock = threading.Lock()
_radio_proc = None
_aplay_proc = None
_radio_url = ""
_radio_ver = 0
_aud_lock = threading.Lock()
_aud_live = False
_aud_ts = 0.0
_aud_rms = 0.0
_aud_kick = 0.0
_aud_hi = 0.0
_aud_wave = [0.0] * 40
_aud_ring = deque(maxlen=40)  # ~1.8s history for Bluetooth A2DP latency sync
BT_AUDIO_DELAY_S = 0.62       # Matches aplay + bluealsa + BT speaker buffer (~620ms)


def _kill_proc_tree(proc):
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=0.4)
    except Exception:
        pass


def _audio_tee_thread(my_ver: int, mproc, aproc):
    """Read live 22050Hz 16-bit PCM from mpg123 -> low-pass bass/kick/waveform + BT delay ring -> aplay!"""
    global _aud_live, _aud_ts, _aud_rms, _aud_kick, _aud_hi, _aud_wave
    avg_bass = 0.06
    peak_rms = 0.15
    lp = 0.0  # 1-pole low-pass state (~180 Hz bass isolator at 22050 Hz)
    chunk_bytes = 2048  # 1024 samples (~46.4ms = 21.5 Hz)
    try:
        while my_ver == _radio_ver:
            raw = mproc.stdout.read(chunk_bytes)
            if not raw:
                break
            try:
                aproc.stdin.write(raw)
                aproc.stdin.flush()
            except Exception:
                break
            n = len(raw) // 2
            if n < 40:
                continue
            samples = array.array("h")
            samples.frombytes(raw[: n * 2])
            # Extract real <180Hz bass energy, overall RMS, high-freq sparkle, and zero-crossing triggered waveform
            sq_sum = 0.0
            bass_sq = 0.0
            diff_sum = 0.0
            prev = samples[0] / 32768.0
            for i in range(0, n, 2):
                v = samples[i] / 32768.0
                lp += 0.10 * (v - lp)  # ~180 Hz low-pass filter
                sq_sum += v * v
                bass_sq += lp * lp
                diff_sum += abs(v - prev)
                prev = v
            cnt = max(1, (n + 1) // 2)
            rms = math.sqrt(sq_sum / cnt)
            bass = math.sqrt(bass_sq / cnt)
            hi = min(1.0, (diff_sum / cnt) * 3.5)

            # Auto-gain (AGC) so chill tracks (Groove Salad) & loud tracks (Nightride) both punch clearly!
            peak_rms = max(rms, peak_rms * 0.985, 0.05)
            norm_rms = min(1.0, rms / peak_rms)
            avg_bass = avg_bass * 0.86 + bass * 0.14
            bass_ratio = (bass - avg_bass * 0.82) / max(0.025, avg_bass)
            kick = max(0.0, min(1.8, bass_ratio * 1.45))

            # Rising zero-crossing trigger for rock-steady Scope Wave oscilloscope trace
            trig = 0
            limit = max(1, n - 160)
            for i in range(1, limit):
                if samples[i - 1] <= 0 and samples[i] > 0:
                    trig = i
                    break
            wave = []
            step = max(1, min(4, (n - trig) // 40))
            inv_gain = 1.0 / max(0.08, peak_rms * 1.6)
            for i in range(40):
                idx = trig + i * step
                v = (samples[idx] / 32768.0) * inv_gain if idx < n else 0.0
                wave.append(max(-1.0, min(1.0, v)))

            now = time.monotonic()
            with _aud_lock:
                _aud_live = True
                _aud_ts = now
                _aud_rms = norm_rms
                _aud_kick = kick
                _aud_hi = hi
                _aud_wave = wave
                _aud_ring.append((now, norm_rms, kick, hi, wave))
    except Exception:
        pass
    finally:
        with _aud_lock:
            if my_ver == _radio_ver:
                _aud_live = False
                _aud_ring.clear()


def _sync_bt_radio(want_url: str):
    """Play live Internet Radio on paired Bluetooth/ALSA speaker via mpg123 -> real-time PCM analyzer -> aplay."""
    global _radio_proc, _aplay_proc, _radio_url, _radio_ver, _aud_live
    if not scope_state.get("bt_radio", True) or not shutil.which("mpg123"):
        want_url = ""
    with _radio_lock:
        if want_url == _radio_url and (_radio_proc is None or _radio_proc.poll() is None):
            return
        _radio_ver += 1
        my_ver = _radio_ver
        _kill_proc_tree(_radio_proc)
        _kill_proc_tree(_aplay_proc)
        _radio_proc = None
        _aplay_proc = None
        with _aud_lock:
            _aud_live = False
        if not want_url:
            for pname in ("mpg123", "aplay"):
                try:
                    subprocess.run(["pkill", "-9", pname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass
        _radio_url = want_url
        if want_url:
            try:
                mproc = subprocess.Popen(
                    ["mpg123", "-q", "-b", "1024", "--preload", "0.25", "-r", "22050", "-m", "-s", want_url],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                aproc = subprocess.Popen(
                    ["aplay", "-q", "-f", "S16_LE", "-r", "22050", "-c", "1"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                _radio_proc = mproc
                _aplay_proc = aproc
                threading.Thread(target=_audio_tee_thread, args=(my_ver, mproc, aproc), daemon=True).start()
            except Exception:
                _radio_proc = None
                _aplay_proc = None
                _radio_url = ""


def get_mirror_frame() -> dict:
    with _frame_lock:
        return {
            "active": scope_state["active"],
            "mode": scope_state["mode"],
            "station": scope_state["station"],
            "segs": list(_last_frame["segs"]),
            "pins": [],
            "top": _last_frame["top"],
            "bot": _last_frame["bot"],
        }


def _render_frame():
    t = time.monotonic() - _t0
    st = STATIONS[scope_state["station_idx"]]
    bpm = st["bpm"]
    now = time.monotonic()
    with _aud_lock:
        live_aud = _aud_live and (now - _aud_ts < 0.8)
        a_rms = _aud_rms
        a_kick = _aud_kick
        a_hi = _aud_hi
        a_wave = list(_aud_wave)
        if live_aud and _aud_ring:
            target_ts = now - BT_AUDIO_DELAY_S
            # Pick the PCM frame closest to what is ACTUALLY playing out of the BT speaker right now!
            best = _aud_ring[0]
            for item in _aud_ring:
                if item[0] <= target_ts:
                    best = item
                else:
                    break
            _, a_rms, a_kick, a_hi, w_ref = best
            a_wave = list(w_ref)

    scope_state["audio_live"] = live_aud
    scope_state["audio_level"] = round(a_rms, 2) if live_aud else 0.0
    scope_state["audio_kick"] = round(a_kick, 2) if live_aud else 0.0

    if live_aud:
        # Dramatic real-time bass-kick & loudness pump synchronized to BT speaker latency!
        beat = min(1.6, 0.15 + a_rms * 0.65 + a_kick * 0.85)
        pulse = 0.54 + a_rms * 0.36 + a_kick * 0.42
    else:
        beat = 0.5 + 0.5 * math.sin(t * (bpm / 60.0) * math.pi)
        pulse = 0.85 + 0.22 * (beat ** 2)

    # Apply joystick harmonic bending
    jx, jy = _vec_in["jx"], _vec_in["jy"]
    if abs(jx) > 25:
        scope_state["auto_morph"] = False
        scope_state["freq_a"] = max(1.0, min(7.0, scope_state["freq_a"] + (jx / 127.0) * 0.04))
    if abs(jy) > 25:
        scope_state["auto_morph"] = False
        scope_state["freq_b"] = max(1.0, min(7.0, scope_state["freq_b"] + (jy / 127.0) * 0.04))

    if scope_state["auto_morph"]:
        fa = 2.0 + 2.0 * (0.5 + 0.5 * math.sin(t * 0.17))
        fb = 1.5 + 2.5 * (0.5 + 0.5 * math.cos(t * 0.13))
        scope_state["freq_a"] = round(fa, 2)
        scope_state["freq_b"] = round(fb, 2)
    else:
        fa = scope_state["freq_a"]
        fb = scope_state["freq_b"]

    splines = []   # list of (inten, [(x, y), ...])
    segs = []      # subtle reticle / mirror segs
    mode = scope_state["mode"]

    if mode == "LISSAJOUS":
        # Dual layered 3D rotating Lissajous fast curves reactive to live bass & treble!
        ph1 = t * 1.15 + (a_hi * 1.2 if live_aud else 0.0)
        pts1 = []
        pts2 = []
        for i in range(41):
            a = (i / 40.0) * 2.0 * math.pi
            w_mod = (1.0 + a_wave[i % 40] * 0.38) if live_aud else 1.0
            x1 = max(-110, min(110, 82.0 * pulse * w_mod * math.sin(fa * a + ph1)))
            y1 = max(-76, min(88, 70.0 * pulse * w_mod * math.sin(fb * a) + 6.0))
            pts1.append((int(x1), int(y1)))
            x2 = max(-108, min(108, 54.0 * pulse * math.sin(fa * a + ph1 + 0.7)))
            y2 = max(-76, min(88, 46.0 * pulse * math.sin(fb * a + 0.4) + 6.0))
            pts2.append((int(x2), int(y2)))
        splines.append((122, pts1))
        splines.append((66, pts2))

    elif mode == "SCOPE WAVE":
        # Classic Tektronix CRT reticle + REAL LIVE AUDIO WAVEFORM!
        segs.append((-108, 6, 108, 6, 30))
        segs.append((0, -76, 0, 88, 30))
        for gx in (-72, -36, 36, 72):
            segs.append((gx, 2, gx, 10, 34))
        pts_l, pts_r = [], []
        for i in range(40):
            u = i / 39.0
            x = -106.0 + u * 212.0
            env = math.sin(u * math.pi)
            if live_aud:
                # Top trace: raw real-time music waveform; bottom trace: bass-reactive mirror!
                yl = 34.0 + a_wave[i] * 78.0 * (0.75 + a_kick * 0.45)
                yr = -30.0 - a_wave[39 - i] * 54.0 * (0.65 + a_rms * 0.6)
            else:
                yl = 42.0 + env * (28.0 * math.sin(u * fa * 6.0 + t * 4.5) + 12.0 * math.sin(u * fb * 11.0 - t * 3.1)) * pulse
                yr = -30.0 + env * (26.0 * math.cos(u * fb * 5.5 - t * 4.0) + 12.0 * math.sin(u * fa * 9.0 + t * 2.6)) * pulse
            pts_l.append((int(x), int(max(-78, min(90, yl)))))
            pts_r.append((int(x), int(max(-78, min(90, yr)))))
        splines.append((122, pts_l))
        splines.append((94, pts_r))

    elif mode == "RADIAL":
        # Blooming curved circular audio flower driven by real live drum/bass kicks!
        k1 = max(2, int(round(fa)) + 2)
        k2 = max(3, int(round(fb)) + 3)
        pts1, pts2 = [], []
        for i in range(41):
            a = (i / 40.0) * 2.0 * math.pi
            w_rad = (a_wave[i % 40] * 28.0) if live_aud else 0.0
            r1 = max(14.0, min(84.0, (48.0 + 24.0 * math.sin(k1 * a + t * 2.2) * beat + w_rad) * pulse))
            r2 = max(10.0, min(64.0, (28.0 + 16.0 * math.cos(k2 * a - t * 2.9)) * (0.75 + 0.45 * beat)))
            pts1.append((int(r1 * math.cos(a)), int(max(-76, min(88, r1 * math.sin(a) + 6.0)))))
            pts2.append((int(r2 * math.cos(a)), int(max(-76, min(88, r2 * math.sin(a) + 6.0)))))
        splines.append((122, pts1))
        splines.append((74, pts2))

    elif mode == "SPIROGRAPH":
        # Morphing hypotrochoid mandala expanding & spinning to real bass kicks!
        R = 46.0 * pulse
        r = 14.0 + 9.0 * math.sin(t * 0.35 + (a_kick * 0.8 if live_aud else 0.0))
        d = (24.0 + 14.0 * math.cos(t * 0.48)) * pulse
        pts = []
        for i in range(45):
            a = (i / 44.0) * 4.0 * math.pi + t * 0.6
            x = (R - r) * math.cos(a) + d * math.cos(((R - r) / max(4.0, r)) * a)
            y = (R - r) * math.sin(a) - d * math.sin(((R - r) / max(4.0, r)) * a) + 6.0
            pts.append((int(max(-108, min(108, x))), int(max(-78, min(90, y)))))
        splines.append((120, pts))

    else:  # RIBBONS
        for layer in range(4):
            pts = []
            ph = t * (2.2 + layer * 0.45) + layer * 1.1
            amp = (18.0 + layer * 7.0) * pulse
            y_off = -34.0 + layer * 24.0
            for i in range(32):
                u = i / 31.0
                x = -104.0 + u * 208.0
                w_off = (a_wave[(i * 40 // 32) % 40] * (22.0 + layer * 8.0)) if live_aud else 0.0
                y = y_off + amp * math.sin(u * fa * 3.8 + ph) * math.sin(u * math.pi) + w_off
                pts.append((int(x), int(max(-78, min(90, y)))))
            splines.append((60 + layer * 20, pts))

    # Build mirror segments (for 1080p HDMI TV & /mirror)
    mirror_segs = list(segs)
    for inten, pts in splines:
        for i in range(len(pts) - 1):
            mirror_segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], inten))

    top = f"{mode[:14]}"
    morph_tag = "AUTO" if scope_state["auto_morph"] else "HOLD"
    bot = f"{st['name'][:13]}  {morph_tag}"
    with _frame_lock:
        _last_frame["segs"] = mirror_segs
        _last_frame["top"] = top[:25]
        _last_frame["bot"] = bot[:25]
        _last_frame["ts"] = time.monotonic()

    # Stream compact SDK v1.6.0 SCS splines + SCB segs to piscope.um2
    out = ["SC_CLR\n"]
    for inten, pts in splines[:12]:
        hx = "".join(f"{max(-116, min(116, px)) & 0xFF:02X}{max(-96, min(100, py)) & 0xFF:02X}" for px, py in pts[:48])
        out.append(f"SCS {int(inten) & 0xFF:02X}{hx}\n")
    if segs:
        chunk = []
        for x0, y0, x1, y1, inten in segs[:80]:
            chunk.append(f"{x0 & 0xFF:02X}{y0 & 0xFF:02X}{x1 & 0xFF:02X}{y1 & 0xFF:02X}{inten & 0xFF:02X}")
            if len(chunk) == 11:
                out.append("SCB " + "".join(chunk) + "\n")
                chunk.clear()
        if chunk:
            out.append("SCB " + "".join(chunk) + "\n")
    out.append(f"SC_TOP {top[:25]}\n")
    out.append(f"SC_BOT {bot[:25]}\n")
    out.append("SC_END\n")
    if _serial_write:
        _serial_write("".join(out))


def _audio_watchdog():
    """Independent thread so Bluetooth radio ALWAYS stops within 1.5s of exiting PiScope OR turning off Vectrex."""
    while True:
        now = time.monotonic()
        vectrex_off = (_pegged_since > 0.0 and (now - _pegged_since) > 2.5)
        if (now - _last_hb < 1.5) and not vectrex_off:
            scope_state["active"] = True
            _sync_bt_radio(scope_state["stream_url"])
        else:
            scope_state["active"] = False
            _sync_bt_radio("")
        time.sleep(0.25)


def _worker():
    while True:
        if time.monotonic() - _last_hb < 1.5:
            try:
                _render_frame()
            except Exception:
                pass
            time.sleep(0.042)  # ~24 fps smooth oscilloscope curves!
        else:
            time.sleep(0.3)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb, _pegged_since
    if line.startswith("SC_IN "):
        now = time.monotonic()
        _last_hb = now
        parts = line.split()
        if len(parts) >= 6:
            jx, jy = int(parts[1]), int(parts[2])
            _vec_in["jx"] = jx
            _vec_in["jy"] = jy
            # Unpowered Vectrex (while UVMC2 is 5V back-powered by Pi) pegs floating joystick at (127, 127)
            if jx == 127 and jy == 127:
                if _pegged_since == 0.0:
                    _pegged_since = now
            else:
                _pegged_since = 0.0
            if int(parts[3]):  # B1 -> next visualizer mode
                scope_state["mode_idx"] = (scope_state["mode_idx"] + 1) % len(MODES)
                scope_state["mode"] = MODES[scope_state["mode_idx"]]
            if int(parts[4]):  # B2 -> next station
                scope_state["station_idx"] = (scope_state["station_idx"] + 1) % len(STATIONS)
                st = STATIONS[scope_state["station_idx"]]
                scope_state["station"] = st["name"]
                scope_state["stream_url"] = st["url"]
            if int(parts[5]):  # B3 -> toggle auto-morph
                scope_state["auto_morph"] = not scope_state["auto_morph"]
        return True
    return False


def update_config(data: dict) -> dict:
    if "mode_idx" in data:
        idx = int(data["mode_idx"]) % len(MODES)
        scope_state["mode_idx"] = idx
        scope_state["mode"] = MODES[idx]
    if "station_idx" in data:
        idx = int(data["station_idx"]) % len(STATIONS)
        scope_state["station_idx"] = idx
        scope_state["station"] = STATIONS[idx]["name"]
        scope_state["stream_url"] = STATIONS[idx]["url"]
    if "auto_morph" in data:
        scope_state["auto_morph"] = bool(data["auto_morph"])
    return {"ok": True, "scope": scope_state}


def start(serial_write_fn):
    global _serial_write
    _serial_write = serial_write_fn
    threading.Thread(target=_audio_watchdog, daemon=True).start()
    threading.Thread(target=_worker, daemon=True).start()
