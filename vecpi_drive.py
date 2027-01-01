#!/usr/bin/env python3
"""
vecpi_drive.py — Raspberry Pi Zero 2 W Companion Engine for Vector Drive Pi
Adds 4 Pi-powered superpowers to Vector Drive on 1982 Vectrex + UVMC2:
  1. Wireless Bluetooth DualShock 4 / DualSense / Xbox controller + Rumble + LED Lightbar
  2. 2-Player Online Head-to-Head Racing (Cloudflare Workers /drive/ws?room=XXXX)
  3. Global Leaderboard + #1 World-Record Ghost Car Replay (/drive/leaderboard)
  5. Arcade Voice Callouts (espeak-ng) + OutRun Synthwave Bassline (aplay / BT speaker)
"""
import asyncio
import fcntl
import glob
import json
import math
import os
import struct
import subprocess
import threading
import time
import urllib.request
import wave

try:
    import websockets
except ImportError:
    websockets = None

DRIVE_WS_BASE = "wss://veccam-relay.jmp4me.workers.dev/drive/ws"
DRIVE_LB_URL  = "https://veccam-relay.jmp4me.workers.dev/drive/leaderboard"
SYNTH_WAV     = "/tmp/vecdrive_synth.wav"

drive_state = {
    "pad_name": "None (pair BT controller)",
    "pad_connected": False,
    "room": "1234",
    "online_2p": False,
    "peers": 0,
    "player_name": "VECPI",
    "voice_on": True,
    "voice_seq": 0,
    "voice_text": "",
    "music_on": False,
    "top_score": 0,
    "top_name": "---",
    "ghost_pts": 0,
    "leaderboard": [],
    "live_active": False,
    "live_x": 0,
    "live_dist": 0,
    "live_speed": 0,
    "live_stage": 1,
    "live_zone": "Coastal Highway",
    "live_evt": "",
    "live_evt_ts": 0.0,
    "live_rival_x": 0,
    "live_rival_dz": 9999,
}

_last_drv_hb = 0.0
_ZONES = ["Coastal Highway", "Desert Canyon", "Neon City", "Alpine Pass", "Midnight Tunnel"]

def get_mirror_state() -> dict:
    active = (time.monotonic() - _last_drv_hb) < 3.5
    drive_state["live_active"] = active
    return {
        "active": active,
        "x": drive_state["live_x"],
        "dist": drive_state["live_dist"],
        "speed": drive_state["live_speed"],
        "stage": drive_state["live_stage"],
        "zone": drive_state["live_zone"],
        "evt": drive_state["live_evt"] if (time.monotonic() - drive_state["live_evt_ts"] < 1.8) else "",
        "rival_x": drive_state["live_rival_x"],
        "rival_dz": drive_state["live_rival_dz"],
        "online_2p": drive_state["online_2p"],
        "peers": drive_state["peers"],
        "player_name": drive_state["player_name"],
        "top_name": drive_state["top_name"],
        "top_score": drive_state["top_score"],
        "leaderboard": drive_state["leaderboard"][:5],
    }

_serial_write = None
_pad_fd = None
_pad_lock = threading.Lock()
_drive_ws_ver = 0
_drive_tx_q = []

# Player live state (from Vectrex DRV_POS)
_my_dist = 0
_my_x = 0
_my_ghost_rec = []
_last_rec_t = 0.0

# Downloaded #1 ghost: list of [dist, x]
_world_ghost = []
_ghost_idx = 0

# Synthwave music process
_music_proc = None


# ── #5: Arcade Voice Callouts & Synthwave Loop ────────────────────────────────
def speak_callout(text: str):
    if not drive_state.get("voice_on"):
        return
    drive_state["voice_seq"] = int(drive_state.get("voice_seq", 0)) + 1
    drive_state["voice_text"] = text
    def _run():
        for cmd in (["espeak-ng", "-s", "165", "-p", "45", text], ["espeak", "-s", "165", text]):
            try:
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
                return
            except FileNotFoundError:
                continue
            except Exception:
                return
    threading.Thread(target=_run, daemon=True).start()


def ensure_synthwave_wav():
    if os.path.exists(SYNTH_WAV):
        return
    # Generate a crisp 8-second OutRun-style 120 BPM synthwave bassline WAV (22050 Hz mono)
    sr = 22050
    dur = 8.0
    n = int(sr * dur)
    # Classic A-minor OutRun arpeggio progression (A2, F2, C3, G2)
    notes = [110.0, 110.0, 87.31, 87.31, 130.81, 130.81, 98.0, 98.0]
    arp   = [220.0, 261.63, 329.63, 440.0, 329.63, 261.63, 220.0, 196.0]
    samples = bytearray()
    for i in range(n):
        t = i / sr
        bar = int(t) % len(notes)
        eighth = int(t * 4.0)
        f_bass = notes[bar]
        f_arp = arp[eighth % len(arp)]
        env_b = math.exp(-((t * 4.0) % 1.0) * 3.5)
        env_a = math.exp(-((t * 8.0) % 1.0) * 5.0)
        # Warm sawtooth-ish bass + soft triangle lead
        bass = (2.0 * ((t * f_bass) % 1.0) - 1.0) * 0.22 * env_b
        lead = math.sin(2.0 * math.pi * f_arp * t) * 0.14 * env_a
        val = max(-0.9, min(0.9, bass + lead))
        samples += struct.pack("<h", int(val * 32767))
    with wave.open(SYNTH_WAV, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples)


def set_music(on: bool):
    global _music_proc
    drive_state["music_on"] = bool(on)
    if _music_proc and _music_proc.poll() is None:
        try:
            _music_proc.terminate()
        except Exception:
            pass
        _music_proc = None
    if on:
        def _loop():
            global _music_proc
            ensure_synthwave_wav()
            while drive_state.get("music_on"):
                try:
                    _music_proc = subprocess.Popen(
                        ["aplay", "-q", SYNTH_WAV],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    _music_proc.wait()
                except Exception:
                    time.sleep(2.0)
        threading.Thread(target=_loop, daemon=True).start()


# ── #1: PS4/PS5 LED Lightbar & Force-Feedback Rumble ──────────────────────────
def set_lightbar(r: int, g: int, b: int):
    for color, val in (("red", r), ("green", g), ("blue", b)):
        for path in glob.glob(f"/sys/class/leds/*:{color}/brightness"):
            try:
                with open(path, "w") as f:
                    f.write(str(max(0, min(255, int(val)))))
            except Exception:
                pass


_rumble_eff_id = -1


def trigger_rumble(strong: int = 0xC000, weak: int = 0x6000, duration_ms: int = 250):
    """Send Linux EVIOCSFF FF_RUMBLE effect to paired PS4/PS5/Xbox controller."""
    global _rumble_eff_id
    with _pad_lock:
        fd = _pad_fd
        eff_id = _rumble_eff_id
    if fd is None:
        return
    try:
        # struct ff_effect (48 bytes on 64-bit Linux):
        # u16 type(0x50=FF_RUMBLE), s16 id, u16 dir(0),
        # trigger(u16 button, u16 interval), replay(u16 length, u16 delay),
        # 2 bytes alignment pad (union u is 8-byte aligned on 64-bit aarch64!),
        # union u: rumble(u16 strong_magnitude, u16 weak_magnitude)
        EVIOCSFF = 0x40304580
        effect = bytearray(48)
        struct.pack_into("<HhHHHHHxxHH", effect, 0, 0x50, eff_id, 0, 0, 0, duration_ms, 0, strong, weak)
        fcntl.ioctl(fd, EVIOCSFF, effect)
        eff_id = struct.unpack_from("<h", effect, 2)[0]
        with _pad_lock:
            _rumble_eff_id = eff_id
        # Play effect: EV_FF (0x15), code=eff_id, value=1
        ev = struct.pack("<qqHHi", 0, 0, 0x15, eff_id, 1)
        os.write(fd, ev)
    except Exception:
        with _pad_lock:
            _rumble_eff_id = -1


def find_gamepad_event():
    try:
        txt = open("/proc/bus/input/devices").read()
    except Exception:
        return None, ""
    for block in txt.split("\n\n"):
        low = block.lower()
        if any(k in low for k in ("wireless controller", "dualshock", "dualsense", "xbox", "8bitdo", "gamepad", "js0")):
            if "motion sensors" in low or "touchpad" in low:
                continue
            name = "BT Gamepad"
            ev = None
            for line in block.splitlines():
                if line.startswith("N: Name="):
                    name = line.split("=", 1)[1].strip().strip('"')
                if line.startswith("H: Handlers="):
                    for tok in line.split("=", 1)[1].split():
                        if tok.startswith("event"):
                            ev = "/dev/input/" + tok
            if ev:
                return ev, name
    return None, ""


def gamepad_worker():
    global _pad_fd
    fmt = "<qqHHi"
    sz = struct.calcsize(fmt)
    steer = 0      # -127..127
    gas = 0        # 0..255
    brake = 0      # 0..255
    start_btn = 0
    ps_btn = 0
    last_tx = 0.0

    while True:
        dev, name = find_gamepad_event()
        if not dev:
            drive_state["pad_connected"] = False
            drive_state["pad_name"] = "None (pair BT controller)"
            time.sleep(2.0)
            continue
        try:
            fd = os.open(dev, os.O_RDWR | os.O_NONBLOCK)
            with _pad_lock:
                _pad_fd = fd
                _rumble_eff_id = -1
            drive_state["pad_connected"] = True
            drive_state["pad_name"] = name
            set_lightbar(0, 180, 255)
            trigger_rumble(0x4000, 0x4000, 140)
            prev_tx = None
            while True:
                # Drain ALL queued DualShock 4 events every tick so evdev never lags behind!
                try:
                    while True:
                        raw = os.read(fd, sz * 64)
                        if not raw:
                            raise EOFError("pad closed")
                        for off in range(0, len(raw) - (len(raw) % sz), sz):
                            _s, _u, et, code, val = struct.unpack_from(fmt, raw, off)
                            if et == 3:  # EV_ABS
                                if code == 0:  # ABS_X (0..255 on DS4/DS5, -32768..32767 on Xbox)
                                    if val > 255 or val < 0:
                                        steer = max(-127, min(127, int(val / 256)))
                                    else:
                                        steer = max(-127, min(127, val - 128))
                                    if abs(steer) < 10:
                                        steer = 0
                                elif code in (5, 9):  # ABS_RZ / ABS_GAS (R2)
                                    gas = max(0, min(255, val if val <= 255 else val // 4))
                                elif code in (2, 10):  # ABS_Z / ABS_BRAKE (L2)
                                    brake = max(0, min(255, val if val <= 255 else val // 4))
                                elif code == 16:  # ABS_HAT0X (D-pad L/R)
                                    steer = -120 if val < 0 else (120 if val > 0 else 0)
                            elif et == 1:  # EV_KEY
                                if code in (304, 305):  # BTN_SOUTH (Cross/A) -> Gas + Start
                                    gas = 255 if val else 0
                                    start_btn = 1 if val else 0
                                elif code in (307, 308):  # BTN_WEST (Square/X) -> Brake
                                    brake = 255 if val else 0
                                elif code in (315, 313):  # BTN_START / Options
                                    start_btn = 1 if val else 0
                                elif code == 316:  # BTN_MODE (PS / Xbox button)
                                    ps_btn = 1 if val else 0
                except BlockingIOError:
                    pass
                except EOFError:
                    break
                now = time.monotonic()
                cur_tx = (steer, gas, brake, start_btn, ps_btn)
                if _serial_write and ((cur_tx != prev_tx and now - last_tx >= 0.014) or (now - last_tx >= 0.035)):
                    last_tx = now
                    prev_tx = cur_tx
                    _serial_write(f"DPAD {steer} {gas} {brake} {start_btn} {ps_btn}\n")
                time.sleep(0.005)
        except Exception:
            time.sleep(1.5)
        finally:
            with _pad_lock:
                if _pad_fd is not None:
                    try:
                        os.close(_pad_fd)
                    except Exception:
                        pass
                    _pad_fd = None
            drive_state["pad_connected"] = False


# ── #3: Global Leaderboard & Ghost Car ────────────────────────────────────────
def fetch_leaderboard_async():
    def _run():
        global _world_ghost
        try:
            req = urllib.request.Request(DRIVE_LB_URL, headers={"User-Agent": "VecPi/1.0"})
            with urllib.request.urlopen(req, timeout=6) as r:
                d = json.loads(r.read().decode("utf-8"))
            if d.get("ok"):
                top = d.get("top", [])
                drive_state["leaderboard"] = top
                if top:
                    drive_state["top_score"] = int(top[0].get("score", 0))
                    drive_state["top_name"] = str(top[0].get("name", "---"))
                    if _serial_write:
                        _serial_write(f"DTOP {drive_state['top_score']} {drive_state['top_name']}\n")
                _world_ghost = d.get("ghost", [])
                drive_state["ghost_pts"] = len(_world_ghost)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


def submit_score_async(score: int, stage: int, ghost_pts: list):
    def _run():
        try:
            payload = json.dumps({
                "name": drive_state.get("player_name", "VECPI"),
                "score": score,
                "stage": stage,
                "ghost": ghost_pts[:500],
            }).encode("utf-8")
            req = urllib.request.Request(
                DRIVE_LB_URL,
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "VecPi/1.0"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=6) as r:
                r.read()
            fetch_leaderboard_async()
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()


# ── #2: 2P Head-to-Head Cloudflare WebSocket Relay ────────────────────────────
async def drive_ws_loop():
    global _drive_ws_ver
    while True:
        if not drive_state.get("online_2p") or websockets is None:
            drive_state["peers"] = 0
            await asyncio.sleep(0.5)
            continue
        my_ver = _drive_ws_ver
        room = drive_state.get("room") or "1234"
        url = f"{DRIVE_WS_BASE}?room={room}"
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                async def tx_loop():
                    while drive_state.get("online_2p") and my_ver == _drive_ws_ver:
                        while _drive_tx_q:
                            msg = _drive_tx_q.pop(0)
                            await ws.send(msg)
                        await asyncio.sleep(0.05)

                t = asyncio.create_task(tx_loop())
                try:
                    while drive_state.get("online_2p") and my_ver == _drive_ws_ver:
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        if isinstance(msg, str):
                            try:
                                d = json.loads(msg)
                                if "peers" in d:
                                    drive_state["peers"] = int(d["peers"])
                                elif d.get("type") == "drv" and _serial_write:
                                    opp_x = int(d.get("x", 0))
                                    opp_d = int(d.get("d", 0))
                                    dz = opp_d - _my_dist
                                    drive_state["live_rival_x"] = opp_x
                                    drive_state["live_rival_dz"] = dz
                                    if drive_state.get("live_active"):
                                        _serial_write(f"DRIVAL {opp_x} {dz}\n")
                            except Exception:
                                pass
                finally:
                    t.cancel()
        except Exception:
            drive_state["peers"] = 0
            await asyncio.sleep(2.0)


def handle_vectrex_line(line: str) -> bool:
    """Called by vecpi_dash.py for every line from /dev/ttyGS0. Returns True if handled."""
    global _my_dist, _my_x, _my_ghost_rec, _last_rec_t, _ghost_idx, _drive_ws_ver, _last_drv_hb
    if line.startswith("TP_EVT "):
        ev = line[7:].strip()
        if ev == "HIT":
            trigger_rumble(0x2800, 0x1800, 55)
        elif ev == "ZAP":
            set_lightbar(255, 255, 255)
            trigger_rumble(0xFFFF, 0xD000, 380)
            threading.Timer(0.6, lambda: set_lightbar(0, 180, 255)).start()
        elif ev == "DIE":
            set_lightbar(255, 0, 0)
            trigger_rumble(0xFFFF, 0xC000, 420)
            threading.Timer(1.0, lambda: set_lightbar(0, 180, 255)).start()
        elif ev == "WARP":
            set_lightbar(180, 0, 255)
            trigger_rumble(0x6000, 0x8000, 260)
        elif ev.startswith("LVL"):
            cols = [(0, 140, 255), (255, 40, 40), (255, 210, 0), (0, 240, 255), (200, 40, 255), (40, 255, 90)]
            p = ev.split()
            c = cols[(int(p[1]) - 1) % len(cols)] if len(p) >= 2 and p[1].isdigit() else cols[0]
            set_lightbar(*c)
        elif ev == "START":
            set_lightbar(0, 140, 255)
            trigger_rumble(0x4000, 0x3000, 140)
        return True
    if line.startswith("DRV_MUTE "):
        muted = line[9:].strip() == "1"
        drive_state["voice_on"] = not muted
        if muted:
            drive_state["music_on"] = False
        return True
    if line.startswith("DRV_EVT "):
        _last_drv_hb = time.monotonic()
        ev = line[8:].strip()
        drive_state["live_evt"] = ev.split()[0]
        drive_state["live_evt_ts"] = _last_drv_hb
        if ev == "START":
            _my_dist = 0
            drive_state["live_stage"] = 1
            drive_state["live_zone"] = _ZONES[0]
            _my_ghost_rec = []
            _ghost_idx = 0
            set_lightbar(0, 180, 255)
            trigger_rumble(0x5000, 0x3000, 160)
            speak_callout("Start your engines! Go!")
            fetch_leaderboard_async()
        elif ev == "CRASH":
            set_lightbar(255, 0, 0)
            trigger_rumble(0xFFFF, 0xB000, 420)
            speak_callout("Crash! Watch the traffic!")
            threading.Timer(1.2, lambda: set_lightbar(0, 180, 255)).start()
        elif ev == "CURB":
            trigger_rumble(0x3000, 0x6000, 90)
        elif ev == "LOWTIME":
            set_lightbar(255, 160, 0)
        elif ev.startswith("CP"):
            set_lightbar(0, 255, 80)
            trigger_rumble(0x6000, 0x4000, 180)
            zones = ["Coastal Highway", "Desert Canyon", "Neon City", "Alpine Pass", "Midnight Tunnel"]
            parts = ev.split()
            zname = zones[(int(parts[1]) - 1) % 5] if len(parts) >= 2 and parts[1].isdigit() else ""
            speak_callout(f"Checkpoint! Time extended! Entering {zname}!" if zname else "Checkpoint! Time extended!")
            threading.Timer(1.0, lambda: set_lightbar(0, 180, 255)).start()
        elif ev == "TIMEUP":
            set_lightbar(180, 0, 255)
            speak_callout("Time up! Great race!")
        elif ev == "NEWHI":
            speak_callout("New high score!")
        return True

    if line.startswith("DRV_POS "):
        # DRV_POS <x_centi> <total_dist> <speed> <stage>
        _last_drv_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 5:
            _my_x = int(parts[1])
            _my_dist = int(parts[2])
            spd = int(parts[3])
            stg = int(parts[4])
            drive_state["live_x"] = _my_x
            drive_state["live_dist"] = _my_dist
            drive_state["live_speed"] = spd
            drive_state["live_stage"] = stg
            drive_state["live_zone"] = _ZONES[(max(1, stg) - 1) % 5]
            now = time.monotonic()
            # Record ghost point every 250ms
            if now - _last_rec_t >= 0.25 and len(_my_ghost_rec) < 500:
                _last_rec_t = now
                _my_ghost_rec.append([_my_dist, _my_x])
            # Send 2P telemetry if online
            if drive_state.get("online_2p"):
                _drive_tx_q.append(json.dumps({"type": "drv", "x": _my_x, "d": _my_dist, "s": spd}))
                if len(_drive_tx_q) > 4:
                    _drive_tx_q.pop(0)
            # Feed #1 world-record Ghost Car position if available
            if _world_ghost and _serial_write:
                while _ghost_idx + 1 < len(_world_ghost) and _world_ghost[_ghost_idx][0] < _my_dist - 40:
                    _ghost_idx += 1
                gx_pt = _world_ghost[min(_ghost_idx, len(_world_ghost) - 1)]
                dz = gx_pt[0] - _my_dist
                if -40 <= dz <= 420:
                    _serial_write(f"DGHOST {gx_pt[1]} {dz}\n")
        return True

    if line.startswith("DRV_FIN "):
        parts = line.split()
        if len(parts) >= 3:
            sc = int(parts[1])
            st = int(parts[2])
            if sc > 0:
                submit_score_async(sc, st, list(_my_ghost_rec))
        return True

    if line.startswith("DRV_ROOM "):
        rc = line[9:].strip()[:12]
        if rc:
            drive_state["room"] = rc
            drive_state["online_2p"] = True
            _drive_ws_ver += 1
            if _serial_write:
                _serial_write(f"DRV_ROOM_OK {rc}\n")
        return True

    return False


def update_config(data: dict):
    global _drive_ws_ver
    if "room" in data:
        drive_state["room"] = str(data["room"]).strip()[:12] or "1234"
        _drive_ws_ver += 1
    if "online_2p" in data:
        drive_state["online_2p"] = bool(data["online_2p"])
        _drive_ws_ver += 1
    if "player_name" in data:
        n = "".join(c for c in str(data["player_name"]).upper() if c.isalnum() or c in "_-")[:10]
        if n:
            drive_state["player_name"] = n
    if "voice_on" in data:
        drive_state["voice_on"] = bool(data["voice_on"])
    if "music_on" in data:
        set_music(bool(data["music_on"]))


def start(serial_write_fn):
    global _serial_write
    _serial_write = serial_write_fn
    threading.Thread(target=gamepad_worker, daemon=True).start()
    def _ws():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.run_until_complete(drive_ws_loop())
    threading.Thread(target=_ws, daemon=True).start()
    fetch_leaderboard_async()
