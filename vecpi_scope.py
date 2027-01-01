#!/usr/bin/env python3
"""
vecpi_scope.py — PiScope Live CRT Oscilloscope & Curved Vector Visualizer (SDK v1.6.0 Fast Curves)
Streams continuous fast-curve splines (SCS) to piscope.um2 + mirrors to 1080p HDMI TV & /mirror!
"""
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
_vec_in = {"jx": 0, "jy": 0}
_t0 = time.monotonic()
_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PISCOPE", "bot": "", "ts": 0.0}
_radio_lock = threading.Lock()
_radio_proc = None
_radio_url = ""


def _sync_bt_radio(want_url: str):
    """Play or stop live Internet Radio directly on paired Bluetooth / ALSA speaker via mpg123."""
    global _radio_proc, _radio_url
    if not scope_state.get("bt_radio", True) or not shutil.which("mpg123"):
        want_url = ""
    with _radio_lock:
        if want_url == _radio_url and (_radio_proc is None or _radio_proc.poll() is None):
            return
        if _radio_proc is not None:
            try:
                os.killpg(_radio_proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    _radio_proc.kill()
                except Exception:
                    pass
            try:
                _radio_proc.wait(timeout=0.5)
            except Exception:
                pass
            _radio_proc = None
        if not want_url:
            try:
                subprocess.run(["pkill", "-9", "mpg123"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
        _radio_url = want_url
        if want_url:
            try:
                _radio_proc = subprocess.Popen(
                    ["mpg123", "-q", "-b", "1024", "--preload", "0.25", want_url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                _radio_proc = None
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
        # Dual layered 3D rotating Lissajous fast curves!
        ph1 = t * 1.15
        pts1 = []
        pts2 = []
        for i in range(41):
            a = (i / 40.0) * 2.0 * math.pi
            x1 = 88.0 * pulse * math.sin(fa * a + ph1)
            y1 = 76.0 * pulse * math.sin(fb * a) + 6.0
            pts1.append((int(x1), int(y1)))
            x2 = 58.0 * math.sin(fa * a + ph1 + 0.7)
            y2 = 50.0 * math.sin(fb * a + 0.4) + 6.0
            pts2.append((int(x2), int(y2)))
        splines.append((122, pts1))
        splines.append((66, pts2))

    elif mode == "SCOPE WAVE":
        # Classic Tektronix CRT reticle + dual curved stereo waveforms!
        segs.append((-108, 6, 108, 6, 30))
        segs.append((0, -76, 0, 88, 30))
        for gx in (-72, -36, 36, 72):
            segs.append((gx, 2, gx, 10, 34))
        pts_l, pts_r = [], []
        for i in range(40):
            u = i / 39.0
            x = -106.0 + u * 212.0
            env = math.sin(u * math.pi)
            yl = 42.0 + env * (28.0 * math.sin(u * fa * 6.0 + t * 4.5) + 12.0 * math.sin(u * fb * 11.0 - t * 3.1)) * pulse
            yr = -30.0 + env * (26.0 * math.cos(u * fb * 5.5 - t * 4.0) + 12.0 * math.sin(u * fa * 9.0 + t * 2.6)) * pulse
            pts_l.append((int(x), int(max(-78, min(90, yl)))))
            pts_r.append((int(x), int(max(-78, min(90, yr)))))
        splines.append((122, pts_l))
        splines.append((94, pts_r))

    elif mode == "RADIAL":
        # Blooming curved circular audio flower!
        k1 = max(2, int(round(fa)) + 2)
        k2 = max(3, int(round(fb)) + 3)
        pts1, pts2 = [], []
        for i in range(41):
            a = (i / 40.0) * 2.0 * math.pi
            r1 = (54.0 + 26.0 * math.sin(k1 * a + t * 2.2) * beat) * pulse
            r2 = (30.0 + 16.0 * math.cos(k2 * a - t * 2.9))
            pts1.append((int(r1 * math.cos(a)), int(r1 * math.sin(a) + 6.0)))
            pts2.append((int(r2 * math.cos(a)), int(r2 * math.sin(a) + 6.0)))
        splines.append((122, pts1))
        splines.append((74, pts2))

    elif mode == "SPIROGRAPH":
        # Morphing hypotrochoid mandala in one continuous fast curve!
        R = 54.0
        r = 16.0 + 10.0 * math.sin(t * 0.35)
        d = 28.0 + 14.0 * math.cos(t * 0.48)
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
            amp = (22.0 + layer * 8.0) * pulse
            y_off = -34.0 + layer * 24.0
            for i in range(32):
                u = i / 31.0
                x = -104.0 + u * 208.0
                y = y_off + amp * math.sin(u * fa * 3.8 + ph) * math.sin(u * math.pi)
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


def _worker():
    while True:
        if time.monotonic() - _last_hb < 3.0:
            scope_state["active"] = True
            _sync_bt_radio(scope_state["stream_url"])
            try:
                _render_frame()
            except Exception:
                pass
            time.sleep(0.042)  # ~24 fps smooth oscilloscope curves!
        else:
            scope_state["active"] = False
            _sync_bt_radio("")
            time.sleep(0.4)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb
    if line.startswith("SC_IN "):
        _last_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 6:
            _vec_in["jx"] = int(parts[1])
            _vec_in["jy"] = int(parts[2])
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
    threading.Thread(target=_worker, daemon=True).start()
