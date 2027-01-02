#!/usr/bin/env python3
"""
VecPi Web Dashboard + 2-Way VecCam Cloudflare Relay Bridge
- http://vecpi.local      -> Dashboard, UVMC2 status, 2-Way VecCam Room connect, Safe Shutdown
- http://vecpi.local/cam  -> 2-Way Browser Webcam Client (streams 5-byte binary UDP 4242 packets via Cloudflare)
"""
import asyncio
import base64
import hashlib
import json
import math
import os
import socket
import struct
import subprocess
import threading
import time
import zlib
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import serial
except ImportError:
    serial = None

try:
    import vecpi_drive
except ImportError:
    vecpi_drive = None

try:
    import vecpi_earth
except ImportError:
    vecpi_earth = None

try:
    import vecpi_scope
except ImportError:
    vecpi_scope = None

try:
    import vecpi_sky
except ImportError:
    vecpi_sky = None

try:
    import vecpi_space
except ImportError:
    vecpi_space = None

try:
    import vecpi_maker
except ImportError:
    vecpi_maker = None

try:
    import vecpi_tv
except ImportError:
    vecpi_tv = None

try:
    import websockets
except ImportError:
    websockets = None

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:
    AESGCM = None

VECPI_VERSION = "2026.12.31-14"
VECPI_DATE = "Dec 31, 2026"
SERIAL_DEV = "/dev/ttyGS0"
DEFAULT_RELAY = "wss://veccam-relay.jmp4me.workers.dev/ws"

ser_lock = threading.Lock()
ser_conn = None
ser_state = {
    "connected": False,
    "rx_lines": 0,
    "tx_lines": 0,
    "last_rx": "",
    "last_err": "",
}

relay_state = {
    "enabled": False,
    "connected": False,
    "room": "1234",
    "passphrase": "",
    "url": DEFAULT_RELAY,
    "peers": 0,
    "rx_frames": 0,
    "tx_frames": 0,
    "send_test": False,
    "status": "Disconnected",
}
hdmi_state = {"sidebar": True}
tv_udp_lock = threading.Lock()
tv_udp_pkt = b""
tv_udp_ts = 0.0
tv_udp_sender_ip = ""
_vp_out_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

def tv_udp_worker():
    """Listen on UDP 4242 so vectv_wifi.um2 / vecplay_wifi.um2 can stream PC video directly through VecPi!"""
    global tv_udp_pkt, tv_udp_ts, tv_udp_sender_ip
    while True:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", 4242))
            while True:
                data, _addr = s.recvfrom(4096)
                if len(data) >= 5 and data[0] == 0xAA and data[1] == 0x55:
                    with tv_udp_lock:
                        tv_udp_pkt = data
                        tv_udp_ts = time.monotonic()
                        if _addr and _addr[0] and _addr[0] != "127.0.0.1":
                            tv_udp_sender_ip = _addr[0]
        except Exception:
            time.sleep(2.0)
vm_lock = threading.Lock()
vm_front = {"segs": [], "texts": [], "ts": 0.0}
_vm_b_segs = []
_vm_b_texts = []

def _hex_i8(h):
    v = int(h, 16)
    return v - 256 if v >= 128 else v

def handle_vm_line(line: str) -> bool:
    if line == "VM_CLR":
        _vm_b_segs.clear()
        _vm_b_texts.clear()
        return True
    if line.startswith("VMB "):
        p = line[4:].strip()
        n = len(p) // 10
        for i in range(n):
            s = p[i * 10 : i * 10 + 10]
            try:
                _vm_b_segs.append((_hex_i8(s[0:2]), _hex_i8(s[2:4]), _hex_i8(s[4:6]), _hex_i8(s[6:8]), int(s[8:10], 16)))
            except Exception:
                pass
        return True
    if line.startswith("VMT "):
        parts = line[4:].split(" ", 2)
        if len(parts) == 3:
            try:
                _vm_b_texts.append((int(parts[0]), int(parts[1]), parts[2][:28]))
            except Exception:
                pass
        return True
    if line == "VM_END":
        with vm_lock:
            vm_front["segs"] = list(_vm_b_segs)
            vm_front["texts"] = list(_vm_b_texts)
            vm_front["ts"] = time.monotonic()
        return True
    return False
relay_cmd_ver = 0
chat_out_q = []

upload_lock = threading.Lock()
upload_buf = b""
upload_crc = 0
upload_path = ""
upload_ready = False
upload_status = "Idle — ready to upload a .um2, .bin, or .vec file."
upload_src_file = ""
os_upd_state = {"busy": False, "count": -1, "status": "Not checked yet — tap Check Pi OS Updates."}
DROP_DIRS = ["/srv/vectrex", "/home/jmp4me/vectrex"]
DROP_DIR = "/srv/vectrex" if os.path.isdir("/srv/vectrex") else "/home/jmp4me/vectrex"


def get_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_temp_c():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            return round(int(f.read().strip()) / 1000.0, 1)
    except Exception:
        return None


def get_uptime():
    try:
        with open("/proc/uptime") as f:
            secs = int(float(f.read().split()[0]))
        m, s = divmod(secs, 60)
        h, m = divmod(m, 60)
        return f"{h}h {m}m {s}s" if h else f"{m}m {s}s"
    except Exception:
        return "?"


last_upload_io_ts = 0.0
_bt_radio_lock = threading.Lock()
_bt_radio_proc = None
_bt_radio_url = ""
_bt_radio_last_hb = 0.0
_bt_radio_timeout = 12.0


def bt_radio_play(url: str, timeout_s: float = 12.0):
    """Play an MP3/Internet Radio URL on the Pi's paired Bluetooth/ALSA speaker via mpg123 with auto-stop watchdog."""
    global _bt_radio_proc, _bt_radio_url, _bt_radio_last_hb, _bt_radio_timeout
    import shutil, signal
    with _bt_radio_lock:
        if url:
            _bt_radio_last_hb = time.monotonic()
            _bt_radio_timeout = timeout_s
        if url == _bt_radio_url and _bt_radio_proc is not None and _bt_radio_proc.poll() is None:
            return
        if _bt_radio_proc is not None:
            try:
                os.killpg(_bt_radio_proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    _bt_radio_proc.kill()
                except Exception:
                    pass
            try:
                _bt_radio_proc.wait(timeout=0.5)
            except Exception:
                pass
            _bt_radio_proc = None
        if not url:
            for pname in ("mpg123", "aplay"):
                try:
                    subprocess.run(["pkill", "-9", pname], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                except Exception:
                    pass
        _bt_radio_url = url
        if url and shutil.which("mpg123"):
            try:
                _bt_radio_proc = subprocess.Popen(
                    ["mpg123", "-q", "-b", "1024", "--preload", "0.25", url],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                _bt_radio_proc = None
                _bt_radio_url = ""


def _bt_radio_watchdog():
    while True:
        time.sleep(0.5)
        if _bt_radio_url and (time.monotonic() - _bt_radio_last_hb) > _bt_radio_timeout:
            bt_radio_play("")


threading.Thread(target=_bt_radio_watchdog, daemon=True).start()

bt_speaker_state = {
    "scanning": False,
    "busy": False,
    "status": "Put speaker in pairing mode & tap Scan.",
    "paired_mac": "",
    "paired_name": "",
    "devices": [],
}


def _read_bt_speaker_conf():
    import re
    mac = ""
    try:
        with open("/etc/asound.conf", "r", encoding="utf-8", errors="ignore") as f:
            m = re.search(r'defaults\.bluealsa\.device\s+"([0-9A-Fa-f:]{17})"', f.read())
            if m:
                mac = m.group(1).upper()
    except Exception:
        pass
    bt_speaker_state["paired_mac"] = mac
    if mac:
        name = mac
        try:
            out = subprocess.check_output(["bluetoothctl", "devices"], text=True, timeout=3, stderr=subprocess.DEVNULL)
            for ln in out.splitlines():
                if mac in ln.upper():
                    parts = ln.strip().split(" ", 2)
                    if len(parts) >= 3:
                        name = parts[2].strip()
                    break
        except Exception:
            pass
        bt_speaker_state["paired_name"] = name
        bt_speaker_state["status"] = f"Configured: {name} ({mac})"


def _write_asound_conf(mac: str):
    conf = (
        'pcm.!default {\n'
        '    type plug\n'
        '    slave.pcm "bluealsa"\n'
        '}\n'
        'defaults.bluealsa.interface "hci0"\n'
        f'defaults.bluealsa.device "{mac}"\n'
        'defaults.bluealsa.profile "a2dp"\n'
        'defaults.bluealsa.delay 40000\n'
    )
    with open("/etc/asound.conf", "w", encoding="utf-8") as f:
        f.write(conf)
    subprocess.run(["systemctl", "enable", "--now", "bluealsa"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _bt_speaker_scan_worker():
    import re
    bt_speaker_state["scanning"] = True
    bt_speaker_state["status"] = "🔍 Scanning Bluetooth for 6 seconds..."
    try:
        subprocess.run(["rfkill", "unblock", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["bluetoothctl", "power", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        subprocess.run(["bluetoothctl", "--timeout", "6", "scan", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        out = subprocess.check_output(["bluetoothctl", "devices"], text=True, timeout=4, stderr=subprocess.DEVNULL)
        devs = []
        seen = set()
        for ln in out.splitlines():
            m = re.match(r"Device\s+([0-9A-Fa-f:]{17})\s+(.+)", ln.strip())
            if not m:
                continue
            mac, name = m.group(1).upper(), m.group(2).strip()
            if mac in seen:
                continue
            # Skip anonymous BLE MAC-only beacons (e.g. "AA-BB-CC-DD-EE-FF")
            if re.fullmatch(r"[0-9A-Fa-f]{2}([-:][0-9A-Fa-f]{2}){5}", name):
                continue
            seen.add(mac)
            devs.append({"mac": mac, "name": name})
        bt_speaker_state["devices"] = devs[:16]
        bt_speaker_state["status"] = f"Found {len(devs)} named device(s). Tap your speaker to pair!" if devs else "No named speakers found — make sure it is in pairing mode & retry."
    except Exception as e:
        bt_speaker_state["status"] = f"Scan error: {e}"
    finally:
        bt_speaker_state["scanning"] = False


def _bt_speaker_pair_worker(mac: str, name: str):
    bt_speaker_state["busy"] = True
    bt_speaker_state["status"] = f"🔗 Pairing & connecting {name or mac}..."
    try:
        subprocess.run(["rfkill", "unblock", "bluetooth"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["bluetoothctl", "power", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
        subprocess.run(["bluetoothctl", "pair", mac], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=14)
        subprocess.run(["bluetoothctl", "trust", mac], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6)
        r = subprocess.run(["bluetoothctl", "connect", mac], capture_output=True, text=True, timeout=14)
        info = ""
        try:
            info = subprocess.check_output(["bluetoothctl", "info", mac], text=True, timeout=4, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        is_audio = ("0000110b" in info.lower()) or ("audio sink" in info.lower())
        is_hid = ("00001124" in info.lower()) or any(k in (name or "").lower() for k in ("controller", "gamepad", "xbox", "8bitdo", "keyboard", "kbd", "dualsense", "joy-con"))
        if is_audio or not is_hid:
            _write_asound_conf(mac)
            bt_speaker_state["paired_mac"] = mac
            bt_speaker_state["paired_name"] = name or mac
            if r.returncode == 0 or "Connection successful" in (r.stdout + r.stderr):
                bt_speaker_state["status"] = f"🟢 Speaker connected & set as default audio: {name or mac}!"
            else:
                bt_speaker_state["status"] = f"Saved speaker {name or mac} in /etc/asound.conf (ensure it is in pairing mode if not yet connected)."
        else:
            if r.returncode == 0 or "Connection successful" in (r.stdout + r.stderr):
                bt_speaker_state["status"] = f"🟢 Gamepad / Keyboard connected & trusted: {name or mac}!"
            else:
                bt_speaker_state["status"] = f"Trusted {name or mac} — press its button/keys to finish connecting."
    except Exception as e:
        bt_speaker_state["status"] = f"Pair error: {e}"
    finally:
        bt_speaker_state["busy"] = False


def _bt_speaker_disconnect_worker(mac: str):
    bt_speaker_state["busy"] = True
    bt_speaker_state["status"] = f"Disconnecting {mac}..."
    try:
        subprocess.run(["bluetoothctl", "disconnect", mac], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        bt_speaker_state["status"] = f"Disconnected {mac}."
    except Exception as e:
        bt_speaker_state["status"] = f"Disconnect error: {e}"
    finally:
        bt_speaker_state["busy"] = False


def _bt_speaker_test_worker():
    import shutil
    bt_speaker_state["busy"] = True
    bt_speaker_state["status"] = "🔔 Sending test audio to Bluetooth speaker..."
    try:
        if shutil.which("espeak-ng") and shutil.which("aplay"):
            p1 = subprocess.Popen(["espeak-ng", "--stdout", "Vectrex Bluetooth speaker connected"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            p2 = subprocess.Popen(["aplay", "-q"], stdin=p1.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            p1.stdout.close()
            p2.wait(timeout=8)
            bt_speaker_state["status"] = "🟢 Test audio played on speaker!"
        else:
            bt_speaker_state["status"] = "Install espeak-ng / alsa-utils to run audio test."
    except Exception as e:
        bt_speaker_state["status"] = f"Test error: {e}"
    finally:
        bt_speaker_state["busy"] = False


addons_state = {
    "hdmi_active": False,
    "hdmi_busy": False,
    "hdmi_status": "Checking...",
    "ts_installed": False,
    "ts_ip": "",
    "ts_auth_url": "",
    "ts_busy": False,
    "ts_status": "Checking...",
}


def _refresh_addons_status():
    import shutil
    try:
        r = subprocess.run(["systemctl", "is-active", "vecpi-hdmi"], capture_output=True, text=True, timeout=3)
        addons_state["hdmi_active"] = (r.stdout.strip() == "active")
        if not addons_state["hdmi_busy"]:
            addons_state["hdmi_status"] = "🟢 1080p HDMI TV Mirror running" if addons_state["hdmi_active"] else "Not running — tap Install / Enable."
    except Exception:
        pass
    try:
        has_ts = bool(shutil.which("tailscale"))
        addons_state["ts_installed"] = has_ts
        if has_ts:
            r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=3)
            ip4 = r.stdout.strip().splitlines()[0].strip() if r.returncode == 0 and r.stdout.strip() else ""
            addons_state["ts_ip"] = ip4
            if ip4:
                addons_state["ts_auth_url"] = ""
                if not addons_state["ts_busy"]:
                    addons_state["ts_status"] = f"🟢 Tailscale online: http://{ip4}:80"
            elif not addons_state["ts_busy"]:
                addons_state["ts_status"] = "Installed — tap Connect Tailscale to sign in."
        elif not addons_state["ts_busy"]:
            addons_state["ts_status"] = "Optional: access VecPi from anywhere (tap Install Tailscale)."
    except Exception:
        pass


def _addon_hdmi_worker(action: str):
    addons_state["hdmi_busy"] = True
    try:
        if action == "stop":
            addons_state["hdmi_status"] = "Stopping HDMI TV Mirror..."
            subprocess.run(["systemctl", "disable", "--now", "vecpi-hdmi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            if os.path.exists("/etc/systemd/system/vecpi-hdmi.service"):
                addons_state["hdmi_status"] = "Starting 1080p HDMI TV Mirror..."
                subprocess.run(["systemctl", "enable", "--now", "vecpi-hdmi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            else:
                addons_state["hdmi_status"] = "⏳ Installing 1080p HDMI TV Mirror (~30s)..."
                r = subprocess.run(
                    ["bash", "-c", "curl -sSL https://jmp4me444.github.io/vectrex-app-store/install_vecpi_hdmi.sh | bash"],
                    capture_output=True, text=True, timeout=240,
                )
                if r.returncode != 0:
                    addons_state["hdmi_status"] = f"HDMI install error: {(r.stderr or r.stdout)[-120:]}"
                    return
        _refresh_addons_status()
    except Exception as e:
        addons_state["hdmi_status"] = f"HDMI error: {e}"
    finally:
        addons_state["hdmi_busy"] = False
        _refresh_addons_status()


def _addon_tailscale_worker():
    import re, shutil
    addons_state["ts_busy"] = True
    addons_state["ts_auth_url"] = ""
    try:
        if not shutil.which("tailscale"):
            addons_state["ts_status"] = "⏳ Installing Tailscale (~45s)..."
            r = subprocess.run(
                ["bash", "-c", "curl -fsSL https://tailscale.com/install.sh | sh"],
                capture_output=True, text=True, timeout=240,
            )
            if r.returncode != 0:
                addons_state["ts_status"] = f"Tailscale install error: {(r.stderr or r.stdout)[-120:]}"
                return
        addons_state["ts_status"] = "🔗 Starting Tailscale & requesting sign-in link..."
        p = subprocess.Popen(
            ["tailscale", "up", "--hostname=vecpi"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        t0 = time.monotonic()
        while time.monotonic() - t0 < 120:
            line = p.stdout.readline() if p.stdout else ""
            if line:
                m = re.search(r"(https://login\.tailscale\.com/\S+)", line)
                if m:
                    addons_state["ts_auth_url"] = m.group(1)
                    addons_state["ts_status"] = "🔑 Click the green Tailscale Approve link above to sign in!"
            if p.poll() is not None:
                break
        try:
            p.terminate()
        except Exception:
            pass
    except Exception as e:
        addons_state["ts_status"] = f"Tailscale error: {e}"
    finally:
        addons_state["ts_busy"] = False
        _refresh_addons_status()


_read_bt_speaker_conf()
_refresh_addons_status()

_REMOTE_CAM_CFG_PATH = "/home/jmp4me/vecpi_cam.json" if os.path.isdir("/home/jmp4me") else "/opt/vecpi/vecpi_cam.json"


def _load_remote_cam_cfg() -> dict:
    try:
        with open(_REMOTE_CAM_CFG_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
            return {"lan_url": str(d.get("lan_url", "")), "ts_url": str(d.get("ts_url", ""))}
    except Exception:
        return {"lan_url": "", "ts_url": ""}


def _save_remote_cam_cfg(cfg: dict):
    try:
        with open(_REMOTE_CAM_CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    except Exception:
        pass


radar_state = {"icao": "KJFK", "airport": "New York JFK", "active": False, "ts": 0.0, "planes": []}
_ATC_HUBS = [
    ("KJFK", "New York JFK", 40.6413, -73.7781),
    ("KLGA", "New York LGA", 40.7769, -73.8740),
    ("KEWR", "Newark EWR",   40.6895, -74.1745),
    ("KLAX", "Los Angeles",  33.9416, -118.4085),
    ("KORD", "Chicago ORD",  41.9742, -87.9073),
    ("KATL", "Atlanta ATL",  33.6407, -84.4277),
    ("KMIA", "Miami MIA",    25.7959, -80.2870),
    ("KSFO", "San Francisco",37.6213, -122.3790),
    ("KBOS", "Boston BOS",   42.3656, -71.0096),
    ("KDCA", "Washington",   38.8512, -77.0402),
    ("EGLL", "London LHR",   51.4700, -0.4543),
    ("RJTT", "Tokyo HND",    35.5494, 139.7798),
    ("LFPG", "Paris CDG",    49.0097, 2.5479),
    ("OMDB", "Dubai DXB",    25.2532, 55.3657),
]


def _update_radar_airport_from_url(u: str):
    import re
    m = re.search(r"/lat/(-?\d+(?:\.\d+)?)/lon/(-?\d+(?:\.\d+)?)", u)
    if not m:
        return
    la, lo = float(m.group(1)), float(m.group(2))
    best = min(_ATC_HUBS, key=lambda h: (h[2] - la) ** 2 + (h[3] - lo) ** 2)
    radar_state["icao"] = best[0]
    radar_state["airport"] = best[1]
    radar_state["active"] = True
    radar_state["ts"] = time.monotonic()


def serial_write(text):
    global ser_conn
    # Never let background BT gamepad / rival chatter corrupt active VecWiFi binary chunk transfers!
    if (time.monotonic() - last_upload_io_ts) < 2.5 and text.startswith(("DPAD ", "DRIVAL ", "DGHOST ", "DTOP ")):
        return False
    with ser_lock:
        if ser_conn is None or not ser_conn.is_open:
            return False
        try:
            ser_conn.write(text.encode("ascii", errors="ignore"))
            ser_state["tx_lines"] += text.count("\n")
            return True
        except serial.SerialTimeoutException:
            # Vectrex exited app (back on UVMC2 menu) and stopped draining USB-CDC — drop frame cleanly!
            try:
                ser_conn.reset_output_buffer()
            except Exception:
                pass
            return False
        except Exception as e:
            ser_state["last_err"] = str(e)
            ser_state["connected"] = False
            try:
                ser_conn.close()
            except Exception:
                pass
            ser_conn = None
            return False


def serial_write_bytes(data: bytes):
    global ser_conn
    with ser_lock:
        if ser_conn is None or not ser_conn.is_open:
            return False
        try:
            ser_conn.write(data)
            ser_conn.flush()
            ser_state["tx_lines"] += 1
            return True
        except Exception as e:
            ser_state["last_err"] = str(e)
            ser_state["connected"] = False
            try:
                ser_conn.close()
            except Exception:
                pass
            ser_conn = None
            return False


def serial_worker():
    global ser_conn, upload_ready, upload_status, relay_cmd_ver, upload_src_file, last_upload_io_ts
    buf = b""
    while True:
        if serial is None:
            ser_state["last_err"] = "pyserial not installed"
            time.sleep(5)
            continue
        if not os.path.exists(SERIAL_DEV):
            ser_state["connected"] = False
            ser_state["last_err"] = f"{SERIAL_DEV} not present"
            time.sleep(2)
            continue
        try:
            with ser_lock:
                if ser_conn is None or not ser_conn.is_open:
                    ser_conn = serial.Serial(SERIAL_DEV, 921600, timeout=0.02, write_timeout=0.35)
                    ser_state["connected"] = True
                    ser_state["last_err"] = ""
            chunk = ser_conn.read(ser_conn.in_waiting or 1)
            if chunk:
                buf += chunk
                while b"\n" in buf:
                    raw, buf = buf.split(b"\n", 1)
                    line = raw.decode("ascii", errors="ignore").strip()
                    if not line:
                        continue
                    ser_state["rx_lines"] += 1
                    ser_state["last_rx"] = line
                    if handle_vm_line(line):
                        continue
                    if vecpi_drive and vecpi_drive.handle_vectrex_line(line):
                        continue
                    if vecpi_earth and vecpi_earth.handle_vectrex_line(line):
                        continue
                    if vecpi_scope and vecpi_scope.handle_vectrex_line(line):
                        continue
                    if vecpi_sky and vecpi_sky.handle_vectrex_line(line):
                        continue
                    if vecpi_space and vecpi_space.handle_vectrex_line(line):
                        continue
                    if vecpi_maker and vecpi_maker.handle_vectrex_line(line):
                        continue
                    if line == "STATUS":
                        serial_write(f"STATUS STA {get_ip()}\n")
                    elif line == "TV_STREAM_START":
                        serial_write(f"TV_STREAM_OK {get_ip()} 4242\n")
                    elif line == "TV_FRAME":
                        with tv_udp_lock:
                            pkt = tv_udp_pkt if (time.monotonic() - tv_udp_ts < 2.0) else b""
                        with ser_lock:
                            if ser_conn and ser_conn.is_open:
                                ser_conn.write(pkt if pkt else b"\xAA\x55\x00\x00\x00")
                                ser_conn.flush()
                    elif line.startswith("RADIO_PLAY "):
                        rurl = line[11:].strip()
                        bt_radio_play(rurl, timeout_s=4.0)
                        serial_write("RADIO_OK\n")
                    elif line == "RADIO_STOP":
                        bt_radio_play("")
                    elif line.startswith("RADIO_PULL2 "):
                        if _bt_radio_url:
                            bt_radio_play(_bt_radio_url, timeout_s=3.0)
                    elif line == "TV_STREAM_STOP":
                        pass
                    elif line.startswith("VP_IN "):
                        ip_dst = tv_udp_sender_ip
                        if ip_dst:
                            try:
                                _vp_out_sock.sendto((line + "\n").encode("ascii"), (ip_dst, 4243))
                            except Exception:
                                pass
                    elif line.startswith("FETCH_URL "):
                        url = line[10:].strip()
                        if "adsb.fi" in url:
                            _update_radar_airport_from_url(url)
                        elif any(k in url for k in ("wheretheiss", "open-notify", "swpc.noaa.gov")):
                            bt_radio_play("https://ice2.somafm.com/missioncontrol-128-mp3", timeout_s=11.0)
                        def _do_fetch(u=url):
                            global upload_buf, upload_crc, upload_ready, upload_path, upload_status
                            import urllib.request
                            try:
                                req = urllib.request.Request(u, headers={"User-Agent": "VecPi/1.0"})
                                with urllib.request.urlopen(req, timeout=12) as resp:
                                    data = resp.read(2 * 1024 * 1024)
                                crc = zlib.crc32(data) & 0xFFFFFFFF
                                if "adsb.fi" in u:
                                    try:
                                        ac = json.loads(data.decode("utf-8", errors="ignore")).get("aircraft", [])
                                        plist = []
                                        for a in ac:
                                            flt = (a.get("flight") or "").strip().upper()
                                            if not flt:
                                                continue
                                            alt = a.get("alt_baro")
                                            if alt == "ground" or alt is None:
                                                alt = 0
                                            plist.append({
                                                "flight": flt[:10],
                                                "type": (a.get("t") or "")[:8],
                                                "reg": (a.get("r") or "")[:10],
                                                "alt": int(alt) if isinstance(alt, (int, float)) else 0,
                                                "gs": int(a.get("gs") or 0),
                                            })
                                            if len(plist) >= 10:
                                                break
                                        radar_state["planes"] = plist
                                    except Exception:
                                        pass
                                with upload_lock:
                                    upload_buf = data
                                    upload_crc = crc
                                    upload_path = "FETCH"
                                    upload_ready = True
                                serial_write(f"FETCH_OK {len(data)} {crc:08X}\n")
                            except Exception as e:
                                serial_write(f"FETCH_ERR {str(e)[:24]}\n")
                        threading.Thread(target=_do_fetch, daemon=True).start()
                    elif line.startswith("HTTP_GET "):
                        url = line[9:].strip()
                        if any(k in url for k in ("wheretheiss", "open-notify", "swpc.noaa.gov")):
                            bt_radio_play("https://ice2.somafm.com/missioncontrol-128-mp3", timeout_s=11.0)
                        def _do_http_get(u=url):
                            import urllib.request
                            try:
                                req = urllib.request.Request(u, headers={"User-Agent": "VecPi/1.0"})
                                with urllib.request.urlopen(req, timeout=10) as resp:
                                    data = resp.read(32768)
                                serial_write_bytes(f"HTTP_BEGIN 200 {len(data)}\n".encode("ascii") + data)
                            except Exception:
                                serial_write("HTTP_BEGIN 500 0\n")
                        threading.Thread(target=_do_http_get, daemon=True).start()
                    elif line.startswith("OSM_MAP "):
                        parts = line.split()
                        if len(parts) >= 4:
                            def _do_osm(la=float(parts[1]), lo=float(parts[2]), sp=float(parts[3])):
                                import urllib.request, urllib.parse, math
                                cos_lat = max(0.2, math.cos(math.radians(la)))
                                sp_lon = sp / cos_lat
                                s, w_, n, e = la - sp, lo - sp_lon, la + sp, lo + sp_lon
                                q = f'[out:json][timeout:10];(way["highway"]({s:.5f},{w_:.5f},{n:.5f},{e:.5f});way["building"]({s:.5f},{w_:.5f},{n:.5f},{e:.5f}););out body geom 90;'
                                data = None
                                for ep in ("https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"):
                                    try:
                                        req = urllib.request.Request(ep, data=("data=" + urllib.parse.quote(q)).encode("utf-8"), headers={"User-Agent": "VecPi/1.0"})
                                        with urllib.request.urlopen(req, timeout=12) as resp:
                                            data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="ignore"))
                                        break
                                    except Exception:
                                        continue
                                if not data:
                                    serial_write("OSM_ERR TIMEOUT\n")
                                    return
                                out_lines = []
                                lbls = []
                                seg_cnt = 0
                                def proj(pla, plo):
                                    vx = int(max(-108, min(108, ((plo - lo) / max(1e-6, sp_lon)) * 100.0)))
                                    vy = int(max(-84, min(90, ((pla - la) / max(1e-6, sp)) * 84.0 + 4.0)))
                                    return vx, vy
                                for el in data.get("elements", []):
                                    geom = el.get("geometry") or []
                                    if len(geom) < 2:
                                        continue
                                    tags = el.get("tags") or {}
                                    is_bldg = "building" in tags
                                    br = 58 if is_bldg else 105
                                    bh = 0
                                    if is_bldg:
                                        try:
                                            lv = float(tags.get("building:levels", 0))
                                            bh = int(max(14, min(52, lv * 6))) if lv > 0 else (18 + (el.get("id", 0) % 20))
                                        except Exception:
                                            bh = 22
                                    nm = tags.get("name:en") or tags.get("name") or ""
                                    if nm and not is_bldg and len(lbls) < 6:
                                        mid = geom[len(geom) // 2]
                                        lx, ly = proj(mid["lat"], mid["lon"])
                                        lbls.append(f"LBL {lx} {ly} {nm[:18]}\n")
                                    step = 2 if len(geom) > 12 else 1
                                    pts = [proj(g["lat"], g["lon"]) for g in geom[::step]]
                                    if is_bldg and pts[0] != pts[-1]:
                                        pts.append(pts[0])
                                    for i in range(len(pts) - 1):
                                        if seg_cnt >= 220:
                                            break
                                        x1, y1 = pts[i]
                                        x2, y2 = pts[i + 1]
                                        if x1 != x2 or y1 != y2:
                                            out_lines.append(f"SEG {x1} {y1} {x2} {y2} {br} {bh}\n")
                                            seg_cnt += 1
                                    if seg_cnt >= 220:
                                        break
                                out_lines.extend(lbls)
                                out_lines.append(f"OSM_END {seg_cnt}\n")
                                serial_write("".join(out_lines))
                            threading.Thread(target=_do_osm, daemon=True).start()
                    elif line == "UPLOAD_POLL":
                        with upload_lock:
                            if upload_ready and upload_buf:
                                serial_write(f"UPLOAD_READY {len(upload_buf)} {upload_crc:08X} {upload_path}\n")
                            else:
                                serial_write("UPLOAD_NONE\n")
                    elif line.startswith("UPLOAD_CHUNK "):
                        last_upload_io_ts = time.monotonic()
                        parts = line.split()
                        with upload_lock:
                            if not upload_ready or not upload_buf:
                                serial_write("CHUNK_ERR NONE\n")
                            elif len(parts) < 3:
                                serial_write("CHUNK_ERR RANGE\n")
                            else:
                                off = int(parts[1]); req = min(2048, int(parts[2]))
                                if off >= len(upload_buf):
                                    serial_write("CHUNK_ERR RANGE\n")
                                else:
                                    chunk = upload_buf[off:off+req]
                                    pct = int(((off + len(chunk)) * 100) / len(upload_buf))
                                    upload_status = f"Streaming {upload_path} to Vectrex ({pct}%)..."
                                    serial_write_bytes(f"CHUNK {len(chunk)}\n".encode("ascii") + chunk)
                    elif line == "UPLOAD_PULL":
                        with upload_lock:
                            if not upload_ready or not upload_buf:
                                serial_write("UPLOAD_ERR NONE\n")
                            else:
                                serial_write_bytes(f"UPLOAD_DATA {len(upload_buf)}\n".encode("ascii") + upload_buf + b"\nUPLOAD_EOF\n")
                    elif line.startswith("VROOM "):
                        rc = line[6:].strip()[:12]
                        if rc:
                            relay_state["room"] = rc
                            relay_state["enabled"] = True
                            relay_cmd_ver += 1
                            serial_write(f"ROOM_OK {rc}\n")
                    elif line.startswith("VCHAT_TX "):
                        msg = line[9:].strip()[:24]
                        if msg:
                            chat_out_q.append(msg)
                    elif line.startswith("UPLOAD_DONE "):
                        rest = line[12:].strip()
                        with upload_lock:
                            upload_ready = False
                            if rest.startswith("OK"):
                                upload_status = f"Saved to UVMC2 SD:/{upload_path} ({len(upload_buf)} B, CRC-32 OK)!"
                                if upload_src_file and os.path.exists(upload_src_file):
                                    try:
                                        sent_dir = os.path.join(os.path.dirname(upload_src_file), "sent")
                                        os.makedirs(sent_dir, exist_ok=True)
                                        os.replace(upload_src_file, os.path.join(sent_dir, os.path.basename(upload_src_file)))
                                    except Exception:
                                        pass
                                    upload_src_file = ""
                            else:
                                upload_status = f"Vectrex write error: {rest}"
                        serial_write("ACK\n")
        except Exception as e:
            ser_state["connected"] = False
            ser_state["last_err"] = str(e)
            with ser_lock:
                if ser_conn:
                    try:
                        ser_conn.close()
                    except Exception:
                        pass
                    ser_conn = None
            time.sleep(1.5)


def pack_udp4242(mode, segs):
    cnt = len(segs)
    buf = bytearray(5 + cnt * 5)
    buf[0] = 0xAA
    buf[1] = 0x55
    buf[2] = mode
    buf[3] = cnt & 0xFF
    buf[4] = (cnt >> 8) & 0xFF
    off = 5
    for x0, y0, x1, y1, inten in segs:
        struct.pack_into("<bbbbB", buf, off, x0, y0, x1, y1, inten)
        off += 5
    return bytes(buf)


def get_aesgcm():
    pw = (relay_state.get("passphrase") or "").strip()
    if not pw or AESGCM is None:
        return None
    room = relay_state.get("room") or "1234"
    key = hashlib.sha256(f"veccam-e2ee-v1:{room}:{pw}".encode("utf-8")).digest()
    return AESGCM(key)

def decrypt_bin_pkt(pkt: bytes):
    aes = get_aesgcm()
    if len(pkt) >= 30 and pkt[0] == 0xEE and pkt[1] == 0x2E:
        if aes is None:
            return None
        try:
            return aes.decrypt(pkt[2:14], pkt[14:], None)
        except Exception:
            return None
    return None if aes is not None else pkt

def encrypt_bin_pkt(pkt: bytes) -> bytes:
    aes = get_aesgcm()
    if aes is None:
        return pkt
    iv = os.urandom(12)
    return b"\xEE\x2E" + iv + aes.encrypt(iv, pkt, None)

latest_pkt_lock = threading.Lock()
latest_pkt_event = threading.Event()
latest_pkt_buf = None

def enqueue_latest_pkt(pkt: bytes):
    global latest_pkt_buf
    pkt = decrypt_bin_pkt(pkt)
    if not pkt or len(pkt) < 5 or pkt[0] != 0xAA or pkt[1] != 0x55:
        return
    with latest_pkt_lock:
        latest_pkt_buf = pkt
    latest_pkt_event.set()

def unpack_and_forward(pkt: bytes):
    enqueue_latest_pkt(pkt)

def frame_writer_worker():
    global latest_pkt_buf
    while True:
        latest_pkt_event.wait(timeout=0.5)
        latest_pkt_event.clear()
        with latest_pkt_lock:
            pkt = latest_pkt_buf
            latest_pkt_buf = None
        if not pkt:
            continue
        cnt = pkt[3] | (pkt[4] << 8)
        max_possible = (len(pkt) - 5) // 5
        cnt = min(cnt, max_possible, 185)
        lines = ["VCAM_CLR\n"]
        off = 5
        chunk = []
        for _ in range(cnt):
            x0, y0, x1, y1, inten = struct.unpack_from("<bbbbB", pkt, off)
            off += 5
            chunk.append(f"{x0 & 0xFF:02X}{y0 & 0xFF:02X}{x1 & 0xFF:02X}{y1 & 0xFF:02X}{inten & 0xFF:02X}")
            if len(chunk) == 11:
                lines.append("VB " + "".join(chunk) + "\n")
                chunk.clear()
        if chunk:
            lines.append("VB " + "".join(chunk) + "\n")
        lines.append("VCAM_END\n")
        serial_write("".join(lines))
        relay_state["rx_frames"] += 1
        time.sleep(0.05)


def make_pi_test_packet(t):
    cx = int(42 * math.cos(t * 1.4))
    cy = int(34 * math.sin(t * 1.9))
    r = 32
    a = t * 1.2
    pts = []
    for i in range(4):
        ang = a + i * (math.pi / 2.0)
        pts.append((max(-110, min(110, int(cx + math.cos(ang) * r))),
                    max(-100, min(100, int(cy + math.sin(ang) * r)))))
    segs = [
        (pts[0][0], pts[0][1], pts[1][0], pts[1][1], 120),
        (pts[1][0], pts[1][1], pts[2][0], pts[2][1], 120),
        (pts[2][0], pts[2][1], pts[3][0], pts[3][1], 120),
        (pts[3][0], pts[3][1], pts[0][0], pts[0][1], 120),
        (0, 0, cx, cy, 90),
    ]
    return pack_udp4242(1, segs)


async def relay_loop():
    global relay_cmd_ver
    while True:
        if not relay_state["enabled"] or websockets is None:
            relay_state["connected"] = False
            relay_state["peers"] = 0
            relay_state["status"] = "Disconnected" if websockets else "python3-websockets missing"
            await asyncio.sleep(0.5)
            continue

        my_ver = relay_cmd_ver
        room = relay_state["room"] or "1234"
        url = f"{relay_state['url']}?room={room}"
        relay_state["status"] = f"Connecting to room {room}..."
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                relay_state["connected"] = True
                relay_state["status"] = f"Connected • Room {room}"

                async def tx_task():
                    while relay_state["enabled"] and my_ver == relay_cmd_ver:
                        while chat_out_q:
                            txt = chat_out_q.pop(0)
                            aes = get_aesgcm()
                            if aes is not None:
                                iv = os.urandom(12)
                                ct = aes.encrypt(iv, json.dumps({"from": "VECTREX", "text": txt}).encode("utf-8"), None)
                                await ws.send(json.dumps({"type": "e2ee_chat", "iv": base64.b64encode(iv).decode("ascii"), "ct": base64.b64encode(ct).decode("ascii")}))
                            else:
                                await ws.send(json.dumps({"type": "chat", "from": "VECTREX", "text": txt}))
                        if relay_state["send_test"]:
                            pkt = encrypt_bin_pkt(make_pi_test_packet(time.monotonic()))
                            await ws.send(pkt)
                            relay_state["tx_frames"] += 1
                        await asyncio.sleep(0.16)

                sender = asyncio.create_task(tx_task())
                try:
                    while relay_state["enabled"] and my_ver == relay_cmd_ver:
                        try:
                            msg = await asyncio.wait_for(ws.recv(), timeout=0.5)
                        except asyncio.TimeoutError:
                            continue
                        def handle_text(txt_msg):
                            try:
                                d = json.loads(txt_msg)
                                if "peers" in d:
                                    relay_state["peers"] = int(d["peers"])
                                    relay_state["status"] = f"Room {room} • {d['peers']} peer(s)"
                                aes = get_aesgcm()
                                if d.get("type") == "e2ee_chat" and aes is not None and d.get("iv") and d.get("ct"):
                                    pt = aes.decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["ct"]), None)
                                    inner = json.loads(pt.decode("utf-8"))
                                    if inner.get("text"):
                                        clean = "".join(c for c in str(inner["text"]).upper() if 32 <= ord(c) <= 95)[:20]
                                        if clean:
                                            serial_write(f"VCHAT IN: {clean}\n")
                                elif d.get("type") == "chat" and aes is None and d.get("text"):
                                    clean = "".join(c for c in str(d["text"]).upper() if 32 <= ord(c) <= 95)[:20]
                                    if clean:
                                        serial_write(f"VCHAT IN: {clean}\n")
                            except Exception:
                                pass

                        if isinstance(msg, (bytes, bytearray)):
                            latest = bytes(msg)
                            while True:
                                try:
                                    nxt = await asyncio.wait_for(ws.recv(), timeout=0.001)
                                    if isinstance(nxt, (bytes, bytearray)):
                                        latest = bytes(nxt)
                                    elif isinstance(nxt, str):
                                        handle_text(nxt)
                                except Exception:
                                    break
                            unpack_and_forward(latest)
                        elif isinstance(msg, str):
                            handle_text(msg)
                finally:
                    sender.cancel()
        except Exception as e:
            relay_state["connected"] = False
            relay_state["peers"] = 0
            relay_state["status"] = f"Reconnect ({e})"
            await asyncio.sleep(2.0)



# Built-in Linux evdev keyboard listener (zero external dependencies)
KEYMAP = {
    2:'1',3:'2',4:'3',5:'4',6:'5',7:'6',8:'7',9:'8',10:'9',11:'0',12:'-',13:'=',
    16:'Q',17:'W',18:'E',19:'R',20:'T',21:'Y',22:'U',23:'I',24:'O',25:'P',
    30:'A',31:'S',32:'D',33:'F',34:'G',35:'H',36:'J',37:'K',38:'L',39:';',40:"'",
    44:'Z',45:'X',46:'C',47:'V',48:'B',49:'N',50:'M',51:',',52:'.',53:'/',57:' ',
}
SHIFT_MAP = {
    2:'!',3:'@',4:'#',5:'$',6:'%',7:'^',8:'&',9:'*',10:'(',11:')',12:'_',13:'+',
    39:':',40:'"',51:'<',52:'>',53:'?',
}

def find_keyboard_event():
    try:
        txt = open("/proc/bus/input/devices").read()
    except Exception:
        return None
    for block in txt.split("\n\n"):
        if "Keyboard" in block or ("kbd" in block and "vc4-hdmi" not in block):
            for line in block.splitlines():
                if line.startswith("H: Handlers="):
                    for tok in line.split():
                        if tok.startswith("event"):
                            return "/dev/input/" + tok
    return None

def keyboard_worker():
    # Linux 64-bit input_event: 24 bytes (<qqHHi -> tv_sec, tv_usec, type, code, value)
    fmt = "<qqHHi"
    sz = struct.calcsize(fmt)
    buf = ""
    shift = False
    while True:
        dev = find_keyboard_event()
        if not dev:
            time.sleep(2.0)
            continue
        try:
            with open(dev, "rb") as f:
                while True:
                    raw = f.read(sz)
                    if not raw or len(raw) < sz:
                        break
                    _s, _u, ev_type, code, val = struct.unpack(fmt, raw)
                    if ev_type != 1:  # EV_KEY
                        continue
                    if code in (42, 54):  # LSHIFT / RSHIFT
                        shift = (val != 0)
                        continue
                    if val not in (1, 2):  # press or repeat only
                        continue
                    # Route BT keyboard directly to PiEarth "Fly Anywhere" search when PiEarth is running!
                    if vecpi_earth and vecpi_earth.earth_state.get("active"):
                        ch = SHIFT_MAP.get(code) if shift else KEYMAP.get(code)
                        vecpi_earth.handle_kbd(code, ch or "")
                        continue
                    if code == 14:  # BACKSPACE
                        buf = buf[:-1]
                        serial_write(f"VTYPE YOU> {buf}\n" if buf else "VTYPE \n")
                    elif code == 1:  # ESC
                        buf = ""
                        serial_write("VTYPE \n")
                    elif code in (28, 96):  # ENTER / KPENTER
                        msg = buf.strip()[:19]
                        buf = ""
                        if msg:
                            chat_out_q.append(msg)
                            serial_write(f"VTYPE SENT: {msg}\n")
                    else:
                        ch = SHIFT_MAP.get(code) if shift else KEYMAP.get(code)
                        if ch and len(buf) < 19:
                            buf += ch
                            serial_write(f"VTYPE YOU> {buf}\n")
        except Exception:
            time.sleep(1.5)




def run_os_check():
    if os_upd_state["busy"]:
        return
    os_upd_state["busy"] = True
    os_upd_state["status"] = "Checking Raspberry Pi OS & firmware repositories..."
    try:
        subprocess.run(["sudo", "apt-get", "update", "-qq"], check=True, timeout=120)
        r = subprocess.run(["apt", "list", "--upgradable"], capture_output=True, text=True, timeout=30)
        pkgs = [ln.split("/")[0] for ln in r.stdout.splitlines() if "/" in ln]
        os_upd_state["count"] = len(pkgs)
        if not pkgs:
            os_upd_state["status"] = "✅ Raspberry Pi OS & firmware are up to date (0 updates)."
        else:
            preview = ", ".join(pkgs[:5]) + ("..." if len(pkgs) > 5 else "")
            os_upd_state["status"] = f"⬆️ {len(pkgs)} Pi OS/firmware update(s) available: {preview}"
    except Exception as e:
        os_upd_state["status"] = f"Check error: {e}"
    finally:
        os_upd_state["busy"] = False

def run_os_upgrade():
    if os_upd_state["busy"]:
        return
    os_upd_state["busy"] = True
    os_upd_state["status"] = "Installing Raspberry Pi OS & firmware updates (may take 1-3 min)..."
    try:
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        subprocess.run(["sudo", "apt-get", "update", "-qq"], check=True, timeout=120, env=env)
        subprocess.run(
            ["sudo", "apt-get", "upgrade", "-y", "-o", "Dpkg::Options::=--force-confold"],
            check=True, timeout=600, env=env
        )
        os_upd_state["count"] = 0
        reboot_needed = os.path.exists("/var/run/reboot-required")
        os_upd_state["status"] = "✅ Pi OS & firmware updated! Reboot recommended." if reboot_needed else "✅ Pi OS & firmware updated cleanly!"
    except Exception as e:
        os_upd_state["status"] = f"Upgrade error: {e}"
    finally:
        os_upd_state["busy"] = False


def drop_folder_worker():
    global upload_buf, upload_crc, upload_path, upload_ready, upload_status, upload_src_file
    exts = (".um2", ".bin", ".vec", ".v4e", ".zip")
    while True:
        time.sleep(1.5)
        try:
            with upload_lock:
                if upload_ready:
                    continue
            fpath = ""
            fname = ""
            active_dir = ""
            for d in DROP_DIRS:
                if not os.path.isdir(d):
                    continue
                cands = sorted(
                    f for f in os.listdir(d)
                    if f.lower().endswith(exts) and os.path.isfile(os.path.join(d, f))
                )
                if cands:
                    active_dir = d
                    fname = cands[0]
                    fpath = os.path.join(d, fname)
                    break
            if not fpath:
                continue
            sz1 = os.path.getsize(fpath)
            time.sleep(0.4)
            if not os.path.exists(fpath) or os.path.getsize(fpath) != sz1 or sz1 == 0:
                continue
            data = open(fpath, "rb").read()
            crc = zlib.crc32(data) & 0xFFFFFFFF
            dest = f"PORTS/UM2/{fname}" if fname.lower().endswith(".um2") else f"ROMS/{fname}"
            with upload_lock:
                upload_buf = data
                upload_crc = crc
                upload_path = dest
                upload_src_file = fpath
                upload_ready = True
                upload_status = f"Auto-queued {fname} ({len(data)} B, CRC {crc:08X}) -> SD:/{dest}"
            serial_write(f"UPLOAD_READY {len(data)} {crc:08X} {dest}\n")
        except Exception:
            pass


def start_relay_thread():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(relay_loop())


DASH_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>VecPi — Raspberry Pi Zero 2 W Dashboard</title>
<style>
  :root{--bg:#060c14;--card:#0c1622;--border:#1e3a52;--accent:#38e8ff;--ok:#22c55e;--warn:#f59e0b;--err:#ef4444;--text:#e6fbff;--muted:#7ea8bc}
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,monospace;background:var(--bg);color:var(--text);padding:1rem;max-width:620px;margin:0 auto;line-height:1.5}
  .hero{border:1px solid var(--accent);background:linear-gradient(145deg,#081829,#0c263d);border-radius:16px;padding:1.1rem 1.25rem;margin-bottom:1rem;box-shadow:0 0 22px rgba(56,232,255,.15)}
  h1{font-size:1.3rem;color:#fff}
  .sub{font-size:.82rem;color:var(--muted);margin-top:.2rem}
  .card{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:1rem 1.15rem;margin-bottom:1rem}
  h2{font-size:.95rem;color:var(--accent);margin-bottom:.6rem;text-transform:uppercase;letter-spacing:.05em}
  .grid{display:grid;grid-template-columns:1fr 1fr;gap:.55rem;font-size:.86rem}
  .kv{background:#07101a;border:1px solid #162b3e;border-radius:10px;padding:.55rem .7rem}
  .k{font-size:.7rem;color:var(--muted);text-transform:uppercase}
  .v{font-weight:700;margin-top:.1rem;word-break:break-all}
  .row{display:flex;gap:.55rem;flex-wrap:wrap;align-items:center}
  input[type=text]{background:#07101a;color:var(--text);border:1px solid var(--border);border-radius:10px;padding:.6rem .75rem;font-family:monospace;font-size:.9rem;width:110px}
  .btn{flex:1;min-width:120px;padding:.68rem .95rem;border-radius:999px;border:none;font-weight:800;font-size:.86rem;cursor:pointer;background:var(--accent);color:#03121a;text-align:center;text-decoration:none}
  .btn.ok{background:var(--ok);color:#03140e}
  .btn.sec{background:#122538;color:var(--text);border:1px solid var(--border)}
  .btn.warn{background:var(--warn);color:#1a1002}
  .btn.danger{background:var(--err);color:#fff}
  .status{margin-top:.7rem;padding:.6rem .75rem;border-radius:10px;background:#07101a;border:1px solid var(--border);font-size:.82rem;font-family:monospace}
</style>
</head>
<body>
  <div class="hero">
    <h1>⚡ VecPi — Pi Zero 2 W</h1>
    <div class="sub">UVMC2 USB Serial Gadget (/dev/ttyGS0) + 2-Way Cloudflare VecCam Relay</div>
    <div class="row" style="margin-top:.7rem">
      <a class="btn ok" href="/mirror" target="_blank" style="text-decoration:none">📺 Open Live Mirror (PiEarth / PiDrive)</a>
      <button class="btn ok" id="hdmiSideBtn" onclick="toggleHdmiSide()">📺 TV Sidebar: ON</button>
    </div>
  </div>

  <div class="card" id="rcamCard" style="display:none">
    <h2>📷 Live Vectrex CRT Remote Cam</h2>
    <div class="row" style="margin-bottom:.5rem">
      <button class="btn ok" id="rcamStartBtn" onclick="remoteCamPower(true)">🟢 Start PC Cam</button>
      <button class="btn danger" id="rcamStopBtn" onclick="remoteCamPower(false)">🔴 Stop PC Cam</button>
      <a class="btn sec" id="rcamOpenBtn" href="#" target="_blank" style="text-decoration:none">↗ Cam Controls</a>
      <input type="text" id="rcamUrlIn" placeholder="http://PC-IP:8085" style="flex:1;min-width:160px;background:#07101a;color:#e6fbff;border:1px solid #1e3a52;border-radius:10px;padding:.5rem .65rem;font-family:monospace;font-size:.8rem" />
      <button class="btn sec" onclick="saveRemoteCamUrl()">💾 Save</button>
    </div>
    <div id="rcamWrap" style="display:none;margin-top:.45rem">
      <img id="rcamImg" src="" alt="Live Vectrex CRT Cam" style="width:100%;border-radius:10px;border:1px solid #1e3a52;background:#000;display:block" />
    </div>
    <div class="status" id="rcamSt">Tap Start PC Cam to wake your PC webcam &amp; view your Vectrex CRT live (Stop turns the camera off!).</div>
  </div>

  <div class="card">
    <h2>2-Way VecCam (Vectrex / Pi Side)</h2>
    <div style="font-size:.78rem;color:#94a3b8;margin-bottom:.55rem;line-height:1.45">
      <strong>Normal call (no passphrase):</strong> Just pick the room on your Vectrex (<code>veccam_wifi.um2</code>) and enter the same room on <strong>VecCam Web</strong> — you don't need to use these boxes.<br/>
      <strong>Encrypted call (optional):</strong> Only use this card if you set a 🔒 Passphrase on VecCam Web (your Pi needs the matching passphrase here to decrypt it).
    </div>
    <div class="row" style="margin-bottom:.6rem">
      <input type="text" id="roomIn" value="1234" maxlength="12" placeholder="Room" style="width:86px" />
      <input type="password" id="passIn" maxlength="32" placeholder="🔒 Optional Passphrase" style="width:175px;background:#07101a;color:#e6fbff;border:1px solid #1e3a52;border-radius:10px;padding:.6rem .75rem;font-family:monospace;font-size:.82rem" />
      <button class="btn ok" id="relayBtn" onclick="toggleRelay()">Connect Room</button>
      <button class="btn sec" id="txTestBtn" onclick="toggleTxTest()">Pi Test TX: OFF</button>
    </div>
    <div class="row">
      <a class="btn sec" href="https://jmp4me444.github.io/vectrex-app-store/veccam.html" target="_blank">Open Webcam Caller Page (veccam.html)</a>
    </div>
    <div class="status" id="relaySt">Disconnected</div>
  </div>

  <div class="card">
    <h2>Live Pi &amp; UVMC2 Status</h2>
    <div class="grid">
      <div class="kv"><div class="k">IP Address</div><div class="v" id="ip">...</div></div>
      <div class="kv"><div class="k">CPU Temp</div><div class="v" id="temp">...</div></div>
      <div class="kv"><div class="k">Uptime</div><div class="v" id="up">...</div></div>
      <div class="kv"><div class="k">USB Gadget</div><div class="v" id="usb">...</div></div>
      <div class="kv"><div class="k">RX / TX Lines</div><div class="v" id="cnt">0 / 0</div></div>
      <div class="kv"><div class="k">Relay RX / TX</div><div class="v" id="rcnt">0 / 0</div></div>
    </div>
  </div>

  <div class="card">
    <h2>🌍 PiEarth (3D Globe + Streets &amp; 3D Buildings)</h2>
    <div class="row" style="margin-bottom:.5rem">
      <button class="btn ok" onclick="earthGo('ISS')">🛰️ Track ISS</button>
      <button class="btn sec" onclick="earthGo('NYC')">NYC</button>
      <button class="btn sec" onclick="earthGo('LON')">London</button>
      <button class="btn sec" onclick="earthGo('TYO')">Tokyo</button>
      <button class="btn sec" onclick="earthGo('PAR')">Paris</button>
      <button class="btn sec" onclick="earthGo('SYD')">Sydney</button>
      <button class="btn sec" onclick="earthGo('FREE')">Spin</button>
    </div>
    <div class="row" style="margin-bottom:.5rem">
      <input type="text" id="earthSearch" placeholder="Fly to any city, landmark, or street address..." style="flex:1;min-width:170px" onkeydown="if(event.key==='Enter')earthFind()" />
      <button class="btn ok" onclick="earthFind()">📍 Fly To</button>
      <button class="btn sec" onclick="earthZoom(4.2)">🏙️ Street View</button>
      <button class="btn sec" id="earth3dBtn" onclick="earthToggle3D()">🔄 3D Orbit: OFF</button>
      <button class="btn ok" id="earthPlanesBtn" onclick="earthTogglePlanes()">✈️ Planes: ON</button>
      <button class="btn ok" id="earthDnBtn" onclick="earthToggleDN()">🌗 Day/Night: ON</button>
      <button class="btn sec" onclick="earthZoom(1.1)">🌍 Globe</button>
    </div>
    <div class="status" id="earthSt">Launch piearth.um2 on Vectrex to start 3D globe.</div>
  </div>

  <div class="card">
    <h2>🎵 PiScope (Curved CRT Oscilloscope + Radio)</h2>
    <div class="row" style="margin-bottom:.5rem">
      <button class="btn sec" onclick="scopeSet({mode_idx:0})">Lissajous</button>
      <button class="btn sec" onclick="scopeSet({mode_idx:1})">Wave</button>
      <button class="btn sec" onclick="scopeSet({mode_idx:2})">Radial</button>
      <button class="btn sec" onclick="scopeSet({mode_idx:3})">Spirograph</button>
      <button class="btn sec" onclick="scopeSet({mode_idx:4})">Ribbons</button>
    </div>
    <div class="row" style="margin-bottom:.4rem">
      <button class="btn ok" onclick="scopePlay(0)">▶ Nightride Synth</button>
      <button class="btn sec" onclick="scopePlay(1)">▶ Groove Salad</button>
      <button class="btn sec" onclick="scopePlay(2)">▶ DEF CON</button>
      <button class="btn sec" onclick="scopePlay(3)">▶ Deep Space</button>
      <button class="btn danger" onclick="scopeStop()">⏹ Mute</button>
    </div>
    <audio id="scopeAudio" style="display:none"></audio>
    <div class="status" id="scopeSt">Launch piscope.um2 on Vectrex for SDK 1.6 fast-curve oscilloscope.</div>
  </div>

  <div class="card">
    <h2>🔊🎮⌨️ 1-Click Bluetooth Manager (Speakers, Gamepads &amp; Keyboards)</h2>
    <div class="row" style="margin-bottom:.45rem">
      <button class="btn ok" id="btScanBtn" onclick="btSpkAction('scan')">🔍 Scan Bluetooth</button>
      <button class="btn sec" onclick="btSpkAction('test')">🔔 Test Speaker</button>
      <button class="btn danger" onclick="btSpkAction('stop_audio')">⏹ Stop Audio</button>
    </div>
    <div id="btDevs" class="row" style="margin-bottom:.4rem"></div>
    <div class="status" id="btSpkSt">Put any Bluetooth speaker, PS4/Xbox/8BitDo gamepad, or keyboard in pairing mode, tap Scan, then tap its name!</div>
    <div class="status" style="margin-top:.25rem;opacity:.85">💡 Speakers auto-configure ALSA audio for PiScope, VecRadio, PiSky &amp; VecSpace. Turn off BT gamepads during BT audio for smooth sound.</div>
  </div>

  <div class="card">
    <h2>🌌 PiSky (Live Night-Sky Planetarium &amp; Telescope)</h2>
    <div class="row" style="margin-bottom:.5rem">
      <button class="btn ok" onclick="skySet({target_idx:0})">🌌 Sky Dome</button>
      <button class="btn sec" onclick="skySet({target_idx:1})">🪐 Saturn 3D</button>
      <button class="btn sec" onclick="skySet({target_idx:2})">🟠 Jupiter</button>
      <button class="btn sec" onclick="skySet({target_idx:3})">🌙 Moon Phase</button>
      <button class="btn sec" id="skyAudBtn" onclick="toggleBrowserRadio('sky')">🎧 Listen in Browser</button>
    </div>
    <div class="status" id="skySt">Launch pisky.um2 on Vectrex for live stars, planets &amp; curved Saturn rings.</div>
  </div>

  <div class="card">
    <h2>📺 VecTV WiFi — PC-Free YouTube &amp; Video Streamer</h2>
    <div style="font-size:.78rem;color:#94a3b8;margin-bottom:.5rem;line-height:1.45">
      Launch <code>vectv_wifi.um2</code> on your Vectrex, paste <strong>any YouTube or MP4 link</strong> below, and your Pi decodes it into live SDK 1.6 vector curves + Bluetooth speaker audio — no PC needed!
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <input type="text" id="pitvUrl" placeholder="Paste YouTube URL (e.g. https://youtu.be/...)" style="flex:1;min-width:200px;background:#07101a;color:#e6fbff;border:1px solid #1e3a52;border-radius:10px;padding:.55rem .7rem;font-size:.82rem" />
      <button class="btn ok" id="pitvPlayBtn" onclick="pitvPlay()">▶ Stream to Vectrex</button>
      <button class="btn danger" id="pitvStopBtn" onclick="pitvAct({action:'stop'})">⏹ Stop</button>
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <span style="font-size:.76rem;color:#94a3b8;align-self:center">Detail Mode:</span>
      <button class="btn ok" id="pitvPreReal" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvAct({preset:'classic'})">✨ Clean Classic</button>
      <button class="btn sec" id="pitvPreCart" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvAct({preset:'cartoon'})">✏️ Cartoon/Anime</button>
      <button class="btn sec" id="pitvPreHigh" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvAct({preset:'high'})">🔥 High Detail</button>
      <button class="btn sec" id="pitvPreScan" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvAct({preset:'scanline'})">📺 Scanline TV</button>
      <button class="btn sec" id="pitvPcAiBtn" style="display:none;padding:.32rem .6rem;font-size:.76rem" onclick="pitvTogglePcAi()">⚡ PC AI: OFF</button>
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <span style="font-size:.76rem;color:#94a3b8;align-self:center">Quick Clips:</span>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvPreset('https://www.youtube.com/watch?v=FtutLA63Cp8')">🍎 Bad Apple!!</button>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvPreset('https://www.youtube.com/watch?v=djV11Xbc914')">✏️ Take On Me</button>
      <button class="btn sec" id="pitvAudBtn" style="padding:.32rem .55rem;font-size:.76rem" onclick="pitvToggleAud()">🔊 BT Audio: ON</button>
    </div>
    <div class="status" id="pitvSt">Launch vectv_wifi.um2 on Vectrex, paste any YouTube URL &amp; tap Stream!</div>
  </div>

  <div class="card">
    <h2>🕹️✨ PiMaker — AI Vectrex Game Studio</h2>
    <div style="font-size:.78rem;color:#94a3b8;margin-bottom:.5rem;line-height:1.45">
      Launch <code>pimaker.um2</code> on your Vectrex, then pick an instant starter game or type <strong>any game idea</strong> below — it appears live on your 1982 Vectrex CRT in ~3 seconds!
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <input type="text" id="mkPrompt" placeholder="e.g. Make a Space Invaders shooter with shields &amp; boss wave" style="flex:1;min-width:200px;background:#07101a;color:#e6fbff;border:1px solid #1e3a52;border-radius:10px;padding:.55rem .7rem;font-size:.82rem" />
      <button class="btn ok" id="mkGenBtn" onclick="mkGenerate(false)">✨ Generate Game</button>
      <button class="btn sec" id="mkTweakBtn" onclick="mkGenerate(true)">🔧 Tweak Current</button>
      <button class="btn danger" id="mkCancelBtn" onclick="mkAct({action:'cancel'})" style="display:none">⏹ Cancel</button>
      <button class="btn sec" onclick="mkSaveGame()">💾 Save</button>
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <span style="font-size:.76rem;color:#94a3b8;align-self:center">Starters:</span>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_starter',name:'ASTEROIDS'})">☄️ Asteroids</button>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_starter',name:'LUNAR LANDER'})">🌙 Lunar Lander</button>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_starter',name:'TRON CYCLES'})">🏍️ Tron</button>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_starter',name:'BREAKOUT'})">🧱 Breakout</button>
      <button class="btn sec" style="padding:.32rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_starter',name:'SNAKE'})">🐍 Snake</button>
    </div>
    <div id="mkSavedRow" class="row" style="margin-bottom:.45rem"></div>
    <div class="row" style="margin-bottom:.4rem">
      <input type="password" id="mkKeyIn" placeholder="🔑 OpenRouter (sk-or-..), Gemini (AIza..), Groq (gsk_..), or OpenAI key" style="flex:1;min-width:190px;background:#07101a;color:#e6fbff;border:1px solid #1e3a52;border-radius:10px;padding:.45rem .65rem;font-family:monospace;font-size:.78rem" />
      <button class="btn sec" onclick="mkSaveKey()">Save Key</button>
    </div>
    <div style="margin:.45rem 0;background:#07101a;border:1px solid #1e3a52;border-radius:8px;height:14px;overflow:hidden">
      <div id="mkBar" style="height:100%;width:0%;background:#38e8ff;transition:width .35s ease,background .3s ease"></div>
    </div>
    <div class="status" id="mkSt">Ready — pick a starter game or enter an API key to invent new games!</div>
  </div>

  <div class="card">
    <h2>🚀 PiSpace (Live 3D Orbital Command, Starlink &amp; Spacecraft)</h2>
    <div class="row" style="margin-bottom:.5rem">
      <button class="btn ok" onclick="spaceSet({view_idx:0})">🌍 Orbit Globe</button>
      <button class="btn sec" onclick="spaceSet({view_idx:1,craft_idx:0})">🛰️ 3D ISS</button>
      <button class="btn sec" onclick="spaceSet({view_idx:1,craft_idx:1})">🔭 3D JWST</button>
      <button class="btn sec" onclick="spaceSet({view_idx:1,craft_idx:2})">🚀 Saturn V</button>
      <button class="btn sec" onclick="spaceSet({view_idx:2})">🔥 Launchpad</button>
      <button class="btn sec" onclick="spaceSet({view_idx:3})">🪐 Orrery</button>
      <button class="btn sec" id="spaceAudBtn" onclick="toggleBrowserRadio('space')">🎧 Listen in Browser</button>
    </div>
    <div class="status" id="spaceSt">Launch pispace.um2 on Vectrex for live Starlink trains, 3D spacecraft, Aurora &amp; NASA BT audio!</div>
    <div class="status" style="margin-top:.25rem;opacity:.85">🎮 Joy: Spin/Tilt • B1: View • B2: Lock / Craft / Liftoff • B3: Next Craft/Sat • B4: BT Audio • 1+2+3+4: Exit</div>
  </div>

  <div class="card">
    <h2>✈️ VecRadar Live ATC Radio (LiveATC.net)</h2>
    <div class="row" style="margin-bottom:.45rem">
      <button class="btn ok" id="atcAutoBtn" onclick="openAtc(radarIcao)">🎧 Listen Live ATC (KJFK)</button>
      <input type="text" id="atcIcao" value="KJFK" maxlength="4" placeholder="ICAO" style="width:72px;text-transform:uppercase" />
      <button class="btn sec" onclick="openAtc(document.getElementById('atcIcao').value)">Tune ICAO</button>
    </div>
    <div class="row" style="margin-bottom:.4rem">
      <button class="btn sec" onclick="openAtc('KJFK')">JFK</button>
      <button class="btn sec" onclick="openAtc('KLAX')">LAX</button>
      <button class="btn sec" onclick="openAtc('KORD')">ORD</button>
      <button class="btn sec" onclick="openAtc('KATL')">ATL</button>
      <button class="btn sec" onclick="openAtc('KMIA')">MIA</button>
      <button class="btn sec" onclick="openAtc('KSFO')">SFO</button>
      <button class="btn sec" onclick="openAtc('KBOS')">BOS</button>
      <button class="btn sec" onclick="openAtc('KEWR')">EWR</button>
    </div>
    <div class="row" style="margin-bottom:.45rem">
      <input type="text" id="fltIn" maxlength="10" placeholder="Flight / Callsign (e.g. DAL123)" style="flex:1;min-width:150px;text-transform:uppercase" onkeydown="if(event.key==='Enter')lookupFlight('fa')" />
      <button class="btn ok" onclick="lookupFlight('fa')">🔎 FlightAware</button>
      <button class="btn sec" onclick="lookupFlight('fr24')">FR24</button>
    </div>
    <div id="radarPlanes" class="row" style="margin-bottom:.4rem;gap:.35rem"></div>
    <div class="status" id="atcSt">Auto-detects your active VecRadar airport &amp; opens the free LiveATC.net tower player!</div>
  </div>

  <div class="card">
    <h2>🏎️ PiDrive (BT Pad + 2P + Leaderboard + Audio)</h2>
    <div class="grid" style="margin-bottom:.6rem">
      <div class="kv"><div class="k">BT Controller</div><div class="v" id="drvPad">None</div></div>
      <div class="kv"><div class="k">Global #1 Record</div><div class="v" id="drvTop">---</div></div>
    </div>
    <div class="row" style="margin-bottom:.35rem">
      <input type="text" id="drvName" value="VECPI" maxlength="10" placeholder="Name" style="width:95px" />
      <input type="text" id="drvRoom" value="1234" maxlength="12" placeholder="2P Room" style="width:80px" />
      <button class="btn ok" id="drv2pBtn" onclick="toggleDrv2p()">2P Online: OFF</button>
    </div>
    <div style="font-size:.74rem;color:#94a3b8;margin-bottom:.55rem">
      <strong>2P Online:</strong> Both players enter the same 4-digit room code here and click <strong>2P Online: ON</strong>, then launch <strong>PiDrive</strong> on Vectrex to race live!
    </div>
    <div class="row">
      <button class="btn sec" id="drvVoiceBtn" onclick="toggleDrvVoice()">Voice Callouts: ON</button>
      <button class="btn sec" id="drvMusicBtn" onclick="toggleDrvMusic()">Synthwave: OFF</button>
      <button class="btn sec" id="drvAudioBtn" onclick="unlockBrowserAudio()">🔊 Enable PC Audio</button>
    </div>
    <div class="status" id="drvLb">Leaderboard loading...</div>
  </div>

  <div class="card">
    <h2>Wireless UVMC2 Uploader (via vecwifi.um2)</h2>
    <div class="row" style="margin-bottom:.5rem">
      <input type="file" id="upFile" accept=".um2,.bin,.vec,.v4e" style="flex:1;color:#e6fbff" />
    </div>
    <div class="row">
      <input type="text" id="upPath" value="PORTS/UM2/game.um2" style="flex:1;width:auto" />
      <button class="btn" onclick="doUpload()">Send to Vectrex</button>
    </div>
    <div class="status" id="upSt">Idle — ready to upload.</div>
  </div>

  <div class="card">
    <h2>UVMC2 Serial Test</h2>
    <div class="row">
      <button class="btn" onclick="sendTest()">Send Test Diamond</button>
      <button class="btn sec" onclick="sendStatus()">Send STATUS</button>
    </div>
    <div class="status" id="msg">Ready.</div>
  </div>

  <div class="card">
    <h2>⚡ 1-Click Add-Ons (HDMI TV Mirror &amp; Tailscale Remote)</h2>
    <div class="row" style="margin-bottom:.45rem">
      <button class="btn ok" id="addonHdmiBtn" onclick="addonAction('hdmi_enable')">📺 Install / Enable HDMI Mirror</button>
      <button class="btn sec" id="addonHdmiStopBtn" onclick="addonAction('hdmi_stop')" style="display:none">⏹ Stop HDMI</button>
      <button class="btn ok" id="addonTsBtn" onclick="addonAction('tailscale_up')">🌍 Install / Connect Tailscale</button>
      <a class="btn ok" id="addonTsAuthLink" href="#" target="_blank" style="display:none;text-decoration:none">🔑 Click to Approve Tailscale</a>
      <a class="btn sec" id="addonTsIpLink" href="#" target="_blank" style="display:none;text-decoration:none">🌐 Open Remote URL</a>
    </div>
    <div class="status" id="addonHdmiSt">HDMI TV Mirror: checking...</div>
    <div class="status" id="addonTsSt" style="margin-top:.3rem">Tailscale Remote: checking...</div>
  </div>

  <div class="card">
    <h2>Safe Power Control</h2>
    <div class="row">
      <button class="btn ok" onclick="updateVecPi()">🔄 Update VecPi</button>
      <button class="btn warn" onclick="powerAction('reboot')">Reboot Pi</button>
      <button class="btn danger" onclick="powerAction('shutdown')">Safe Shutdown Pi</button>
    </div>
    <div class="row" style="margin-top:.55rem">
      <button class="btn sec" id="osChkBtn" onclick="osAction('os_check')">🐧 Check Pi OS Updates</button>
      <button class="btn ok" id="osUpgBtn" onclick="osAction('os_upgrade')" style="display:none">⬆️ Install Pi OS Updates</button>
    </div>
    <div style="font-size:.76rem;color:#94a3b8;margin-top:.55rem;line-height:1.45">
      <strong>Update VecPi:</strong> updates Pi companion scripts for Vectrex App Store apps (VecCam, PiDrive, Uploader).<br/>
      <strong>Check Pi OS Updates:</strong> checks for Raspberry Pi OS &amp; board firmware updates.
    </div>
    <div class="status" id="verInfo">Installed: loading...</div>
    <div class="status" id="osInfo">Not checked yet — tap Check Pi OS Updates.</div>
    <div class="status" id="pwrMsg">Wait ~15s until the green LED stays completely off before unplugging power.</div>
  </div>

<script>
let lastVoiceSeq = -1, webAudioCtx = null, synthTimer = null, synthStep = 0;
function unlockBrowserAudio() {
  if (!webAudioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) webAudioCtx = new AC();
  }
  if (webAudioCtx && webAudioCtx.state === 'suspended') webAudioCtx.resume();
  document.getElementById('drvAudioBtn').textContent = '🔊 PC Audio ON';
  browserSpeak('PiDrive audio ready!');
}
let bestVoice = null;
function pickBestVoice() {
  if (!('speechSynthesis' in window)) return null;
  const vs = window.speechSynthesis.getVoices() || [];
  if (!vs.length) return null;
  const prefs = [
    v => /en-US/i.test(v.lang) && /Natural|Online/i.test(v.name) && /Guy|Christopher|Andrew|Eric|Aria|Jenny/i.test(v.name),
    v => /en/i.test(v.lang) && /Natural|Neural|Online/i.test(v.name),
    v => /Google US English/i.test(v.name),
    v => /en-US/i.test(v.lang) && /Google|Samantha|Alex|Daniel/i.test(v.name),
    v => /en/i.test(v.lang)
  ];
  for (const fn of prefs) {
    const hit = vs.find(fn);
    if (hit) { bestVoice = hit; return hit; }
  }
  return vs[0];
}
if ('speechSynthesis' in window) {
  window.speechSynthesis.onvoiceschanged = pickBestVoice;
  pickBestVoice();
}
function browserSpeak(txt) {
  if (!txt || !('speechSynthesis' in window)) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(txt);
    const v = bestVoice || pickBestVoice();
    if (v) u.voice = v;
    u.rate = 1.06; u.pitch = 1.0; u.volume = 1.0;
    window.speechSynthesis.speak(u);
  } catch (e) {}
}
function setBrowserSynth(on) {
  if (on && !synthTimer) {
    if (!webAudioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) webAudioCtx = new AC();
    }
    if (webAudioCtx && webAudioCtx.state === 'suspended') webAudioCtx.resume();
    const bassNotes = [110,110,110,110, 87.31,87.31,87.31,87.31, 130.81,130.81,130.81,130.81, 98,98,98,98];
    const arpNotes  = [220,261.63,329.63,440, 329.63,261.63,220,196];
    synthTimer = setInterval(() => {
      if (!webAudioCtx || webAudioCtx.state !== 'running') return;
      const now = webAudioCtx.currentTime;
      const bFreq = bassNotes[synthStep % bassNotes.length];
      const aFreq = arpNotes[synthStep % arpNotes.length];
      // OutRun bass pulse
      const o1 = webAudioCtx.createOscillator(), g1 = webAudioCtx.createGain();
      o1.type = 'sawtooth'; o1.frequency.setValueAtTime(bFreq, now);
      g1.gain.setValueAtTime(0.11, now); g1.gain.exponentialRampToValueAtTime(0.001, now + 0.21);
      o1.connect(g1); g1.connect(webAudioCtx.destination);
      o1.start(now); o1.stop(now + 0.22);
      // Shimmer arp lead
      const o2 = webAudioCtx.createOscillator(), g2 = webAudioCtx.createGain();
      o2.type = 'triangle'; o2.frequency.setValueAtTime(aFreq, now);
      g2.gain.setValueAtTime(0.07, now); g2.gain.exponentialRampToValueAtTime(0.001, now + 0.16);
      o2.connect(g2); g2.connect(webAudioCtx.destination);
      o2.start(now); o2.stop(now + 0.17);
      synthStep++;
    }, 125); // 120 BPM 16th/8th feel
  } else if (!on && synthTimer) {
    clearInterval(synthTimer); synthTimer = null;
  }
}
let verChecked = false;
async function checkLatestVersion(curVer, curDate) {
  if (verChecked) return;
  verChecked = true;
  const el = document.getElementById('verInfo');
  el.textContent = `Installed: ${curDate} (v${curVer}) — checking App Store...`;
  try {
    const r = await fetch('https://jmp4me444.github.io/vectrex-app-store/vecpi_version.json?t=' + Date.now());
    const d = await r.json();
    if (d.version && d.version !== curVer) {
      el.innerHTML = `Installed: ${curDate} (v${curVer}) • <strong style="color:#34d399">⬆️ Update Available: ${d.date} (v${d.version})</strong> — ${d.notes || ''}`;
    } else {
      el.textContent = `✅ Up to date — Installed: ${curDate} (v${curVer})`;
    }
  } catch (e) {
    el.textContent = `Installed: ${curDate} (v${curVer})`;
  }
}
let relayOn = false, txTestOn = false, drv2pOn = false, drvVoiceOn = true, drvMusicOn = false;
async function refresh() {
  try {
    const r = await fetch('/api/status');
    const d = await r.json();
    document.getElementById('ip').textContent = d.ip;
    if (d.vecpi_version) checkLatestVersion(d.vecpi_version, d.vecpi_date || '');
    if (d.os_update) {
      document.getElementById('osInfo').textContent = d.os_update.status;
      document.getElementById('osChkBtn').disabled = !!d.os_update.busy;
      const ub = document.getElementById('osUpgBtn');
      ub.style.display = (d.os_update.count > 0 && !d.os_update.busy) ? '' : 'none';
    }
    document.getElementById('temp').textContent = d.temp_c != null ? d.temp_c + ' °C' : 'N/A';
    document.getElementById('up').textContent = d.uptime;
    document.getElementById('usb').textContent = d.serial.connected ? 'READY (/dev/ttyGS0)' : ('OFFLINE: ' + (d.serial.last_err || 'waiting'));
    document.getElementById('cnt').textContent = d.serial.rx_lines + ' / ' + d.serial.tx_lines;
    document.getElementById('rcnt').textContent = d.relay.rx_frames + ' / ' + d.relay.tx_frames;
    relayOn = d.relay.enabled;
    txTestOn = d.relay.send_test;
    document.getElementById('relayBtn').textContent = relayOn ? 'Disconnect' : 'Connect Room';
    document.getElementById('relayBtn').className = relayOn ? 'btn danger' : 'btn ok';
    document.getElementById('txTestBtn').textContent = 'Pi Test TX: ' + (txTestOn ? 'ON' : 'OFF');
    document.getElementById('relaySt').textContent = d.relay.status;
    if (d.hdmi) {
      const hb = document.getElementById('hdmiSideBtn');
      if (hb) {
        hb.textContent = d.hdmi.sidebar ? '📺 TV Sidebar: ON' : '📺 TV Sidebar: OFF (Pure CRT)';
        hb.className = d.hdmi.sidebar ? 'btn ok' : 'btn sec';
      }
    }
    if (d.upload_status) document.getElementById('upSt').textContent = d.upload_status;
    if (d.earth) {
      const e = d.earth;
      const modeInfo = e.mode === '3D SKYLINE' ? (`🏙️ 3D SKYLINE (${e.street || e.osm_status || 'ok'})`)
                     : e.mode === '2D STREETS' ? (`🗺️ 2D STREETS (${e.street || e.osm_status || 'ok'})`)
                     : (`🌍 GLOBE • ISS: ${e.iss_lat}, ${e.iss_lon}`);
      const wx = e.weather ? (` • ${e.weather} ${e.local_time || ''}`) : '';
      const pl = e.planes_on ? (` • ✈️ ${e.planes_cnt || 0}`) : '';
      document.getElementById('earthSt').textContent = (e.active ? '🟢 LIVE • ' : 'Idle • ') + e.target + ' • ' + modeInfo + wx + pl + ' • ' + e.zoom + 'x';
      const b3d = document.getElementById('earth3dBtn');
      if (b3d) { b3d.textContent = e.view_3d ? '🔄 3D Orbit: ON' : '🔄 3D Orbit: OFF'; b3d.className = e.view_3d ? 'btn ok' : 'btn sec'; }
      const bpl = document.getElementById('earthPlanesBtn');
      if (bpl) { bpl.textContent = e.planes_on ? `✈️ Planes: ON (${e.planes_cnt || 0})` : '✈️ Planes: OFF'; bpl.className = e.planes_on ? 'btn ok' : 'btn sec'; }
      const bdn = document.getElementById('earthDnBtn');
      if (bdn) { bdn.textContent = e.day_night ? '🌗 Day/Night: ON' : '🌗 Day/Night: OFF'; bdn.className = e.day_night ? 'btn ok' : 'btn sec'; }
    }
    if (d.scope) {
      const s = d.scope;
      document.getElementById('scopeSt').textContent = (s.active ? '🟢 LIVE • ' : 'Idle • ') + s.mode + ' • ' + s.station;
    }
    if (d.bt_speaker) {
      const b = d.bt_speaker;
      const st = document.getElementById('btSpkSt');
      if (st) st.textContent = b.status || 'Ready';
      const sb = document.getElementById('btScanBtn');
      if (sb) { sb.disabled = !!(b.scanning || b.busy); sb.textContent = b.scanning ? '⏳ Scanning (6s)...' : '🔍 Scan Bluetooth'; }
      const dv = document.getElementById('btDevs');
      if (dv && Array.isArray(b.devices)) {
        dv.innerHTML = b.devices.map(dev => {
          const isCur = b.paired_mac && dev.mac === b.paired_mac;
          const escName = (dev.name || dev.mac).replace(/'/g, "\\'");
          return `<button class="btn ${isCur ? 'ok' : 'sec'}" style="padding:.35rem .6rem;font-size:.78rem" onclick="btSpkPair('${dev.mac}','${escName}')">${isCur ? '🔊 ' : '➕ '}${dev.name}</button>`;
        }).join('');
      }
    }
    if (d.remote_cam) initRemoteCam(d.remote_cam);
    if (d.addons) {
      const a = d.addons;
      const hb = document.getElementById('addonHdmiBtn');
      const hsb = document.getElementById('addonHdmiStopBtn');
      const hst = document.getElementById('addonHdmiSt');
      if (hst) hst.textContent = 'HDMI TV Mirror: ' + (a.hdmi_status || '');
      if (hb) {
        hb.disabled = !!a.hdmi_busy;
        hb.textContent = a.hdmi_busy ? '⏳ Working...' : (a.hdmi_active ? '🟢 HDMI Mirror Running' : '📺 Install / Enable HDMI Mirror');
      }
      if (hsb) hsb.style.display = a.hdmi_active ? '' : 'none';
      const tb = document.getElementById('addonTsBtn');
      const tst = document.getElementById('addonTsSt');
      const tal = document.getElementById('addonTsAuthLink');
      const til = document.getElementById('addonTsIpLink');
      if (tst) tst.textContent = 'Tailscale Remote: ' + (a.ts_status || '');
      if (tb) {
        tb.disabled = !!a.ts_busy;
        tb.textContent = a.ts_busy ? '⏳ Setting up Tailscale...' : (a.ts_ip ? '🟢 Tailscale Connected' : (a.ts_installed ? '🌍 Connect Tailscale' : '🌍 Install Tailscale'));
      }
      if (tal) {
        if (a.ts_auth_url) { tal.href = a.ts_auth_url; tal.style.display = ''; }
        else tal.style.display = 'none';
      }
      if (til) {
        if (a.ts_ip) { til.href = 'http://' + a.ts_ip + ':80'; til.textContent = '🌐 http://' + a.ts_ip + ':80'; til.style.display = ''; }
        else til.style.display = 'none';
      }
    }
    if (d.sky) {
      const k = d.sky;
      document.getElementById('skySt').textContent = (k.active ? '🟢 LIVE • ' : 'Idle • ') + k.target + ' • Az ' + Math.round(k.az) + '° • Zoom ' + k.zoom + 'x';
    }
    if (d.space) {
      const sp = d.space;
      document.getElementById('spaceSt').textContent = (sp.active ? '🟢 LIVE • ' : 'Idle • ') + sp.view + ' • ' + sp.craft + ' • Kp ' + sp.kp + ' • Next: ' + (sp.launch_name || '');
    }
    if (d.pitv) {
      const tv = d.pitv;
      const st = document.getElementById('pitvSt');
      const pb = document.getElementById('pitvPlayBtn');
      if (pitvPcAiOn && getPcBaseUrl()) {
        fetch(getPcBaseUrl() + '/api/ai_tv', { method:'POST', headers:{'Content-Type':'application/json'}, body:'{}' })
          .then(r => r.json()).then(j => {
            const at = j.ai_tv || {};
            if (st) st.textContent = (at.playing ? (`⚡ ${at.fps} fps • ${at.segs} vecs • `) : '') + (at.status || 'PC AI Ready');
            if (pb) { pb.disabled = !!at.busy; pb.textContent = at.busy ? '⏳ PC AI Loading...' : '▶ Stream to Vectrex'; }
          }).catch(() => {});
      } else {
        if (st) st.textContent = (tv.playing ? (`🟢 ${tv.fps} fps • ${tv.segs} vecs • `) : '') + (tv.status || 'Ready');
        if (pb) { pb.disabled = !!tv.busy; pb.textContent = tv.busy ? '⏳ Loading...' : '▶ Stream to Vectrex'; }
      }
      const ab = document.getElementById('pitvAudBtn');
      if (ab) { ab.textContent = tv.bt_audio ? '🔊 BT Audio: ON' : '🔇 BT Audio: OFF'; ab.className = tv.bt_audio ? 'btn ok' : 'btn sec'; pitvAudOn = !!tv.bt_audio; }
      const pr = tv.preset || 'classic';
      const br = document.getElementById('pitvPreReal'), bc = document.getElementById('pitvPreCart'), bh = document.getElementById('pitvPreHigh'), bs = document.getElementById('pitvPreScan');
      if (br) br.className = pr === 'classic' ? 'btn ok' : 'btn sec';
      if (bc) bc.className = pr === 'cartoon' ? 'btn ok' : 'btn sec';
      if (bh) bh.className = pr === 'high' ? 'btn ok' : 'btn sec';
      if (bs) bs.className = pr === 'scanline' ? 'btn ok' : 'btn sec';
    }
    if (d.maker) {
      const mk = d.maker;
      const st = document.getElementById('mkSt');
      const bar = document.getElementById('mkBar');
      const secTxt = mk.busy ? (' (' + (mk.build_sec || 0).toFixed(1) + 's elapsed)') : '';
      if (st) st.textContent = (mk.active ? '🟢 VECTREX LIVE • ' : 'Idle • ') + '[' + mk.game_name + '] ' + (mk.status || '') + secTxt + (mk.has_key ? (' • Key: ' + mk.provider) : '');
      if (bar) {
        if (mk.busy) {
          const pct = Math.min(92, Math.max(12, Math.round((mk.build_sec || 0) * 6.5)));
          bar.style.width = pct + '%';
          bar.style.background = '#38e8ff';
        } else if (mk.build_ok) {
          bar.style.width = '100%';
          bar.style.background = '#10b981';
        } else if ((mk.status || '').startsWith('❌')) {
          bar.style.width = '100%';
          bar.style.background = '#ef4444';
        } else {
          bar.style.width = '0%';
        }
      }
      const gb = document.getElementById('mkGenBtn');
      const tb = document.getElementById('mkTweakBtn');
      const cb = document.getElementById('mkCancelBtn');
      if (gb) { gb.disabled = !!mk.busy; gb.textContent = mk.busy ? ('⏳ Building ' + (mk.build_sec || 0).toFixed(0) + 's...') : '✨ Generate Game'; }
      if (tb) tb.disabled = !!mk.busy;
      if (cb) cb.style.display = mk.busy ? '' : 'none';
      const sr = document.getElementById('mkSavedRow');
      if (sr && Array.isArray(mk.saved)) {
        sr.innerHTML = mk.saved.length ? ('<span style="font-size:.76rem;color:#94a3b8;align-self:center">My Games:</span>' + mk.saved.map(n => `<button class="btn ok" style="padding:.3rem .55rem;font-size:.76rem" onclick="mkAct({action:'load_saved',name:'${n}'})">▶ ${n}</button>`).join('')) : '';
      }
    }
    if (d.radar) {
      radarIcao = d.radar.icao || 'KJFK';
      const ab = document.getElementById('atcAutoBtn');
      if (ab) ab.textContent = '🎧 Listen Live ATC (' + radarIcao + ' • ' + (d.radar.airport || '') + ')';
      document.getElementById('atcSt').textContent = (d.radar.active ? '🟢 VecRadar Active: ' + d.radar.airport + ' (' + radarIcao + ') — click a plane below for full flight info!' : 'Auto-detects your active VecRadar airport & opens the free LiveATC.net tower player!');
      const rp = document.getElementById('radarPlanes');
      if (rp && Array.isArray(d.radar.planes)) {
        rp.innerHTML = d.radar.planes.map(p => {
          const info = [p.type, p.alt ? (Math.round(p.alt/100)*100 + 'ft') : ''].filter(Boolean).join(' ');
          return `<button class="btn sec" style="padding:.32rem .55rem;font-size:.75rem" onclick="lookupFlight('fa','${p.flight}')">✈️ ${p.flight}${info ? ' • ' + info : ''}</button>`;
        }).join('');
      }
    }
    if (d.drive) {
      document.getElementById('drvPad').textContent = d.drive.pad_connected ? ('🎮 ' + d.drive.pad_name) : 'None (pair BT pad)';
      document.getElementById('drvTop').textContent = d.drive.top_score ? (d.drive.top_name + ' • ' + d.drive.top_score) : 'No scores yet';
      drv2pOn = !!d.drive.online_2p;
      drvVoiceOn = !!d.drive.voice_on;
      drvMusicOn = !!d.drive.music_on;
      document.getElementById('drv2pBtn').textContent = drv2pOn ? ('2P Room ' + d.drive.room + ' (' + d.drive.peers + 'p)') : '2P Online: OFF';
      document.getElementById('drv2pBtn').className = drv2pOn ? 'btn danger' : 'btn ok';
      document.getElementById('drvVoiceBtn').textContent = 'Voice Callouts: ' + (drvVoiceOn ? 'ON' : 'OFF');
      document.getElementById('drvMusicBtn').textContent = 'Synthwave: ' + (drvMusicOn ? 'ON' : 'OFF');
      setBrowserSynth(drvMusicOn);
      if (d.drive.voice_seq != null) {
        if (lastVoiceSeq >= 0 && d.drive.voice_seq > lastVoiceSeq && drvVoiceOn) browserSpeak(d.drive.voice_text);
        lastVoiceSeq = d.drive.voice_seq;
      }
      const lb = (d.drive.leaderboard || []).slice(0, 5).map((r, i) => `#${i+1} ${r.name} ${r.score} (S${r.stage})`).join(' | ');
      document.getElementById('drvLb').textContent = lb || 'Global leaderboard ready — finish a race to post #1!';
    }
  } catch (e) {
    document.getElementById('usb').textContent = 'Offline / Rebooting...';
  }
}
let radarIcao = 'KJFK';
function openAtc(code) {
  const icao = (code || radarIcao || 'KJFK').trim().toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4);
  if (!icao) return;
  document.getElementById('atcIcao').value = icao;
  window.open('https://www.liveatc.net/search/?icao=' + encodeURIComponent(icao), 'vecpi_atc', 'width=520,height=640');
}
function lookupFlight(site, code) {
  const el = document.getElementById('fltIn');
  const flt = (code || (el ? el.value : '') || '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 10);
  if (!flt) return;
  if (el) el.value = flt;
  const url = site === 'fr24'
    ? 'https://www.flightradar24.com/' + encodeURIComponent(flt)
    : 'https://www.flightaware.com/live/flight/' + encodeURIComponent(flt);
  window.open(url, '_blank');
}
async function toggleRelay() {
  const room = document.getElementById('roomIn').value.trim() || '1234';
  const passphrase = document.getElementById('passIn').value.trim();
  await fetch('/api/relay', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ enabled: !relayOn, room, passphrase })
  });
  refresh();
}
async function toggleHdmiSide() {
  await fetch('/api/hdmi', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({toggle_sidebar:true}) });
  refresh();
}
async function earthGo(target) {
  await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({target}) });
  refresh();
}
async function earthZoom(zoom) {
  await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({zoom}) });
  refresh();
}
async function earthToggle3D() {
  await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({toggle_3d:true}) });
  refresh();
}
async function earthTogglePlanes() {
  await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({toggle_planes:true}) });
  refresh();
}
async function earthToggleDN() {
  await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({toggle_day_night:true}) });
  refresh();
}
async function earthFind() {
  const q = document.getElementById('earthSearch').value.trim();
  if (!q) return;
  document.getElementById('earthSt').textContent = '🔎 Flying to ' + q + '...';
  const r = await fetch('/api/earth', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({search:q}) });
  const j = await r.json();
  if (!j.ok) document.getElementById('earthSt').textContent = '❌ ' + (j.error || 'Not found');
  else refresh();
}
const SCOPE_URLS = [
  'https://stream.nightride.fm/nightride.m4a',
  'https://ice2.somafm.com/groovesalad-128-mp3',
  'https://ice2.somafm.com/defcon-128-mp3',
  'https://ice2.somafm.com/deepspaceone-128-mp3'
];
async function scopeSet(body) {
  await fetch('/api/scope', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  refresh();
}
function scopePlay(idx) {
  scopeSet({station_idx:idx});
  const a = document.getElementById('scopeAudio');
  a.src = SCOPE_URLS[idx];
  a.play().catch(()=>{});
}
function scopeStop() {
  const a = document.getElementById('scopeAudio');
  a.pause(); a.src = '';
}
async function btSpkAction(action) {
  await fetch('/api/bt_speaker', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action}) });
  refresh();
}
async function btSpkPair(mac, name) {
  await fetch('/api/bt_speaker', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action:'pair', mac, name}) });
  refresh();
}
async function addonAction(action) {
  await fetch('/api/addons', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action}) });
  refresh();
}
let rcamOn = false, rcamInited = false;
function getDefaultRcamUrl(cfg) {
  const isTs = location.hostname.startsWith('100.');
  return (isTs ? (cfg.ts_url || cfg.lan_url) : (cfg.lan_url || cfg.ts_url)) || '';
}
function initRemoteCam(cfg) {
  if (rcamInited || !cfg) return;
  rcamInited = true;
  const u = getDefaultRcamUrl(cfg);
  const card = document.getElementById('rcamCard');
  if (card && u) card.style.display = '';
  const pcBtn = document.getElementById('pitvPcAiBtn');
  if (pcBtn && u) {
    pcBtn.style.display = '';
    pitvPcAiOn = false;
    pcBtn.textContent = '⚡ PC AI: OFF (Pi + BT Audio)';
    pcBtn.className = 'btn sec';
  }
  const inp = document.getElementById('rcamUrlIn');
  const ob = document.getElementById('rcamOpenBtn');
  if (inp && u) inp.value = u;
  if (ob && u) ob.href = u;
}
async function remoteCamPower(turnOn) {
  const inp = document.getElementById('rcamUrlIn');
  const base = (inp ? inp.value.trim() : '').replace(/\/+$/, '');
  const wrap = document.getElementById('rcamWrap');
  const img = document.getElementById('rcamImg');
  const ob = document.getElementById('rcamOpenBtn');
  const st = document.getElementById('rcamSt');
  if (!base) { if (st) st.textContent = 'Enter your PC cam URL (e.g. http://192.168.x.x:8085) first.'; return; }
  if (ob) ob.href = base;
  if (turnOn) {
    if (st) st.textContent = '⏳ Starting PC webcam...';
    try {
      await fetch(base + '/api/power?on=1', { method: 'POST' });
    } catch (e) {
      if (st) st.textContent = '⚠️ Could not reach PC cam service at ' + base + ' (is your PC on?)';
      return;
    }
    setTimeout(() => {
      img.src = base + '/stream?t=' + Date.now();
      wrap.style.display = '';
      if (st) st.textContent = '🟢 PC webcam live from ' + base;
    }, 400);
  } else {
    img.src = '';
    wrap.style.display = 'none';
    if (st) st.textContent = '🔴 Stopping PC webcam...';
    try {
      await fetch(base + '/api/power?on=0', { method: 'POST' });
      if (st) st.textContent = '🔴 PC webcam stopped (camera LED off).';
    } catch (e) {
      if (st) st.textContent = 'Cam hidden (PC cam service unreachable).';
    }
  }
}
async function saveRemoteCamUrl() {
  const u = (document.getElementById('rcamUrlIn').value || '').trim().replace(/\/+$/, '');
  const key = location.hostname.startsWith('100.') ? 'ts_url' : 'lan_url';
  const body = {}; body[key] = u;
  await fetch('/api/remote_cam', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  const ob = document.getElementById('rcamOpenBtn');
  if (ob && u) ob.href = u;
  document.getElementById('rcamSt').textContent = '💾 Saved cam URL: ' + u;
}
async function skySet(body) {
  await fetch('/api/sky', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  refresh();
}
async function spaceSet(body) {
  await fetch('/api/space', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  refresh();
}
let pitvAudOn = true, pitvPcAiOn = false;
function getPcBaseUrl() {
  const inp = document.getElementById('rcamUrlIn');
  return (inp ? inp.value.trim() : '').replace(/\/+$/, '');
}
function pitvTogglePcAi() {
  pitvPcAiOn = !pitvPcAiOn;
  const b = document.getElementById('pitvPcAiBtn');
  if (b) {
    b.textContent = pitvPcAiOn ? '⚡ PC AI (PiDiNet GPU): ON' : '⚡ PC AI: OFF';
    b.className = pitvPcAiOn ? 'btn ok' : 'btn sec';
  }
}
async function pitvAct(body) {
  const pcBase = getPcBaseUrl();
  if (body && body.action === 'stop' && pcBase) {
    fetch(pcBase + '/api/ai_tv', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action:'stop'}) }).catch(()=>{});
  }
  if (body && body.action === 'play' && pitvPcAiOn && pcBase) {
    // Stop Pi video decoder, route video through PC MediaPipe AI -> Pi UDP 4242!
    fetch('/api/pitv', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({action:'stop'}) }).catch(()=>{});
    const st = document.getElementById('pitvSt');
    if (st) st.textContent = '⚡ Sending YouTube URL to PC MediaPipe AI...';
    try {
      const r = await fetch(pcBase + '/api/ai_tv', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({action:'play', url:body.url, target_ip:document.getElementById('ip').textContent.trim() || '192.168.1.102', target_port:4242})
      });
      const j = await r.json();
      if (st && j.ai_tv) st.textContent = j.ai_tv.status || '⚡ PC AI streaming to Vectrex!';
      return;
    } catch (e) {
      if (st) st.textContent = '⚠️ PC AI unreachable — falling back to Pi decoder...';
    }
  }
  await fetch('/api/pitv', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  refresh();
}
function pitvPlay() {
  const u = (document.getElementById('pitvUrl').value || '').trim();
  if (!u) { document.getElementById('pitvSt').textContent = 'Paste a YouTube or MP4 URL first!'; return; }
  pitvAct({ action: 'play', url: u, bt_audio: pitvAudOn });
}
function pitvPreset(url) {
  document.getElementById('pitvUrl').value = url;
  pitvAct({ action: 'play', url, bt_audio: pitvAudOn });
}
function pitvToggleAud() {
  pitvAudOn = !pitvAudOn;
  pitvAct({ bt_audio: pitvAudOn });
}
async function mkAct(body) {
  await fetch('/api/maker', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) });
  refresh();
}
function mkGenerate(tweak) {
  const p = (document.getElementById('mkPrompt').value || '').trim();
  if (!p) { document.getElementById('mkSt').textContent = 'Type a game idea first!'; return; }
  mkAct({ action: tweak ? 'tweak' : 'generate', prompt: p });
}
function mkSaveGame() {
  const nm = prompt('Save current game as:', '') || '';
  mkAct({ action: 'save_game', name: nm });
}
function mkSaveKey() {
  const k = (document.getElementById('mkKeyIn').value || '').trim();
  document.getElementById('mkKeyIn').value = '';
  mkAct({ action: 'save_key', api_key: k });
}
let browserRadioMode = '';
function toggleBrowserRadio(kind) {
  const a = document.getElementById('scopeAudio');
  const skyBtn = document.getElementById('skyAudBtn');
  const spBtn = document.getElementById('spaceAudBtn');
  if (browserRadioMode === kind) {
    a.pause(); a.src = ''; browserRadioMode = '';
  } else {
    a.src = (kind === 'sky') ? 'https://ice2.somafm.com/deepspaceone-128-mp3' : 'https://ice2.somafm.com/missioncontrol-128-mp3';
    a.play().catch(()=>{});
    browserRadioMode = kind;
  }
  if (skyBtn) {
    skyBtn.textContent = (browserRadioMode === 'sky') ? '⏹ Mute Browser Audio' : '🎧 Listen in Browser';
    skyBtn.className = (browserRadioMode === 'sky') ? 'btn danger' : 'btn sec';
  }
  if (spBtn) {
    spBtn.textContent = (browserRadioMode === 'space') ? '⏹ Mute Browser Audio' : '🎧 Listen in Browser';
    spBtn.className = (browserRadioMode === 'space') ? 'btn danger' : 'btn sec';
  }
}
async function toggleDrv2p() {
  const room = document.getElementById('drvRoom').value.trim() || '1234';
  const player_name = document.getElementById('drvName').value.trim() || 'VECPI';
  await fetch('/api/drive', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({online_2p:!drv2pOn, room, player_name}) });
  refresh();
}
async function toggleDrvVoice() {
  if (!webAudioCtx) { const AC = window.AudioContext || window.webkitAudioContext; if (AC) webAudioCtx = new AC(); }
  await fetch('/api/drive', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({voice_on:!drvVoiceOn}) });
  refresh();
}
async function toggleDrvMusic() {
  if (!webAudioCtx) { const AC = window.AudioContext || window.webkitAudioContext; if (AC) webAudioCtx = new AC(); }
  if (webAudioCtx && webAudioCtx.state === 'suspended') webAudioCtx.resume();
  await fetch('/api/drive', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({music_on:!drvMusicOn}) });
  refresh();
}
async function toggleTxTest() {
  await fetch('/api/relay', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ send_test: !txTestOn })
  });
  refresh();
}
async function sendTest() {
  const r = await fetch('/api/test_diamond', { method: 'POST' });
  const d = await r.json();
  document.getElementById('msg').textContent = d.message;
  refresh();
}
async function sendStatus() {
  const r = await fetch('/api/send_status', { method: 'POST' });
  const d = await r.json();
  document.getElementById('msg').textContent = d.message;
  refresh();
}
async function osAction(ep) {
  if (ep === 'os_upgrade' && !confirm('Install Raspberry Pi OS & firmware updates now? This may take 1-3 minutes.')) return;
  document.getElementById('osInfo').textContent = ep === 'os_check' ? 'Checking for Pi OS updates...' : 'Starting Pi OS upgrade...';
  try { await fetch('/api/' + ep, { method: 'POST' }); } catch (e) {}
  refresh();
}
async function updateVecPi() {
  if (!confirm('Download latest VecPi scripts from Vectrex App Store and restart?')) return;
  const el = document.getElementById('pwrMsg');
  el.textContent = 'Downloading latest vecpi_dash.py & vecpi_drive.py...';
  try {
    const r = await fetch('/api/self_update', { method: 'POST' });
    const d = await r.json();
    el.textContent = d.message || (d.ok ? 'Updated! Restarting VecPi...' : 'Update failed');
    if (d.ok) setTimeout(() => location.reload(), 3500);
  } catch (e) {
    el.textContent = 'Restarting VecPi... refreshing in 3s.';
    setTimeout(() => location.reload(), 3500);
  }
}
async function powerAction(act) {
  if (!confirm('Are you sure you want to ' + act + ' VecPi?')) return;
  document.getElementById('pwrMsg').textContent = act === 'shutdown' ? 'Shutting down... wait ~15s until green LED stays off!' : 'Rebooting... back in ~40s.';
  try { await fetch('/api/' + act, { method: 'POST' }); } catch (e) {}
}
document.getElementById('upFile').onchange = () => {
  const f = document.getElementById('upFile').files[0];
  if (f) document.getElementById('upPath').value = 'PORTS/UM2/' + f.name;
};
async function doUpload() {
  const f = document.getElementById('upFile').files[0];
  if (!f) { alert('Choose a .um2/.bin/.vec file first'); return; }
  const path = document.getElementById('upPath').value.trim() || ('PORTS/UM2/' + f.name);
  document.getElementById('upSt').textContent = 'Uploading to VecPi...';
  const r = await fetch('/api/upload?path=' + encodeURIComponent(path), { method: 'POST', body: f });
  const d = await r.json();
  document.getElementById('upSt').textContent = d.message || 'Done';
}
refresh();
setInterval(refresh, 600);
</script>
</body>
</html>
"""

CAM_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>VecCam 2-Way (Cloudflare Binary Relay)</title>
<style>
  *{box-sizing:border-box}
  body{margin:0;padding:16px;background:#050507;color:#e5e7eb;font-family:ui-monospace,Menlo,Consolas,monospace}
  h1{margin:0 0 10px;font-size:18px;letter-spacing:.06em}
  .bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:14px}
  input,button,select{background:#11131a;color:#f3f4f6;border:1px solid #374151;border-radius:6px;padding:8px 10px;font-family:inherit;font-size:13px}
  button{cursor:pointer;font-weight:700}
  button.primary{background:#10b981;color:#03140e;border-color:#10b981}
  .status{font-size:12px;color:#9ca3af;margin-left:auto}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px}
  .card{background:#000;border:1px solid #27272a;border-radius:10px;padding:10px}
  .ct{font-size:12px;color:#9ca3af;margin-bottom:8px;display:flex;justify-content:space-between}
  canvas{width:100%;aspect-ratio:4/3;background:#000;border:1px solid #1f2937;border-radius:6px;display:block}
  video{display:none}
</style>
</head>
<body>
  <h1>VECCAM // 2-WAY CLOUDFLARE BINARY RELAY</h1>
  <div class="bar">
    <input id="wsUrl" value="wss://veccam-relay.jmp4me.workers.dev/ws" style="width:310px" />
    <input id="room" value="1234" maxlength="12" style="width:85px" />
    <select id="mode">
      <option value="cam">Webcam Scanlines</option>
      <option value="sim">Test Pattern</option>
    </select>
    <button id="connBtn" class="primary">Connect &amp; Stream</button>
    <span id="st" class="status">Disconnected</span>
  </div>
  <div class="grid">
    <div class="card"><div class="ct"><span>OUTGOING (TO PEER / VECTREX)</span><span id="txFps">0 fps</span></div><canvas id="txCv" width="320" height="240"></canvas></div>
    <div class="card"><div class="ct"><span>INCOMING (FROM PEER / PI)</span><span id="rxFps">0 fps</span></div><canvas id="rxCv" width="320" height="240"></canvas></div>
  </div>
  <video id="video" autoplay playsinline></video>
<script>
const txCv=document.getElementById('txCv'), txCtx=txCv.getContext('2d');
const rxCv=document.getElementById('rxCv'), rxCtx=rxCv.getContext('2d');
const video=document.getElementById('video'), modeEl=document.getElementById('mode');
const connBtn=document.getElementById('connBtn'), st=document.getElementById('st');
const off=document.createElement('canvas'); off.width=64; off.height=48;
const offCtx=off.getContext('2d',{willReadFrequently:true});
let ws=null, stream=null, txC=0, rxC=0;

setInterval(()=>{ document.getElementById('txFps').textContent=txC+' fps'; document.getElementById('rxFps').textContent=rxC+' fps'; txC=0; rxC=0; },1000);

async function ensureCam(){
  if(modeEl.value!=='cam'){ if(stream){stream.getTracks().forEach(t=>t.stop()); stream=null;} return; }
  if(stream) return;
  try{ stream=await navigator.mediaDevices.getUserMedia({video:{width:160,height:120}}); video.srcObject=stream; }
  catch(e){ alert('Webcam error: '+e.message); modeEl.value='sim'; }
}
modeEl.onchange=ensureCam;

connBtn.onclick=async()=>{
  if(ws){ ws.close(); return; }
  await ensureCam();
  const base=document.getElementById('wsUrl').value.trim();
  const room=document.getElementById('room').value.trim()||'1234';
  ws=new WebSocket(base+'?room='+encodeURIComponent(room));
  ws.binaryType='arraybuffer';
  st.textContent='Connecting...';
  ws.onopen=()=>{ connBtn.textContent='Disconnect'; connBtn.classList.remove('primary'); st.textContent='Connected (room '+room+')'; };
  ws.onmessage=(ev)=>{
    if(typeof ev.data==='string'){
      try{ const d=JSON.parse(ev.data); if(d.peers!=null) st.textContent='Room '+room+' • '+d.peers+' peer(s)'; }catch{}
      return;
    }
    const segs=unpackUdp4242(new Uint8Array(ev.data));
    if(segs.length){ drawSegs(rxCtx,rxCv,segs); rxC++; }
  };
  ws.onclose=()=>{ ws=null; connBtn.textContent='Connect & Stream'; connBtn.classList.add('primary'); st.textContent='Disconnected'; };
  ws.onerror=()=>{ st.textContent='WebSocket error'; };
};

function clamp8(v){ return Math.max(-112,Math.min(112,Math.round(v))); }
function packUdp4242(mode,segs){
  const buf=new ArrayBuffer(5+segs.length*5), dv=new DataView(buf);
  dv.setUint8(0,0xAA); dv.setUint8(1,0x55); dv.setUint8(2,mode);
  dv.setUint16(3,segs.length,true);
  let o=5;
  for(const [x0,y0,x1,y1,inten] of segs){
    dv.setInt8(o,clamp8(x0)); dv.setInt8(o+1,clamp8(y0));
    dv.setInt8(o+2,clamp8(x1)); dv.setInt8(o+3,clamp8(y1));
    dv.setUint8(o+4,inten); o+=5;
  }
  return buf;
}
function unpackUdp4242(u8){
  if(u8.length<5||u8[0]!==0xAA||u8[1]!==0x55) return [];
  const dv=new DataView(u8.buffer,u8.byteOffset,u8.byteLength);
  const cnt=Math.min(dv.getUint16(3,true),Math.floor((u8.length-5)/5));
  const out=[]; let o=5;
  for(let i=0;i<cnt;i++){
    out.push([dv.getInt8(o),dv.getInt8(o+1),dv.getInt8(o+2),dv.getInt8(o+3),dv.getUint8(o+4)]);
    o+=5;
  }
  return out;
}
function drawSegs(ctx,cv,segs){
  ctx.fillStyle='#000'; ctx.fillRect(0,0,cv.width,cv.height);
  ctx.lineWidth=1.5;
  for(const [x0,y0,x1,y1,inten] of segs){
    const a=Math.max(0.18,Math.min(1,inten/110));
    ctx.strokeStyle=`rgba(248,250,252,${a.toFixed(2)})`;
    ctx.beginPath();
    ctx.moveTo((x0/224+0.5)*cv.width,(0.5-y0/208)*cv.height);
    ctx.lineTo((x1/224+0.5)*cv.width,(0.5-y1/208)*cv.height);
    ctx.stroke();
  }
}
function makeSim(t){
  const cx=42*Math.cos(t*1.4), cy=34*Math.sin(t*1.9), r=32, a=t*1.2, pts=[];
  for(let i=0;i<4;i++){ const ang=a+i*Math.PI/2; pts.push([cx+Math.cos(ang)*r,cy+Math.sin(ang)*r]); }
  return [
    [pts[0][0],pts[0][1],pts[1][0],pts[1][1],120],
    [pts[1][0],pts[1][1],pts[2][0],pts[2][1],120],
    [pts[2][0],pts[2][1],pts[3][0],pts[3][1],120],
    [pts[3][0],pts[3][1],pts[0][0],pts[0][1],120],
    [0,0,cx,cy,90]
  ];
}
function makeCam(){
  if(!stream||video.readyState<2) return [];
  offCtx.drawImage(video,0,0,off.width,off.height);
  const {data}=offCtx.getImageData(0,0,off.width,off.height);
  const w=off.width, h=off.height, segs=[], stepY=Math.max(1,Math.floor(h/22));
  for(let y=0;y<h&&segs.length<115;y+=stepY){
    const vy=clamp8((0.5-y/Math.max(1,h-1))*196);
    let x=0;
    while(x<w&&segs.length<115){
      const i0=(y*w+(w-1-x))*4;
      const b=0.299*data[i0]+0.587*data[i0+1]+0.114*data[i0+2];
      if(b>=32){
        const x0=x; let bSum=b, cnt=1;
        while(x+1<w){
          const iN=(y*w+(w-1-(x+1)))*4;
          const bN=0.299*data[iN]+0.587*data[iN+1]+0.114*data[iN+2];
          if(Math.abs(bN-(bSum/cnt))<36){ x++; bSum+=bN; cnt++; } else break;
        }
        const vx0=clamp8((x0/Math.max(1,w-1)-0.5)*216);
        const vx1=clamp8((x/Math.max(1,w-1)-0.5)*216);
        const inten=Math.max(24,Math.min(127,Math.floor((bSum/cnt)*0.5)));
        segs.push([vx0,vy,vx1,vy,inten]);
      }
      x++;
    }
  }
  return segs;
}
setInterval(()=>{
  const segs=modeEl.value==='cam'?makeCam():makeSim(performance.now()/1000);
  if(segs.length){
    drawSegs(txCtx,txCv,segs); txC++;
    if(ws&&ws.readyState===WebSocket.OPEN){
      ws.send(packUdp4242(modeEl.value==='cam'?2:1,segs));
    }
  }
},150);
</script>
</body>
</html>
"""


MIRROR_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>VecPi Live Mirror — PiEarth &amp; PiDrive</title>
<style>
  :root{--bg:#03060c;--card:#0a1220;--border:#1b3148;--accent:#38e8ff;--ok:#22c55e;--text:#e6f6ff;--muted:#7ea8bc}
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;background:var(--bg);color:var(--text);min-height:100vh;display:flex;flex-direction:column}
  .bar{display:flex;align-items:center;justify-content:space-between;padding:.6rem 1rem;background:#070e18;border-bottom:1px solid var(--border);gap:.6rem;flex-wrap:wrap}
  .title{font-weight:800;font-size:.95rem;color:#fff;display:flex;align-items:center;gap:.5rem}
  .dot{width:10px;height:10px;border-radius:50%;background:#64748b;display:inline-block}
  .dot.live{background:#22c55e;box-shadow:0 0 10px #22c55e}
  .btns{display:flex;gap:.45rem;flex-wrap:wrap}
  .btn{background:#102235;color:var(--text);border:1px solid var(--border);border-radius:8px;padding:.38rem .72rem;font-size:.8rem;font-weight:700;cursor:pointer;text-decoration:none}
  .btn:hover{border-color:var(--accent);color:var(--accent)}
  .btn.on{background:#0e3a4d;border-color:var(--accent);color:#fff}
  .stage{flex:1;display:flex;align-items:center;justify-content:center;gap:1rem;padding:1rem;flex-wrap:wrap}
  .crt-wrap{position:relative;width:min(76vh, 92vw);aspect-ratio:4/5;background:radial-gradient(circle at 50% 45%,#06131d 0%,#02060a 75%,#000 100%);border:2px solid #1e3a52;border-radius:26px;box-shadow:0 0 40px rgba(56,232,255,.16),inset 0 0 50px rgba(0,0,0,.85);overflow:hidden}
  canvas{width:100%;height:100%;display:block}
  .side{width:min(440px, 92vw);display:none;flex-direction:column;gap:.75rem}
  .side.show{display:flex}
  .panel{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:.85rem 1rem}
  .panel h3{font-size:.82rem;color:var(--accent);text-transform:uppercase;letter-spacing:.06em;margin-bottom:.5rem}
  .kv{display:flex;justify-content:space-between;padding:.28rem 0;border-bottom:1px solid #132436;font-size:.86rem}
  .kv:last-child{border-bottom:none}
  .k{color:var(--muted)} .v{color:#fff;font-weight:700}
  .map-box{height:300px;border-radius:10px;overflow:hidden;border:1px solid var(--border);background:#050b14}
  .map-box iframe{width:100%;height:100%;border:0}
  .speed-big{font-size:2.6rem;font-weight:900;color:#38e8ff;text-shadow:0 0 18px rgba(56,232,255,.5);line-height:1}
</style>
</head>
<body>
  <div class="bar">
    <div class="title"><span class="dot" id="liveDot"></span><span id="hdrTitle">VecPi Live Mirror — Standby</span></div>
    <div class="btns">
      <button class="btn on" id="sideBtn" onclick="toggleSide()">🗺️ Companion Panel: ON</button>
      <button class="btn" id="colorBtn" onclick="cyclePhosphor()">✨ Phosphor: Cyan</button>
      <button class="btn" onclick="goFS()">⛶ Fullscreen</button>
      <a class="btn" href="/">← Dashboard</a>
    </div>
  </div>
  <div class="stage">
    <div class="crt-wrap"><canvas id="crt" width="600" height="750"></canvas></div>
    <div class="side show" id="sidePanel">
      <div class="panel" id="earthPanel">
        <h3>🌍 PiEarth Live Companion</h3>
        <div class="kv"><span class="k">Mode</span><span class="v" id="eMode">---</span></div>
        <div class="kv"><span class="k">Location / Street</span><span class="v" id="eLoc">---</span></div>
        <div class="kv"><span class="k">Weather &amp; Time</span><span class="v" id="eWx">---</span></div>
        <div class="kv"><span class="k">Live Airplanes</span><span class="v" id="ePl">0</span></div>
        <div class="map-box" style="margin-top:.6rem"><iframe id="osmMap" title="Live Map"></iframe></div>
      </div>
      <div class="panel" id="drivePanel" style="display:none">
        <h3>🏎️ PiDrive Telemetry</h3>
        <div style="display:flex;align-items:baseline;gap:.5rem;margin:.3rem 0 .6rem">
          <div class="speed-big" id="dSpd">0</div><span style="color:var(--muted);font-weight:700">MPH</span>
        </div>
        <div class="kv"><span class="k">Zone / Stage</span><span class="v" id="dZone">---</span></div>
        <div class="kv"><span class="k">Distance</span><span class="v" id="dDist">0</span></div>
        <div class="kv"><span class="k">Global #1</span><span class="v" id="dTop">---</span></div>
        <div id="dLb" style="margin-top:.55rem;font-size:.78rem;color:#93c5fd;line-height:1.5"></div>
      </div>
    </div>
  </div>
<script>
const cv = document.getElementById('crt'), ctx = cv.getContext('2d');
let showSide = true, phIdx = 0;
const PHOSPHORS = [
  { name:'Cyan',  rgb:'140,242,255', glow:'#38e8ff' },
  { name:'White', rgb:'235,248,255', glow:'#bfe8ff' },
  { name:'Green', rgb:'110,255,155', glow:'#22c55e' },
  { name:'Amber', rgb:'255,205,95',  glow:'#f59e0b' },
];
const ZONE_COLS = ['#38e8ff','#fb923c','#e879f9','#60a5fa','#22c55e'];
let lastState = { app:'idle', earth:{}, drive:{} };
let lastMapKey = '', roadPhase = 0;

function toggleSide() {
  showSide = !showSide;
  document.getElementById('sidePanel').className = showSide ? 'side show' : 'side';
  const b = document.getElementById('sideBtn');
  b.textContent = showSide ? '🗺️ Companion Panel: ON' : '🗺️ Companion Panel: OFF';
  b.className = showSide ? 'btn on' : 'btn';
}
function cyclePhosphor() {
  phIdx = (phIdx + 1) % PHOSPHORS.length;
  document.getElementById('colorBtn').textContent = '✨ Phosphor: ' + PHOSPHORS[phIdx].name;
}
function goFS() {
  if (!document.fullscreenElement) document.documentElement.requestFullscreen().catch(()=>{});
  else document.exitFullscreen().catch(()=>{});
}

function vx(x){ return (x + 128) * (cv.width / 256); }
function vy(y){ return (128 - y) * (cv.height / 256); }

function drawEarth(e) {
  const ph = PHOSPHORS[phIdx];
  ctx.fillStyle = 'rgba(2, 7, 13, 0.72)';
  ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.lineCap = 'round';
  ctx.shadowColor = ph.glow;
  for (const s of (e.segs || [])) {
    const a = Math.max(0.18, Math.min(1.0, s[4] / 127));
    ctx.strokeStyle = `rgba(${ph.rgb},${a.toFixed(2)})`;
    ctx.lineWidth = s[4] > 100 ? 2.4 : 1.55;
    ctx.shadowBlur = s[4] > 95 ? 10 : 4;
    ctx.beginPath();
    ctx.moveTo(vx(s[0]), vy(s[1]));
    ctx.lineTo(vx(s[2]), vy(s[3]));
    ctx.stroke();
  }
  ctx.font = 'bold 16px ui-monospace,monospace';
  ctx.fillStyle = `rgb(${ph.rgb})`;
  ctx.shadowBlur = 12;
  for (const p of (e.pins || [])) {
    const px = vx(p[0]), py = vy(p[1]);
    ctx.strokeStyle = '#ffffff';
    ctx.lineWidth = 2;
    ctx.beginPath(); ctx.moveTo(px-6,py); ctx.lineTo(px+6,py); ctx.moveTo(px,py-6); ctx.lineTo(px,py+6); ctx.stroke();
    ctx.fillText(p[2], px + 10, py + 5);
  }
  ctx.font = 'bold 21px ui-monospace,monospace';
  ctx.fillStyle = '#ffffff';
  ctx.shadowBlur = 12;
  ctx.fillText(e.top || 'PIEARTH', 24, 42);
  ctx.fillText(e.bot || '', 24, cv.height - 26);
  ctx.shadowBlur = 0;
}

function drawDrive(d) {
  const spd = d.speed || 0, steer = (d.x || 0) / 100.0, stg = Math.max(1, d.stage || 1);
  const col = ZONE_COLS[(stg - 1) % 5];
  roadPhase = (roadPhase + 0.04 + spd * 0.0028) % 1.0;

  ctx.fillStyle = d.evt === 'CRASH' ? 'rgba(90,8,12,0.55)' : 'rgba(3,7,14,0.68)';
  ctx.fillRect(0, 0, cv.width, cv.height);

  const W = cv.width, H = cv.height, horY = H * 0.38;
  ctx.strokeStyle = col; ctx.shadowColor = col; ctx.shadowBlur = 10; ctx.lineWidth = 2;

  // Horizon + Retro Sun / Mountains
  ctx.beginPath(); ctx.moveTo(0, horY); ctx.lineTo(W, horY); ctx.stroke();
  ctx.beginPath(); ctx.arc(W*0.5 - steer*40, horY - 12, 44, Math.PI, 0); ctx.stroke();
  const peaks = [0, 80, 165, 250, 340, 440, 520, 600];
  const phs   = [0, 48, 22, 65, 30, 55, 25, 0];
  ctx.beginPath(); ctx.moveTo(0, horY);
  for (let i=0;i<peaks.length;i++) ctx.lineTo(peaks[i], horY - phs[i]);
  ctx.stroke();

  // 3D Perspective Highway Edges & Scrolling Dashed Centerline
  const vanX = W * 0.5 - steer * 65;
  const botL = W * 0.06 - steer * 110, botR = W * 0.94 - steer * 110;
  ctx.lineWidth = 3;
  ctx.beginPath(); ctx.moveTo(vanX - 14, horY); ctx.lineTo(botL, H); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(vanX + 14, horY); ctx.lineTo(botR, H); ctx.stroke();

  // Scrolling road stripes & roadside pylons
  ctx.lineWidth = 2;
  for (let i = 0; i < 10; i++) {
    const t = ((i + roadPhase) / 10);
    const p = t * t;
    const y = horY + p * (H - horY);
    const xl = (vanX - 14) + p * (botL - (vanX - 14));
    const xr = (vanX + 14) + p * (botR - (vanX + 14));
    const xm = (xl + xr) * 0.5;
    if (i % 2 === 0) {
      const y2 = horY + Math.min(1, (t+0.055)**2) * (H - horY);
      ctx.beginPath(); ctx.moveTo(xm, y); ctx.lineTo(xm, y2); ctx.stroke();
    }
    const ph = 8 + p * 46;
    ctx.beginPath(); ctx.moveTo(xl - 10 - p*25, y); ctx.lineTo(xl - 10 - p*25, y - ph); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(xr + 10 + p*25, y); ctx.lineTo(xr + 10 + p*25, y - ph); ctx.stroke();
  }

  // 2P Rival Car if nearby
  if (d.online_2p && d.rival_dz > -20 && d.rival_dz < 360) {
    const rt = Math.max(0.05, Math.min(1, 1 - d.rival_dz / 360));
    const rp = rt * rt;
    const ry = horY + rp * (H - horY - 60);
    const rx = vanX + ((d.rival_x - d.x) / 100) * (rp * 180);
    const rw = 16 + rp * 54, rh = 10 + rp * 26;
    ctx.strokeStyle = '#ff4fd8'; ctx.shadowColor = '#ff4fd8'; ctx.lineWidth = 2.5;
    ctx.strokeRect(rx - rw/2, ry - rh, rw, rh);
    ctx.font = 'bold 14px monospace'; ctx.fillStyle = '#ff4fd8'; ctx.fillText('P2', rx - 9, ry - rh - 6);
  }

  // Player Vector Sports Car at bottom center
  const cx = W * 0.5, cy = H - 78, tilt = steer * 10;
  ctx.strokeStyle = '#ffffff'; ctx.shadowColor = '#38e8ff'; ctx.shadowBlur = 14; ctx.lineWidth = 2.8;
  ctx.beginPath();
  ctx.moveTo(cx - 58, cy + 28); ctx.lineTo(cx - 52, cy + 2); ctx.lineTo(cx - 32 + tilt, cy - 22);
  ctx.lineTo(cx + 32 + tilt, cy - 22); ctx.lineTo(cx + 52, cy + 2); ctx.lineTo(cx + 58, cy + 28);
  ctx.closePath(); ctx.stroke();
  ctx.beginPath(); ctx.moveTo(cx - 46, cy + 4); ctx.lineTo(cx + 46, cy + 4); ctx.stroke();

  // Top & Bottom HUD
  ctx.font = 'bold 24px ui-monospace,monospace'; ctx.fillStyle = '#fff';
  ctx.fillText(`PIDRIVE  ${spd} MPH`, 24, 42);
  ctx.font = 'bold 18px ui-monospace,monospace'; ctx.fillStyle = col;
  ctx.fillText(`STAGE ${stg} • ${(d.zone||'').toUpperCase()}`, 24, 72);
  if (d.evt) {
    ctx.font = 'bold 30px ui-monospace,monospace'; ctx.fillStyle = d.evt==='CRASH' ? '#ff4444' : '#34d399';
    ctx.fillText(d.evt + '!', W*0.5 - 65, H*0.30);
  }
  ctx.shadowBlur = 0;
}

function drawVM(vm) {
  const ph = PHOSPHORS[phIdx];
  ctx.fillStyle = 'rgba(2, 7, 13, 0.72)';
  ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.lineCap = 'round';
  ctx.shadowColor = ph.glow;
  for (const s of (vm.segs || [])) {
    const a = Math.max(0.18, Math.min(1.0, s[4] / 127));
    ctx.strokeStyle = `rgba(${ph.rgb},${a.toFixed(2)})`;
    ctx.lineWidth = s[4] > 100 ? 2.4 : 1.55;
    ctx.shadowBlur = s[4] > 95 ? 10 : 4;
    ctx.beginPath();
    ctx.moveTo(vx(s[0]), vy(s[1]));
    ctx.lineTo(vx(s[2]), vy(s[3]));
    ctx.stroke();
  }
  ctx.font = 'bold 18px ui-monospace,monospace';
  ctx.fillStyle = '#ffffff';
  ctx.shadowBlur = 10;
  for (const t of (vm.texts || [])) {
    ctx.fillText(t[2], vx(t[0]), vy(t[1]) + 14);
  }
  ctx.shadowBlur = 0;
}

function drawIdle() {
  const ph = PHOSPHORS[phIdx];
  ctx.fillStyle = '#02060b'; ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.strokeStyle = `rgba(${ph.rgb},0.45)`; ctx.shadowColor = ph.glow; ctx.shadowBlur = 12; ctx.lineWidth = 2;
  ctx.beginPath(); ctx.arc(cv.width/2, cv.height/2 - 20, 120, 0, Math.PI*2); ctx.stroke();
  ctx.font = 'bold 26px ui-monospace,monospace'; ctx.fillStyle = `rgb(${ph.rgb})`; ctx.textAlign = 'center';
  ctx.fillText('VECPI LIVE MIRROR', cv.width/2, cv.height/2 - 28);
  ctx.font = '16px ui-monospace,monospace'; ctx.fillStyle = '#94a3b8';
  ctx.fillText('Launch PiEarth or PiDrive on Vectrex', cv.width/2, cv.height/2 + 10);
  ctx.textAlign = 'left'; ctx.shadowBlur = 0;
}

async function poll() {
  try {
    const r = await fetch('/api/mirror');
    lastState = await r.json();
    const live = lastState.app !== 'idle';
    document.getElementById('liveDot').className = live ? 'dot live' : 'dot';
    if (lastState.app === 'earth') {
      const e = lastState.earth;
      document.getElementById('hdrTitle').textContent = `🌍 PiEarth Live Mirror • ${e.mode}`;
      document.getElementById('earthPanel').style.display = 'block';
      document.getElementById('drivePanel').style.display = 'none';
      document.getElementById('eMode').textContent = `${e.mode} (${e.zoom}x)`;
      document.getElementById('eLoc').textContent = e.street || e.target || '---';
      document.getElementById('eWx').textContent = (e.weather || '---') + ' ' + (e.local_time || '');
      document.getElementById('ePl').textContent = (e.planes_cnt || 0) + ' overhead';
      const mk = `${(e.lat||0).toFixed(3)},${(e.lon||0).toFixed(3)},${e.zoom>=2.4?'s':'g'}`;
      if (mk !== lastMapKey && showSide) {
        lastMapKey = mk;
        const sp = e.zoom >= 2.4 ? Math.max(0.0015, 0.014 * Math.pow(0.55, e.zoom - 2.4)) : 18.0;
        const la = e.lat || 0, lo = e.lon || 0;
        document.getElementById('osmMap').src = `https://www.openstreetmap.org/export/embed.html?bbox=${(lo-sp).toFixed(5)},${(la-sp).toFixed(5)},${(lo+sp).toFixed(5)},${(la+sp).toFixed(5)}&layer=mapnik&marker=${la.toFixed(5)},${lo.toFixed(5)}`;
      }
    } else if (lastState.app === 'drive') {
      const d = lastState.drive;
      document.getElementById('hdrTitle').textContent = `🏎️ PiDrive Live Mirror • ${d.zone}`;
      document.getElementById('earthPanel').style.display = 'none';
      document.getElementById('drivePanel').style.display = 'block';
      document.getElementById('dSpd').textContent = d.speed || 0;
      document.getElementById('dZone').textContent = `Stage ${d.stage} • ${d.zone}`;
      document.getElementById('dDist').textContent = (d.dist || 0).toLocaleString() + ' m';
      document.getElementById('dTop').textContent = d.top_score ? `${d.top_name} • ${d.top_score}` : '---';
      document.getElementById('dLb').innerHTML = (d.leaderboard||[]).map((r,i)=>`#${i+1} ${r.name} — ${r.score} (S${r.stage})`).join('<br>');
    } else {
      document.getElementById('hdrTitle').textContent = 'VecPi Live Mirror — Waiting for PiEarth / PiDrive';
    }
  } catch (e) {}
  setTimeout(poll, lastState.app === 'idle' ? 600 : 75);
}

function anim() {
  if (lastState.app === 'earth') drawEarth(lastState.earth);
  else if (lastState.vm && lastState.vm.active) drawVM(lastState.vm);
  else if (lastState.app === 'drive') drawDrive(lastState.drive);
  else drawIdle();
  requestAnimationFrame(anim);
}
poll();
anim();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html):
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/status":
            self._json({
                "hostname": socket.gethostname(),
                "vecpi_version": VECPI_VERSION,
                "vecpi_date": VECPI_DATE,
                "os_update": os_upd_state,
                "ip": get_ip(),
                "temp_c": get_temp_c(),
                "uptime": get_uptime(),
                "serial": ser_state,
                "relay": relay_state,
                "upload_ready": upload_ready,
                "upload_status": upload_status,
                "drive": vecpi_drive.drive_state if vecpi_drive else {},
                "earth": vecpi_earth.earth_state if vecpi_earth else {},
                "scope": vecpi_scope.scope_state if vecpi_scope else {},
                "bt_speaker": bt_speaker_state,
                "addons": addons_state,
                "remote_cam": _load_remote_cam_cfg(),
                "sky": vecpi_sky.sky_state if vecpi_sky else {},
                "space": vecpi_space.space_state if vecpi_space else {},
                "maker": vecpi_maker.maker_state if vecpi_maker else {},
                "pitv": vecpi_tv.tv_state if vecpi_tv else {},
                "radar": {
                    "icao": radar_state["icao"],
                    "airport": radar_state["airport"],
                    "active": (time.monotonic() - radar_state["ts"]) < 25.0,
                    "planes": radar_state["planes"],
                },
                "hdmi": hdmi_state,
            })
        elif self.path == "/api/mirror":
            ef = vecpi_earth.get_mirror_frame() if (vecpi_earth and hasattr(vecpi_earth, "get_mirror_frame")) else {"active": False}
            sf = vecpi_scope.get_mirror_frame() if (vecpi_scope and hasattr(vecpi_scope, "get_mirror_frame")) else {"active": False}
            kf = vecpi_sky.get_mirror_frame() if (vecpi_sky and hasattr(vecpi_sky, "get_mirror_frame")) else {"active": False}
            spf = vecpi_space.get_mirror_frame() if (vecpi_space and hasattr(vecpi_space, "get_mirror_frame")) else {"active": False}
            mkf = vecpi_maker.get_mirror_frame() if (vecpi_maker and hasattr(vecpi_maker, "get_mirror_frame")) else {"active": False}
            df = vecpi_drive.get_mirror_state() if (vecpi_drive and hasattr(vecpi_drive, "get_mirror_state")) else {"active": False}
            with vm_lock:
                vm_act = (time.monotonic() - vm_front["ts"]) < 2.2
                vm = {"active": vm_act, "segs": list(vm_front["segs"]) if vm_act else [], "texts": list(vm_front["texts"]) if vm_act else []}
            if ef.get("active"):
                app = "earth"
            elif sf.get("active"):
                app = "earth"
                ef = sf
            elif kf.get("active"):
                app = "earth"
                ef = kf
            elif spf.get("active"):
                app = "earth"
                ef = spf
            elif mkf.get("active"):
                app = "earth"
                ef = mkf
            elif df.get("active"):
                app = "drive"
            elif vm_act:
                app = "vm"
            else:
                app = "idle"
            self._json({"app": app, "earth": ef, "drive": df, "vm": vm, "hdmi": hdmi_state})
        elif self.path.startswith("/mirror"):
            self._html(MIRROR_HTML)
        elif self.path.startswith("/cam"):
            self._html(CAM_HTML)
        else:
            self._html(DASH_HTML)

    def do_POST(self):
        global relay_cmd_ver
        if self.path == "/api/relay":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            if "room" in data:
                relay_state["room"] = str(data["room"]).strip()[:12] or "1234"
                relay_cmd_ver += 1
            if "passphrase" in data:
                relay_state["passphrase"] = str(data["passphrase"]).strip()[:32]
                relay_cmd_ver += 1
            if "enabled" in data:
                relay_state["enabled"] = bool(data["enabled"])
                relay_cmd_ver += 1
            if "send_test" in data:
                relay_state["send_test"] = bool(data["send_test"])
            self._json({"ok": True, "relay": relay_state})
        elif self.path == "/api/hdmi":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            if data.get("toggle_sidebar"):
                hdmi_state["sidebar"] = not hdmi_state["sidebar"]
            elif "sidebar" in data:
                hdmi_state["sidebar"] = bool(data["sidebar"])
            self._json({"ok": True, "hdmi": hdmi_state})
        elif self.path == "/api/scope":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            self._json(vecpi_scope.update_config(data) if vecpi_scope else {"ok": False})
        elif self.path == "/api/bt_speaker":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            act = str(data.get("action", "")).strip()
            if act == "scan" and not bt_speaker_state["scanning"]:
                threading.Thread(target=_bt_speaker_scan_worker, daemon=True).start()
            elif act == "pair" and data.get("mac") and not bt_speaker_state["busy"]:
                threading.Thread(target=_bt_speaker_pair_worker, args=(str(data["mac"]).upper(), str(data.get("name", ""))), daemon=True).start()
            elif act == "test" and not bt_speaker_state["busy"]:
                threading.Thread(target=_bt_speaker_test_worker, daemon=True).start()
            elif act == "stop_audio":
                bt_radio_play("")
                bt_speaker_state["status"] = "⏹ Bluetooth audio stopped."
            elif act == "disconnect" and data.get("mac") and not bt_speaker_state["busy"]:
                threading.Thread(target=_bt_speaker_disconnect_worker, args=(str(data["mac"]).upper(),), daemon=True).start()
            self._json({"ok": True, "bt_speaker": bt_speaker_state})
        elif self.path == "/api/addons":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            act = str(data.get("action", "")).strip()
            if act == "hdmi_enable" and not addons_state["hdmi_busy"]:
                threading.Thread(target=_addon_hdmi_worker, args=("enable",), daemon=True).start()
            elif act == "hdmi_stop" and not addons_state["hdmi_busy"]:
                threading.Thread(target=_addon_hdmi_worker, args=("stop",), daemon=True).start()
            elif act == "tailscale_up" and not addons_state["ts_busy"]:
                threading.Thread(target=_addon_tailscale_worker, daemon=True).start()
            self._json({"ok": True, "addons": addons_state})
        elif self.path == "/api/remote_cam":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            cfg = _load_remote_cam_cfg()
            if "lan_url" in data: cfg["lan_url"] = str(data["lan_url"]).strip()[:120]
            if "ts_url" in data: cfg["ts_url"] = str(data["ts_url"]).strip()[:120]
            _save_remote_cam_cfg(cfg)
            self._json({"ok": True, "remote_cam": cfg})
        elif self.path == "/api/sky":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            self._json(vecpi_sky.update_config(data) if vecpi_sky else {"ok": False})
        elif self.path == "/api/space":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            self._json(vecpi_space.update_config(data) if vecpi_space else {"ok": False})
        elif self.path == "/api/maker":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            self._json(vecpi_maker.update_config(data) if vecpi_maker else {"ok": False})
        elif self.path == "/api/pitv":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try: data = json.loads(raw.decode("utf-8"))
            except Exception: data = {}
            self._json(vecpi_tv.update_config(data) if vecpi_tv else {"ok": False})
        elif self.path == "/api/earth":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            if vecpi_earth:
                res = vecpi_earth.update_config(data) or {"ok": True}
                res["earth"] = vecpi_earth.earth_state
                self._json(res)
            else:
                self._json({"ok": False, "error": "vecpi_earth not loaded"}, 500)
        elif self.path == "/api/drive":
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                data = {}
            if vecpi_drive:
                vecpi_drive.update_config(data)
                self._json({"ok": True, "drive": vecpi_drive.drive_state})
            else:
                self._json({"ok": False, "error": "vecpi_drive not loaded"}, 500)
        elif self.path == "/api/test_diamond":
            payload = (
                f"STATUS STA {get_ip()}\n"
                "VCAM_CLR\n"
                "VCAM 0 55 55 0\n"
                "VCAM 55 0 0 -55\n"
                "VCAM 0 -55 -55 0\n"
                "VCAM -55 0 0 55\nVCAM_END\n"
            )
            ok = serial_write(payload)
            self._json({"ok": ok, "message": "Sent test diamond to /dev/ttyGS0!" if ok else "Failed: /dev/ttyGS0 not open"})
        elif self.path == "/api/send_status":
            ok = serial_write(f"STATUS STA {get_ip()}\n")
            self._json({"ok": ok, "message": f"Sent STATUS STA {get_ip()}" if ok else "Failed: /dev/ttyGS0 not open"})
        elif self.path == "/api/self_update":
            import urllib.request, py_compile
            base_dir = os.path.dirname(os.path.abspath(__file__))
            base_url = "https://jmp4me444.github.io/vectrex-app-store"
            try:
                for fname in ("vecpi_dash.py", "vecpi_drive.py", "vecpi_earth.py", "vecpi_scope.py", "vecpi_sky.py", "vecpi_space.py", "vecpi_maker.py", "vecpi_tv.py", "vecpi_hdmi.py"):
                    tmp = os.path.join(base_dir, fname + ".tmp")
                    dst = os.path.join(base_dir, fname)
                    req = urllib.request.Request(f"{base_url}/{fname}?t={int(time.time())}", headers={"User-Agent": "VecPi-Updater/1.0"})
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        data = resp.read()
                    if len(data) < 500:
                        raise RuntimeError(f"{fname} download too small")
                    with open(tmp, "wb") as f:
                        f.write(data)
                    py_compile.compile(tmp, doraise=True)
                    os.replace(tmp, dst)
                self._json({"ok": True, "message": "✅ Updated to latest VecPi! Restarting service..."})
                threading.Timer(0.6, lambda: subprocess.Popen(["sudo", "systemctl", "restart", "vecpi-dash.service"])).start()
            except Exception as e:
                self._json({"ok": False, "message": f"Update error: {e}"}, 500)
        elif self.path == "/api/os_check":
            threading.Thread(target=run_os_check, daemon=True).start()
            self._json({"ok": True, "os_update": os_upd_state})
        elif self.path == "/api/os_upgrade":
            threading.Thread(target=run_os_upgrade, daemon=True).start()
            self._json({"ok": True, "os_update": os_upd_state})
        elif self.path == "/api/reboot":
            self._json({"ok": True})
            threading.Timer(0.6, lambda: subprocess.Popen(["sudo", "reboot"])).start()
        elif self.path.startswith("/api/upload"):
            global upload_buf, upload_crc, upload_path, upload_ready, upload_status
            qs = parse_qs(urlparse(self.path).query)
            dest = (qs.get("path", ["PORTS/UM2/game.um2"])[0] or "PORTS/UM2/game.um2").lstrip("/")
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            ctype = self.headers.get("Content-Type", "")
            file_bytes = raw
            if "multipart/form-data" in ctype and "boundary=" in ctype:
                b = ("--" + ctype.split("boundary=")[1].split(";")[0].strip().strip('"')).encode("ascii")
                for part in raw.split(b):
                    if b"\r\n\r\n" in part and b"filename=" in part.split(b"\r\n\r\n", 1)[0]:
                        body = part.split(b"\r\n\r\n", 1)[1]
                        if body.endswith(b"\r\n"):
                            body = body[:-2]
                        file_bytes = body
                        break
            if not file_bytes:
                self._json({"ok": False, "message": "Empty file"}, 400)
                return
            crc = zlib.crc32(file_bytes) & 0xFFFFFFFF
            with upload_lock:
                upload_buf = file_bytes
                upload_crc = crc
                upload_path = dest
                upload_ready = True
                upload_status = f"Buffered {len(file_bytes)} bytes (CRC {crc:08X}). Launch vecwifi.um2 on Vectrex to receive -> SD:/{dest}"
            serial_write(f"UPLOAD_READY {len(file_bytes)} {crc:08X} {dest}\n")
            self._json({"ok": True, "message": upload_status})
        elif self.path == "/api/shutdown":
            self._json({"ok": True})
            threading.Timer(0.6, lambda: subprocess.Popen(["sudo", "shutdown", "-h", "now"])).start()
        else:
            self._json({"ok": False, "error": "not found"}, 404)


if __name__ == "__main__":
    threading.Thread(target=serial_worker, daemon=True).start()
    threading.Thread(target=start_relay_thread, daemon=True).start()
    threading.Thread(target=keyboard_worker, daemon=True).start()
    threading.Thread(target=frame_writer_worker, daemon=True).start()
    threading.Thread(target=drop_folder_worker, daemon=True).start()
    threading.Thread(target=tv_udp_worker, daemon=True).start()
    if vecpi_drive:
        vecpi_drive.start(serial_write)
    if vecpi_earth:
        vecpi_earth.start(serial_write, None)
    if vecpi_scope:
        vecpi_scope.start(serial_write)
    if vecpi_sky:
        vecpi_sky.start(serial_write)
    if vecpi_space:
        vecpi_space.start(serial_write)
    if vecpi_maker:
        vecpi_maker.start(serial_write)
    ThreadingHTTPServer(("0.0.0.0", 80), Handler).serve_forever()
