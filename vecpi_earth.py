#!/usr/bin/env python3
"""
vecpi_earth.py — 3D Wireframe Earth + Live ISS Tracker + Day/Night Terminator for PiEarth
Runs on Raspberry Pi Zero 2 W and streams compact PEB grayscale vectors to piearth.um2.
Automatically activates whenever piearth.um2 sends PE_IN heartbeats!
"""
import json
import math
import threading
import time
import urllib.request

ISS_API = "https://api.wheretheiss.at/v1/satellites/25544"

# Compact real-world continent polylines: list of [(lat, lon), ...] in degrees
CONTINENTS = [
    # North America
    [(60,-165),(70,-155),(70,-130),(60,-95),(52,-56),(45,-65),(40,-74),(30,-81),(25,-80),
     (29,-90),(26,-97),(18,-95),(15,-84),(9,-79),(15,-92),(23,-106),(32,-117),(40,-124),
     (49,-125),(58,-136),(60,-150),(60,-165)],
    # Greenland
    [(60,-44),(68,-53),(77,-68),(82,-35),(74,-20),(65,-38),(60,-44)],
    # South America
    [(10,-75),(11,-62),(5,-52),(-5,-35),(-15,-39),(-23,-43),(-35,-56),(-53,-68),
     (-54,-73),(-40,-74),(-18,-71),(-5,-81),(4,-77),(10,-75)],
    # Europe
    [(36,-9),(43,-9),(48,-4),(51,2),(54,8),(58,6),(64,10),(70,22),(68,38),(59,28),
     (54,20),(46,32),(41,28),(38,24),(40,18),(44,12),(43,5),(36,-5),(36,-9)],
    # UK / Ireland
    [(50,-5),(58,-5),(58,-2),(51,1),(50,-5)],
    # Africa
    [(35,-6),(37,10),(32,15),(31,32),(22,37),(12,44),(11,51),(2,45),(-10,40),(-26,33),
     (-34,25),(-34,18),(-18,12),(-5,12),(4,9),(5,-4),(10,-15),(21,-17),(30,-10),(35,-6)],
    # Madagascar
    [(-13,49),(-25,47),(-25,44),(-15,46),(-13,49)],
    # Asia
    [(42,28),(45,40),(55,60),(68,70),(73,105),(68,170),(60,163),(50,140),(40,130),
     (35,129),(31,121),(22,114),(12,109),(2,103),(16,97),(22,90),(8,77),(23,68),
     (25,56),(13,45),(29,35),(36,36),(42,28)],
    # Japan
    [(31,131),(35,140),(43,145),(40,140),(34,135),(31,131)],
    # Australia
    [(-12,131),(-12,142),(-20,149),(-28,153),(-38,149),(-38,141),(-32,132),
     (-34,115),(-22,114),(-15,124),(-12,131)],
    # Antarctica ring
    [(-72,-60),(-70,0),(-68,70),(-70,140),(-75,-150),(-72,-60)],
]

TARGETS = [
    {"id": "ISS", "name": "ISS LIVE", "lat": 0.0, "lon": 0.0},
    {"id": "NYC", "name": "NEW YORK", "lat": 40.7, "lon": -74.0},
    {"id": "LON", "name": "LONDON", "lat": 51.5, "lon": -0.1},
    {"id": "TYO", "name": "TOKYO", "lat": 35.7, "lon": 139.7},
    {"id": "PAR", "name": "PARIS", "lat": 48.9, "lon": 2.3},
    {"id": "SYD", "name": "SYDNEY", "lat": -33.9, "lon": 151.2},
    {"id": "CAI", "name": "CAIRO", "lat": 30.0, "lon": 31.2},
    {"id": "RIO", "name": "RIO", "lat": -22.9, "lon": -43.2},
    {"id": "LAX", "name": "LOS ANGELES", "lat": 34.0, "lon": -118.2},
    {"id": "FREE", "name": "FREE SPIN", "lat": 18.0, "lon": 0.0},
]

earth_state = {
    "active": False,
    "target": "ISS LIVE",
    "lat": 20.0,
    "lon": -40.0,
    "zoom": 1.0,
    "iss_lat": 0.0,
    "iss_lon": 0.0,
    "iss_alt": 420.0,
    "iss_vel": 27600.0,
    "iss_ok": False,
    "auto_spin": True,
}

_serial_write = None
_speak_fn = None
_last_hb = 0.0
_target_idx = 0
_cur_lat = 20.0
_cur_lon = -40.0
_tgt_lat = 20.0
_tgt_lon = -40.0
_zoom = 1.0
_iss_trail = []
_vec_in = {"jx": 0, "jy": 0, "b1": 0, "b2": 0}


def _iss_poller():
    while True:
        try:
            req = urllib.request.Request(ISS_API, headers={"User-Agent": "VecPiEarth/1.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
            lat = float(d.get("latitude", 0.0))
            lon = float(d.get("longitude", 0.0))
            earth_state["iss_lat"] = round(lat, 2)
            earth_state["iss_lon"] = round(lon, 2)
            earth_state["iss_alt"] = round(float(d.get("altitude", 420.0)), 1)
            earth_state["iss_vel"] = round(float(d.get("velocity", 27600.0)), 0)
            earth_state["iss_ok"] = True
            _iss_trail.append((lat, lon))
            if len(_iss_trail) > 18:
                _iss_trail.pop(0)
        except Exception:
            pass
        time.sleep(10.0)


def select_target(idx_or_id):
    global _target_idx, _tgt_lat, _tgt_lon
    if isinstance(idx_or_id, str):
        for i, t in enumerate(TARGETS):
            if t["id"] == idx_or_id or t["name"] == idx_or_id:
                _target_idx = i
                break
    else:
        _target_idx = int(idx_or_id) % len(TARGETS)
    t = TARGETS[_target_idx]
    earth_state["target"] = t["name"]
    if t["id"] == "FREE":
        earth_state["auto_spin"] = True
        if _speak_fn:
            _speak_fn("Free spin mode.")
    elif t["id"] == "ISS":
        earth_state["auto_spin"] = False
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]
        if _speak_fn:
            _speak_fn(f"Tracking International Space Station. Altitude {int(earth_state['iss_alt'])} kilometers.")
    else:
        earth_state["auto_spin"] = False
        _tgt_lat = t["lat"]
        _tgt_lon = t["lon"]
        if _speak_fn:
            _speak_fn(f"Flying to {t['name'].title()}.")


def _clip_line(x0, y0, x1, y1, xmin=-112.0, xmax=112.0, ymin=-96.0, ymax=102.0):
    """Liang-Barsky line clip to safe Vectrex CRT viewport."""
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if p == 0.0:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1: return None
                if r > t0: t0 = r
            else:
                if r < t0: return None
                if r < t1: t1 = r
    return (int(x0 + t0 * dx), int(y0 + t0 * dy), int(x0 + t1 * dx), int(y0 + t1 * dy))

def _project(lat_deg, lon_deg, cam_lat, cam_lon, radius):
    """Orthographic 3D sphere projection -> (x, y, z_front). z > 0 means front hemisphere."""
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg - cam_lon)
    clat = math.radians(cam_lat)

    # 3D point on unit sphere (rot Y by -cam_lon)
    x0 = math.cos(lat) * math.sin(lon)
    y0 = math.sin(lat)
    z0 = math.cos(lat) * math.cos(lon)

    # Tilt around X by cam_lat
    y1 = y0 * math.cos(clat) - z0 * math.sin(clat)
    z1 = y0 * math.sin(clat) + z0 * math.cos(clat)
    return x0 * radius, y1 * radius, z1


def _render_frame():
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom
    # Apply Vectrex stick & buttons
    jx, jy = _vec_in["jx"], _vec_in["jy"]
    if abs(jx) > 22 or abs(jy) > 22:
        earth_state["auto_spin"] = False
        _tgt_lon = (_tgt_lon + jx * 0.045 + 180.0) % 360.0 - 180.0
        _tgt_lat = max(-75.0, min(75.0, _tgt_lat + jy * 0.035))
        earth_state["target"] = "MANUAL"
    if _vec_in["b1"]:
        _zoom = min(2.2, _zoom + 0.04)
    if _vec_in["b2"]:
        _zoom = max(0.7, _zoom - 0.04)

    # Keep ISS target live if locked on ISS
    if earth_state["target"] == "ISS LIVE" and earth_state["iss_ok"]:
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]

    if earth_state["auto_spin"]:
        _tgt_lon = (_tgt_lon + 1.4 + 180.0) % 360.0 - 180.0

    # Smooth fly-to interpolation (shortest longitude wrap)
    dlon = ((_tgt_lon - _cur_lon + 540.0) % 360.0) - 180.0
    _cur_lon = ((_cur_lon + dlon * 0.22 + 180.0) % 360.0) - 180.0
    _cur_lat += (_tgt_lat - _cur_lat) * 0.22

    earth_state["lat"] = round(_cur_lat, 1)
    earth_state["lon"] = round(_cur_lon, 1)
    earth_state["zoom"] = round(_zoom, 2)

    radius = 70.0 * _zoom
    segs = []

    # 1. Outer Earth horizon circle at TRUE proportional radius (clipped cleanly to viewport)
    for i in range(32):
        a0 = (i / 32.0) * 2.0 * math.pi
        a1 = ((i + 1) / 32.0) * 2.0 * math.pi
        cl = _clip_line(math.cos(a0) * radius, math.sin(a0) * radius,
                        math.cos(a1) * radius, math.sin(a1) * radius)
        if cl:
            segs.append((*cl, 58))

    # 2. Subtle Latitude graticule (Equator + +/-40 deg, clipped cleanly)
    for lat_g in (-40, 0, 40):
        prev = None
        for lon_g in range(-180, 181, 20):
            x, y, z = _project(lat_g, lon_g, _cur_lat, _cur_lon, radius)
            if z > 0.02:
                if prev is not None:
                    cl = _clip_line(prev[0], prev[1], x, y)
                    if cl:
                        segs.append((*cl, 38 if lat_g else 48))
                prev = (x, y)
            else:
                prev = None

    # 3. Real Continent Outlines (proportional to Earth rim, clipped cleanly to viewport)
    for poly in CONTINENTS:
        prev = None
        for lat_p, lon_p in poly:
            x, y, z = _project(lat_p, lon_p, _cur_lat, _cur_lon, radius)
            if z > -0.02:
                if prev is not None:
                    cl = _clip_line(prev[0], prev[1], x, y)
                    if cl:
                        inten = 85 + int(max(0.0, z) * 40.0)
                        segs.append((*cl, inten))
                prev = (x, y)
            else:
                prev = None

    # 4. ISS Live Marker + Orbit Trail
    pins = []
    if earth_state["iss_ok"]:
        ix, iy, iz = _project(earth_state["iss_lat"], earth_state["iss_lon"], _cur_lat, _cur_lon, radius)
        if iz > 0.0 and abs(ix) <= 102 and abs(iy) <= 96:
            pins.append((int(ix), int(iy), "ISS"))
        prev = None
        for tlat, tlon in _iss_trail:
            tx, ty, tz = _project(tlat, tlon, _cur_lat, _cur_lon, radius)
            if tz > 0.0 and abs(tx) <= 112 and abs(ty) <= 104:
                if prev is not None:
                    segs.append((int(prev[0]), int(prev[1]), int(tx), int(ty), 122))
                prev = (tx, ty)
            else:
                prev = None

    # 5. Selected City Pin (if visible on front hemisphere)
    for t in TARGETS:
        if t["id"] in ("ISS", "FREE"):
            continue
        if t["name"] == earth_state["target"] or _zoom >= 1.25:
            cx, cy, cz = _project(t["lat"], t["lon"], _cur_lat, _cur_lon, radius)
            if cz > 0.15 and abs(cx) <= 100 and abs(cy) <= 94 and len(pins) < 3:
                pins.append((int(cx), int(cy), t["id"]))

    # Pack into compact PEB hex lines (11 segs/line, max 195 segs)
    segs = segs[:195]
    out = ["PE_CLR\n"]
    chunk = []
    for x0, y0, x1, y1, inten in segs:
        x0 = max(-116, min(116, x0)); y0 = max(-106, min(106, y0))
        x1 = max(-116, min(116, x1)); y1 = max(-106, min(106, y1))
        chunk.append(f"{x0 & 0xFF:02X}{y0 & 0xFF:02X}{x1 & 0xFF:02X}{y1 & 0xFF:02X}{inten & 0xFF:02X}")
        if len(chunk) == 11:
            out.append("PEB " + "".join(chunk) + "\n")
            chunk.clear()
    if chunk:
        out.append("PEB " + "".join(chunk) + "\n")
    for px, py, lb in pins:
        out.append(f"PE_PIN {px} {py} {lb}\n")

    lat_s = f"{abs(earth_state['iss_lat']):.0f}{'N' if earth_state['iss_lat']>=0 else 'S'}"
    lon_s = f"{abs(earth_state['iss_lon']):.0f}{'E' if earth_state['iss_lon']>=0 else 'W'}"
    top = f"PIEARTH ISS {lat_s} {lon_s}" if earth_state["iss_ok"] else "PIEARTH 3D GLOBE"
    bot = f"{earth_state['target'][:10]} B1/2:ZM B3:GO"
    out.append(f"PE_TOP {top[:25]}\n")
    out.append(f"PE_BOT {bot[:25]}\n")
    out.append("PE_END\n")
    if _serial_write:
        _serial_write("".join(out))


def _render_worker():
    while True:
        if time.monotonic() - _last_hb < 3.0:
            earth_state["active"] = True
            try:
                _render_frame()
            except Exception:
                pass
            time.sleep(0.085)  # ~12 fps smooth 3D rotation
        else:
            earth_state["active"] = False
            time.sleep(0.4)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb
    if line.startswith("PE_IN "):
        _last_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 6:
            _vec_in["jx"] = int(parts[1])
            _vec_in["jy"] = int(parts[2])
            _vec_in["b1"] = int(parts[3])
            _vec_in["b2"] = int(parts[4])
            if int(parts[5]):  # B3 edge -> cycle target!
                select_target(_target_idx + 1)
        return True
    return False


def update_config(data: dict):
    global _zoom
    if "target" in data:
        select_target(str(data["target"]))
    if "zoom" in data:
        _zoom = max(0.7, min(2.2, float(data["zoom"])))
    if "auto_spin" in data:
        earth_state["auto_spin"] = bool(data["auto_spin"])


def start(serial_write_fn, speak_fn=None):
    global _serial_write, _speak_fn
    _serial_write = serial_write_fn
    _speak_fn = speak_fn
    threading.Thread(target=_iss_poller, daemon=True).start()
    threading.Thread(target=_render_worker, daemon=True).start()
