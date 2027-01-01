#!/usr/bin/env python3
"""
vecpi_earth.py — PiEarth Pro for Raspberry Pi Zero 2 W + 1982 Vectrex (UVMC2)
  - 3D Wireframe Globe + Real-Time Day/Night Terminator + Live ISS Tracker
  - Continuous proportional zoom down to Live OpenStreetMap Streets & Full 3D Wireframe Buildings
  - 2D Top-Down Street View <-> 3D Rotatable Skyline Orbit (Button 4)
  - Live Airplanes Overhead (Real-Time ADS-B via airplanes.live / OpenSky) flying above the 3D buildings!
  - Live Local Weather & Local Clock (Open-Meteo, 100% free, zero API keys)
  - Bluetooth Keyboard "Fly Anywhere" search directly on the Vectrex screen!
"""
import json
import math
import threading
import time
import urllib.parse
import urllib.request

ISS_API = "https://api.wheretheiss.at/v1/satellites/25544"
OVERPASS_MIRRORS = [
    "https://overpass.openstreetmap.fr/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]

CONTINENTS = [
    [(60,-165),(70,-155),(70,-130),(60,-95),(52,-56),(45,-65),(40,-74),(30,-81),(25,-80),
     (29,-90),(26,-97),(18,-95),(15,-84),(9,-79),(15,-92),(23,-106),(32,-117),(40,-124),
     (49,-125),(58,-136),(60,-150),(60,-165)],
    [(60,-44),(68,-53),(77,-68),(82,-35),(74,-20),(65,-38),(60,-44)],
    [(10,-75),(11,-62),(5,-52),(-5,-35),(-15,-39),(-23,-43),(-35,-56),(-53,-68),
     (-54,-73),(-40,-74),(-18,-71),(-5,-81),(4,-77),(10,-75)],
    [(36,-9),(43,-9),(48,-4),(51,2),(54,8),(58,6),(64,10),(70,22),(68,38),(59,28),
     (54,20),(46,32),(41,28),(38,24),(40,18),(44,12),(43,5),(36,-5),(36,-9)],
    [(50,-5),(58,-5),(58,-2),(51,1),(50,-5)],
    [(35,-6),(37,10),(32,15),(31,32),(22,37),(12,44),(11,51),(2,45),(-10,40),(-26,33),
     (-34,25),(-34,18),(-18,12),(-5,12),(4,9),(5,-4),(10,-15),(21,-17),(30,-10),(35,-6)],
    [(-13,49),(-25,47),(-25,44),(-15,46),(-13,49)],
    [(42,28),(45,40),(55,60),(68,70),(73,105),(68,170),(60,163),(50,140),(40,130),
     (35,129),(31,121),(22,114),(12,109),(2,103),(16,97),(22,90),(8,77),(23,68),
     (25,56),(13,45),(29,35),(36,36),(42,28)],
    [(31,131),(35,140),(43,145),(40,140),(34,135),(31,131)],
    [(-12,131),(-12,142),(-20,149),(-28,153),(-38,149),(-38,141),(-32,132),
     (-34,115),(-22,114),(-15,124),(-12,131)],
    [(-72,-60),(-70,0),(-68,70),(-70,140),(-75,-150),(-72,-60)],
]

TARGETS = [
    {"id": "ISS",  "name": "ISS LIVE",    "lat":   0.0,    "lon":    0.0},
    {"id": "NYC",  "name": "NEW YORK",    "lat":  40.7580, "lon":  -73.9855},
    {"id": "LON",  "name": "LONDON",      "lat":  51.5007, "lon":   -0.1246},
    {"id": "TYO",  "name": "TOKYO",       "lat":  35.6595, "lon":  139.7004},
    {"id": "PAR",  "name": "PARIS",       "lat":  48.8584, "lon":    2.2945},
    {"id": "SYD",  "name": "SYDNEY",      "lat": -33.8568, "lon":  151.2153},
    {"id": "CAI",  "name": "CAIRO",       "lat":  30.0444, "lon":   31.2357},
    {"id": "RIO",  "name": "RIO",         "lat": -22.9711, "lon":  -43.1822},
    {"id": "LAX",  "name": "LOS ANGELES", "lat":  34.0522, "lon": -118.2437},
    {"id": "FREE", "name": "FREE SPIN",   "lat":  18.0,    "lon":    0.0},
]

STREET_ZOOM_THRESHOLD = 2.40
ZOOM_MIN = 0.70
ZOOM_MAX = 8.20

earth_state = {
    "active": False,
    "mode": "3D GLOBE",
    "target": "ISS LIVE",
    "street": "",
    "lat": 20.0,
    "lon": -40.0,
    "zoom": 1.0,
    "iss_lat": 0.0,
    "iss_lon": 0.0,
    "iss_alt": 420.0,
    "iss_vel": 27600.0,
    "iss_ok": False,
    "auto_spin": True,
    "osm_status": "idle",
    "osm_ways": 0,
    "view_3d": False,
    "planes_on": True,
    "planes_cnt": 0,
    "weather": "",
    "local_time": "",
    "day_night": True,
    "kbd_buf": "",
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
_yaw = 0.42
_pitch = 0.56
_iss_trail = []
_vec_in = {"jx": 0, "jy": 0, "b1": 0, "b2": 0}

# Bluetooth keyboard search buffer & status banner
_kbd_lock = threading.Lock()
_kbd_buf = ""
_kbd_msg = ""
_kbd_msg_until = 0.0

# Cached OpenStreetMap ways
_osm_lock = threading.Lock()
_osm_cache = {"lat": None, "lon": None, "span": None, "ways": [], "err": ""}
_osm_fetching = False
_osm_last_req = 0.0

# Latest rendered frame for live /mirror second-screen display
_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PIEARTH", "bot": "", "ts": 0.0}

def get_mirror_frame() -> dict:
    with _frame_lock:
        return {
            "active": earth_state["active"],
            "mode": earth_state["mode"],
            "target": earth_state["target"],
            "street": earth_state["street"],
            "lat": earth_state["lat"],
            "lon": earth_state["lon"],
            "zoom": earth_state["zoom"],
            "weather": earth_state["weather"],
            "local_time": earth_state["local_time"],
            "planes_cnt": earth_state["planes_cnt"],
            "segs": list(_last_frame["segs"]),
            "pins": list(_last_frame["pins"]),
            "top": _last_frame["top"],
            "bot": _last_frame["bot"],
        }

# Cached live aircraft overhead: list of (lat, lon, alt_ft, track_deg, callsign)
_planes_lock = threading.Lock()
_planes_list = []

# Cached live local weather & local time
_wx_lock = threading.Lock()
_wx_cache = {"lat": None, "lon": None, "hud": "", "full": "", "ltime": ""}


def _zoom_to_span(z: float) -> float:
    sp = 0.011 * (0.50 ** max(0.0, z - STREET_ZOOM_THRESHOLD))
    return max(0.00022, min(0.012, sp))


def _wmo_short(code: int) -> str:
    if code == 0:
        return "CLR"
    if code in (1, 2, 3):
        return "CLD"
    if code in (45, 48):
        return "FOG"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "RAIN"
    if code in (71, 73, 75, 77, 85, 86):
        return "SNOW"
    if code in (95, 96, 99):
        return "STRM"
    return "CLD"


def _solar_position():
    """Return real-time subsolar (lat_deg, lon_deg) and unit vector (sx, sy, sz) in Earth frame."""
    t = time.gmtime()
    doy = t.tm_yday
    utc_h = t.tm_hour + t.tm_min / 60.0 + t.tm_sec / 3600.0
    # Solar declination (degrees)
    decl = 23.44 * math.sin(math.radians((360.0 / 365.0) * (doy - 81)))
    # Subsolar longitude (degrees)
    sub_lon = ((12.0 - utc_h) * 15.0 + 180.0) % 360.0 - 180.0
    slat = math.radians(decl)
    slon = math.radians(sub_lon)
    # Unit vector in Earth-fixed coords (x=cos*sin, y=sin, z=cos*cos)
    sx = math.cos(slat) * math.sin(slon)
    sy = math.sin(slat)
    sz = math.cos(slat) * math.cos(slon)
    return decl, sub_lon, (sx, sy, sz)


def _iss_poller():
    while True:
        try:
            req = urllib.request.Request(ISS_API, headers={"User-Agent": "VecPiEarth/3.0"})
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


def _planes_poller():
    """Fetch live real-world aircraft overhead (airplanes.live primary, OpenSky fallback)."""
    while True:
        if not earth_state["active"] or not earth_state["planes_on"]:
            time.sleep(2.0)
            continue
        lat, lon = _cur_lat, _cur_lon
        in_street = _zoom >= STREET_ZOOM_THRESHOLD
        radius_nm = 12 if in_street else 120
        planes = []
        try:
            url = f"https://api.airplanes.live/v2/point/{lat:.4f}/{lon:.4f}/{radius_nm}"
            req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/3.0 (1982 Vectrex)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                obj = json.loads(r.read().decode("utf-8", errors="ignore"))
            for ac in obj.get("ac", []):
                alat = ac.get("lat")
                alon = ac.get("lon")
                if alat is None or alon is None:
                    continue
                alt = ac.get("alt_baro", 10000)
                try:
                    alt_ft = 0.0 if alt == "ground" else float(alt)
                except Exception:
                    alt_ft = 10000.0
                trk = float(ac.get("track") or 0.0)
                flt = (ac.get("flight") or ac.get("r") or "").strip().upper()
                flt = "".join(c for c in flt if c.isalnum())[:8]
                planes.append((float(alat), float(alon), alt_ft, trk, flt))
        except Exception:
            # Fallback: OpenSky Network
            try:
                d = 0.22 if in_street else 2.0
                url = (
                    f"https://opensky-network.org/api/states/all?"
                    f"lamin={lat - d:.3f}&lomin={lon - d:.3f}&lamax={lat + d:.3f}&lomax={lon + d:.3f}"
                )
                req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/3.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    obj = json.loads(r.read().decode("utf-8", errors="ignore"))
                for st in (obj.get("states") or [])[:40]:
                    alon, alat = st[5], st[6]
                    if alat is None or alon is None:
                        continue
                    alt_ft = float(st[7] or 3000.0) * 3.281
                    trk = float(st[10] or 0.0)
                    flt = "".join(c for c in str(st[1] or "").upper() if c.isalnum())[:8]
                    planes.append((float(alat), float(alon), alt_ft, trk, flt))
            except Exception:
                pass

        # Sort closest to current camera center
        planes.sort(key=lambda p: (p[0] - lat) ** 2 + (p[1] - lon) ** 2)
        with _planes_lock:
            _planes_list[:] = planes[:24]
        earth_state["planes_cnt"] = len(planes)
        time.sleep(8.0)


def _weather_poller():
    """Fetch live local temperature, sky condition, and local clock via free Open-Meteo API."""
    while True:
        if not earth_state["active"]:
            time.sleep(2.5)
            continue
        lat, lon = _cur_lat, _cur_lon
        with _wx_lock:
            wlat, wlon = _wx_cache["lat"], _wx_cache["lon"]
        need = (wlat is None) or (abs(lat - wlat) > 0.25) or (abs(lon - wlon) > 0.25)
        if need:
            try:
                url = (
                    f"https://api.open-meteo.com/v1/forecast?latitude={lat:.3f}&longitude={lon:.3f}"
                    f"&current=temperature_2m,weather_code&temperature_unit=fahrenheit&timezone=auto"
                )
                req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/3.0"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    obj = json.loads(r.read().decode("utf-8", errors="ignore"))
                cur = obj.get("current", {})
                temp_f = int(round(float(cur.get("temperature_2m", 0.0))))
                wcode = int(cur.get("weather_code", 0))
                cond = _wmo_short(wcode)
                t_iso = str(cur.get("time", ""))
                ltime = t_iso.split("T")[1][:5] if "T" in t_iso else ""
                hud = f"{temp_f}F {cond} {ltime}".strip()
                with _wx_lock:
                    _wx_cache["lat"] = lat
                    _wx_cache["lon"] = lon
                    _wx_cache["hud"] = hud
                    _wx_cache["ltime"] = ltime
                earth_state["weather"] = f"{temp_f}°F {cond}"
                earth_state["local_time"] = ltime
            except Exception:
                pass
        time.sleep(5.0)


def _fetch_osm_worker(lat: float, lon: float, span: float):
    global _osm_fetching
    try:
        earth_state["osm_status"] = "fetching"
        cos_lat = max(0.2, math.cos(math.radians(lat)))
        d_lon = span / cos_lat
        ways_raw = []
        last_err = "ERR"

        try:
            sp0 = min(span, 0.0032)
            dl0 = sp0 / cos_lat
            osm_url = (
                f"https://api.openstreetmap.org/api/0.6/map.json?"
                f"bbox={lon - dl0:.5f},{lat - sp0:.5f},{lon + dl0:.5f},{lat + sp0:.5f}"
            )
            req = urllib.request.Request(osm_url, headers={"User-Agent": "VecPiEarth/3.0 (1982 Vectrex)"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                obj = json.loads(resp.read().decode("utf-8", errors="ignore"))
            nodes = {}
            for el in obj.get("elements", []):
                if el.get("type") == "node":
                    nodes[el["id"]] = (el["lat"], el["lon"])
            for el in obj.get("elements", []):
                if el.get("type") != "way":
                    continue
                tags = el.get("tags", {})
                if not ("highway" in tags or "waterway" in tags or "building" in tags):
                    continue
                pts = [nodes[nid] for nid in el.get("nodes", []) if nid in nodes]
                if len(pts) >= 2:
                    ways_raw.append((tags, pts))
        except Exception as e:
            last_err = str(getattr(e, "code", "ERR"))

        if not ways_raw:
            bbox = f"{lat - span:.5f},{lon - d_lon:.5f},{lat + span:.5f},{lon + d_lon:.5f}"
            query = (
                f"[out:json][timeout:12];("
                f'way["highway"]({bbox});'
                f'way["waterway"]({bbox});'
                f'way["building"]({bbox});'
                f");out geom 180;"
            )
            for mirror in OVERPASS_MIRRORS:
                try:
                    req = urllib.request.Request(
                        mirror,
                        data=("data=" + urllib.parse.quote(query)).encode("utf-8"),
                        headers={"User-Agent": "VecPiEarth/3.0 (1982 Vectrex)"},
                    )
                    with urllib.request.urlopen(req, timeout=12) as resp:
                        raw = resp.read().decode("utf-8", errors="ignore")
                    if '"geometry"' in raw:
                        data_obj = json.loads(raw)
                        for el in data_obj.get("elements", []):
                            geom = el.get("geometry")
                            if geom and len(geom) >= 2:
                                ways_raw.append((el.get("tags", {}), [(p["lat"], p["lon"]) for p in geom]))
                        break
                    last_err = "503"
                except Exception as e:
                    last_err = str(getattr(e, "code", "ERR"))

        parsed = []
        for tags, pts in ways_raw:
            raw_name = (
                tags.get("name:en")
                or tags.get("int_name")
                or tags.get("name")
                or tags.get("addr:street")
                or tags.get("ref")
                or ""
            ).strip()
            clean_name = "".join(c.upper() for c in raw_name if 32 <= ord(c) <= 126)[:18].strip() if raw_name else ""
            if sum(c.isalnum() for c in clean_name) < 2:
                clean_name = ""
            if "highway" in tags:
                hw = tags.get("highway", "")
                prio = 0 if hw in ("motorway", "trunk", "primary", "secondary", "tertiary", "residential") else 1
                parsed.append((prio, "road", 0, clean_name, pts))
            elif "waterway" in tags:
                parsed.append((1, "water", 0, clean_name, pts))
            elif "building" in tags:
                bldg_h = 18
                if "building:levels" in tags:
                    try:
                        lv = int(float(str(tags["building:levels"]).split(";")[0]))
                        if lv > 0:
                            bldg_h = min(52, 8 + lv * 3)
                    except Exception:
                        pass
                elif "height" in tags:
                    try:
                        hm = int(float(str(tags["height"]).split()[0]))
                        if hm > 0:
                            bldg_h = min(52, 8 + hm // 2)
                    except Exception:
                        pass
                parsed.append((2, "bldg", bldg_h, clean_name, pts))

        roads = [w for w in parsed if w[1] != "bldg"]
        bldgs = [w for w in parsed if w[1] == "bldg"]
        roads.sort(key=lambda w: w[0])
        bldgs.sort(key=lambda w: (w[4][0][0] - lat) ** 2 + (w[4][0][1] - lon) ** 2)
        ways_clean = (
            [(kind, bh, nm, pts) for (_, kind, bh, nm, pts) in roads[:110]]
            + [(kind, bh, nm, pts) for (_, kind, bh, nm, pts) in bldgs[:150]]
        )

        with _osm_lock:
            _osm_cache["lat"] = lat
            _osm_cache["lon"] = lon
            _osm_cache["span"] = span
            _osm_cache["ways"] = ways_clean
            _osm_cache["err"] = "" if ways_clean else ("NO ROADS" if last_err == "ERR" else f"OSM {last_err}")

        earth_state["osm_ways"] = len(ways_clean)
        earth_state["osm_status"] = f"ok ({len(ways_clean)} ways)" if ways_clean else "empty/ocean"
    finally:
        _osm_fetching = False


def _maybe_trigger_osm(lat: float, lon: float, span: float, force: bool = False):
    global _osm_fetching, _osm_last_req
    if _osm_fetching:
        return
    now = time.monotonic()
    if not force and (now - _osm_last_req < 1.3):
        return
    with _osm_lock:
        clat = _osm_cache["lat"]
        clon = _osm_cache["lon"]
        cspan = _osm_cache["span"]
    need = force or (clat is None)
    if not need:
        dlat = abs(lat - clat)
        dlon = abs(lon - clon) * max(0.2, math.cos(math.radians(lat)))
        if dlat > cspan * 0.42 or dlon > cspan * 0.42:
            need = True
        elif span < cspan * 0.48 or span > cspan * 1.95:
            need = True
    if need:
        _osm_fetching = True
        _osm_last_req = now
        threading.Thread(target=_fetch_osm_worker, args=(lat, lon, span), daemon=True).start()


def toggle_3d_view():
    global _zoom
    if _zoom < STREET_ZOOM_THRESHOLD:
        _zoom = 4.5
        earth_state["view_3d"] = True
        _maybe_trigger_osm(_cur_lat, _cur_lon, _zoom_to_span(_zoom), force=True)
    else:
        earth_state["view_3d"] = not earth_state["view_3d"]


def select_target(idx_or_id):
    global _target_idx, _tgt_lat, _tgt_lon, _cur_lat, _cur_lon, _zoom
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
        if _zoom >= STREET_ZOOM_THRESHOLD:
            _zoom = 1.15
    elif t["id"] == "ISS":
        earth_state["auto_spin"] = False
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]
        if _zoom >= STREET_ZOOM_THRESHOLD:
            _zoom = 1.25
    else:
        earth_state["auto_spin"] = False
        _tgt_lat = t["lat"]
        _tgt_lon = t["lon"]
        if _zoom >= STREET_ZOOM_THRESHOLD:
            _cur_lat = _tgt_lat
            _cur_lon = _tgt_lon
            _maybe_trigger_osm(_cur_lat, _cur_lon, _zoom_to_span(_zoom), force=True)


def search_place(query: str) -> dict:
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom, _kbd_msg, _kbd_msg_until
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Empty query"}
    lat = lon = None
    label = q

    try:
        url = f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(q)}&format=json&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/3.0 (1982 Vectrex)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.loads(r.read().decode("utf-8", errors="ignore"))
        if res:
            lat = float(res[0]["lat"])
            lon = float(res[0]["lon"])
            disp = res[0].get("display_name", q).split(",")[0]
            label = disp or q
    except Exception:
        pass

    if lat is None:
        try:
            url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(q)}&count=1&format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/3.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                res = json.loads(r.read().decode("utf-8", errors="ignore")).get("results", [])
            if res:
                lat = float(res[0]["latitude"])
                lon = float(res[0]["longitude"])
                label = res[0].get("name", q)
        except Exception:
            pass

    if lat is None:
        _kbd_msg = f"NOT FOUND: {q[:12].upper()}"
        _kbd_msg_until = time.monotonic() + 3.0
        return {"ok": False, "error": f"Location not found: {q}"}

    clean = "".join(c.upper() for c in label if 32 <= ord(c) <= 126)[:14].strip() or "CUSTOM"
    earth_state["auto_spin"] = False
    earth_state["target"] = clean
    _tgt_lat = _cur_lat = lat
    _tgt_lon = _cur_lon = lon
    _zoom = 4.6
    _maybe_trigger_osm(lat, lon, _zoom_to_span(_zoom), force=True)
    _kbd_msg = f"FLYING TO {clean}"
    _kbd_msg_until = time.monotonic() + 2.5
    return {"ok": True, "name": clean, "lat": round(lat, 5), "lon": round(lon, 5)}


def handle_kbd(code: int, ch: str = "") -> bool:
    """Handle Bluetooth keyboard typing directly on the Vectrex when PiEarth is active!"""
    global _kbd_buf, _kbd_msg, _kbd_msg_until
    if not earth_state["active"]:
        return False
    with _kbd_lock:
        if code == 14:  # BACKSPACE
            _kbd_buf = _kbd_buf[:-1]
            earth_state["kbd_buf"] = _kbd_buf
            return True
        elif code == 1:  # ESC
            _kbd_buf = ""
            earth_state["kbd_buf"] = ""
            return True
        elif code in (28, 96):  # ENTER
            q = _kbd_buf.strip()
            _kbd_buf = ""
            earth_state["kbd_buf"] = ""
            if q:
                _kbd_msg = f"SEARCH: {q[:14].upper()}"
                _kbd_msg_until = time.monotonic() + 4.0
                threading.Thread(target=search_place, args=(q,), daemon=True).start()
            return True
        elif ch:
            if len(_kbd_buf) < 20:
                _kbd_buf += ch
                earth_state["kbd_buf"] = _kbd_buf
            return True
    return False


def _clip_line(x0, y0, x1, y1, xmin=-112.0, xmax=112.0, ymin=-76.0, ymax=92.0):
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if p == 0.0:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return (int(x0 + t0 * dx), int(y0 + t0 * dy), int(x0 + t1 * dx), int(y0 + t1 * dy))


def _project_globe(lat_deg, lon_deg, cam_lat, cam_lon, radius):
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg - cam_lon)
    clat = math.radians(cam_lat)
    x0 = math.cos(lat) * math.sin(lon)
    y0 = math.sin(lat)
    z0 = math.cos(lat) * math.cos(lon)
    y1 = y0 * math.cos(clat) - z0 * math.sin(clat)
    z1 = y0 * math.sin(clat) + z0 * math.cos(clat)
    return x0 * radius, y1 * radius, z1


def _proj3d(wx, wy, wz, cy, sy_a, cp, sp):
    rx = wx * cy - wy * sy_a
    ry = wx * sy_a + wy * cy
    dy = ry * sp + wz * cp
    dz = ry * cp - wz * sp + 195.0
    if dz < 45.0:
        return None
    inv = 175.0 / dz
    return (rx * inv, dy * inv + 4.0)


def _convex_hull_2d(pts):
    """Monotone-chain 2D convex hull for fast solid-building screen-space occlusion."""
    pts = sorted(set((round(x, 1), round(y, 1)) for x, y in pts))
    if len(pts) <= 2:
        return pts
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _clip_seg_outside_convex(x0, y0, x1, y1, poly, bbox):
    """Cyrus-Beck hidden-line removal: return the visible piece(s) of segment (x0,y0)-(x1,y1)
    that lie OUTSIDE a foreground convex polygon `poly` (CCW)."""
    minx, miny, maxx, maxy = bbox
    if (x0 < minx and x1 < minx) or (x0 > maxx and x1 > maxx) or (y0 < miny and y1 < miny) or (y0 > maxy and y1 > maxy):
        return [(x0, y0, x1, y1)]
    dx, dy = x1 - x0, y1 - y0
    t_enter, t_leave = 0.0, 1.0
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        # Inward normal for CCW polygon: (-(by-ay), bx-ax)
        nx, ny = -(by - ay), (bx - ax)
        num = nx * (x0 - ax) + ny * (y0 - ay)
        den = nx * dx + ny * dy
        if abs(den) < 1e-6:
            if num < 0.0:
                return [(x0, y0, x1, y1)]  # completely outside this edge
        else:
            t = -num / den
            if den > 0.0:
                if t > t_enter:
                    t_enter = t
            else:
                if t < t_leave:
                    t_leave = t
            if t_enter >= t_leave:
                return [(x0, y0, x1, y1)]  # no intersection with interior
    out = []
    if t_enter > 0.02:
        out.append((x0, y0, x0 + dx * t_enter, y0 + dy * t_enter))
    if t_leave < 0.98:
        out.append((x0 + dx * t_leave, y0 + dy * t_leave, x1, y1))
    return out


def _apply_hlr(x0, y0, x1, y1, occluders):
    """Clip a 2D screen segment against all foreground building occluders."""
    pieces = [(x0, y0, x1, y1)]
    for poly, bbox in occluders:
        next_pieces = []
        for ax, ay, bx, by in pieces:
            next_pieces.extend(_clip_seg_outside_convex(ax, ay, bx, by, poly, bbox))
        pieces = next_pieces
        if not pieces:
            break
    return pieces


def _sort_beam_segs(segs):
    """Greedy nearest-endpoint ordering to minimize CRT blank beam jumps (F Flight style!)."""
    if len(segs) <= 2:
        return segs
    rem = list(segs)
    out = [rem.pop(0)]
    while rem:
        cx, cy = out[-1][2], out[-1][3]
        best_i = 0
        best_d = 1e9
        best_flip = False
        for i, (x0, y0, x1, y1, inten) in enumerate(rem):
            d0 = (x0 - cx) ** 2 + (y0 - cy) ** 2
            if d0 < best_d:
                best_d = d0
                best_i = i
                best_flip = False
            d1 = (x1 - cx) ** 2 + (y1 - cy) ** 2
            if d1 < best_d:
                best_d = d1
                best_i = i
                best_flip = True
        x0, y0, x1, y1, inten = rem.pop(best_i)
        out.append((x1, y1, x0, y0, inten) if best_flip else (x0, y0, x1, y1, inten))
    return out


def _draw_plane_chevron(segs, x, y, heading_deg, size=5.5, inten=126):
    """Draw a crisp directional vector airplane chevron rotated to its live compass heading."""
    # Compass heading: 0 deg = North (+y), 90 deg = East (+x)
    rad = math.radians(heading_deg)
    fx, fy = math.sin(rad), math.cos(rad)
    rx, ry = fy, -fx  # right wing normal
    nose = (x + fx * size, y + fy * size)
    lw = (x - fx * size * 0.65 - rx * size * 0.72, y - fy * size * 0.65 - ry * size * 0.72)
    rw = (x - fx * size * 0.65 + rx * size * 0.72, y - fy * size * 0.65 + ry * size * 0.72)
    c1 = _clip_line(nose[0], nose[1], lw[0], lw[1])
    c2 = _clip_line(nose[0], nose[1], rw[0], rw[1])
    if c1:
        segs.append((*c1, inten))
    if c2:
        segs.append((*c2, inten))


def _pt_seg_dist2(x0, y0, x1, y1) -> float:
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    if l2 <= 1e-6:
        return x0 * x0 + y0 * y0
    t = max(0.0, min(1.0, -(x0 * dx + y0 * dy) / l2))
    px, py = x0 + t * dx, y0 + t * dy
    return px * px + py * py


def _find_nearest_street(ways, d_lon, span) -> str:
    best_name = ""
    best_d2 = 1e9
    for kind, _bh, name, pts in ways:
        if not name:
            continue
        bias = 0.65 if kind == "road" else 1.0
        px = py = None
        for plat, plon in pts:
            sx = ((plon - _cur_lon) / d_lon) * 100.0
            sy = ((plat - _cur_lat) / span) * 90.0
            if px is not None:
                d2 = _pt_seg_dist2(px, py, sx, sy) * bias
                if d2 < best_d2:
                    best_d2 = d2
                    best_name = name
            else:
                d2 = (sx * sx + sy * sy) * bias
                if d2 < best_d2:
                    best_d2 = d2
                    best_name = name
            px, py = sx, sy
    return best_name if best_d2 < 8500.0 else ""


def _render_street_mode():
    span = _zoom_to_span(_zoom)
    cos_lat = max(0.2, math.cos(math.radians(_cur_lat)))
    d_lon = span / cos_lat

    _maybe_trigger_osm(_cur_lat, _cur_lon, span)

    with _osm_lock:
        ways = list(_osm_cache["ways"])
        err = _osm_cache["err"]

    near_street = _find_nearest_street(ways, d_lon, span) if ways else ""
    earth_state["street"] = near_street

    segs = []
    pins = []
    in_3d = bool(earth_state["view_3d"])

    if in_3d:
        cy, sy_a = math.cos(_yaw), math.sin(_yaw)
        cp, sp = math.cos(_pitch), math.sin(_pitch)

        corners = [(-95.0, -85.0), (95.0, -85.0), (95.0, 85.0), (-95.0, 85.0)]
        for i in range(4):
            p0 = _proj3d(corners[i][0], corners[i][1], 0.0, cy, sy_a, cp, sp)
            p1 = _proj3d(corners[(i + 1) % 4][0], corners[(i + 1) % 4][1], 0.0, cy, sy_a, cp, sp)
            if p0 and p1:
                cl = _clip_line(p0[0], p0[1], p1[0], p1[1])
                if cl:
                    segs.append((*cl, 36))

        if ways:
            road_ways = [w for w in ways if w[0] != "bldg"]
            bldg_ways = [w for w in ways if w[0] == "bldg"]

            # F Flight-style 3D Pipeline:
            # 1) Sort buildings front-to-back in camera space (dz ascending)
            # 2) Backface-cull hidden back walls + Distance LOD (Near/Mid/Far)
            # 3) True 2D Hidden-Line Removal (HLR) against foreground building silhouettes
            # 4) Short-line culling + beam-jump sorting for rock-steady CRT output
            h_boost = min(2.4, max(1.1, 0.0018 / max(0.00022, span)))
            bldg_items = []
            for _kind, bldg_h, _name, pts in bldg_ways:
                wpts = []
                for plat, plon in pts:
                    wx = ((plon - _cur_lon) / d_lon) * 96.0
                    wy = ((plat - _cur_lat) / span) * 86.0
                    if abs(wx) <= 135.0 and abs(wy) <= 125.0:
                        if not wpts or (wx - wpts[-1][0]) ** 2 + (wy - wpts[-1][1]) ** 2 >= 12.0:
                            wpts.append((wx, wy))
                if len(wpts) < 3:
                    continue
                if wpts[0] == wpts[-1]:
                    wpts.pop()
                if len(wpts) < 3:
                    continue
                # Ensure CCW winding so outward wall normals are consistent
                area2 = sum(
                    wpts[i][0] * wpts[(i + 1) % len(wpts)][1] - wpts[(i + 1) % len(wpts)][0] * wpts[i][1]
                    for i in range(len(wpts))
                )
                if area2 < 0.0:
                    wpts.reverse()
                cx_w = sum(p[0] for p in wpts) / len(wpts)
                cy_w = sum(p[1] for p in wpts) / len(wpts)
                ry_c = cx_w * sy_a + cy_w * cy
                dz_c = ry_c * cp + 195.0
                if dz_c < 48.0:
                    continue
                bldg_items.append((dz_c, float(bldg_h) * h_boost, wpts))

            bldg_items.sort(key=lambda it: it[0])  # Nearest to camera first!

            occluders = []  # [(ccw_hull, (minx, miny, maxx, maxy)), ...]
            bldg_segs = []

            for dz_c, h, wpts in bldg_items:
                if len(bldg_segs) >= 118:
                    break
                n_v = len(wpts)
                bot_p = [_proj3d(wx, wy, 0.0, cy, sy_a, cp, sp) for wx, wy in wpts]
                top_p = [_proj3d(wx, wy, h, cy, sy_a, cp, sp) for wx, wy in wpts]
                if any(p is None for p in bot_p) or any(p is None for p in top_p):
                    continue

                # Distance LOD + Depth-Cued Brightness
                # Near (dz < 215): full front walls + roof + pillars + mid-band
                # Mid  (215..285): roof + front pillars
                # Far  (>= 285):   roof outline only
                depth_fade = max(0.58, min(1.0, 235.0 / max(120.0, dz_c)))
                roof_br = int(124 * depth_fade)
                wall_br = int(94 * depth_fade)
                base_br = int(64 * depth_fade)

                # Determine front-facing walls (outward normal facing toward camera in rotated XY)
                # Camera looks along +ry, so viewer is at ry = -inf -> outward normal has ny_cam < 0!
                front_edge = [False] * n_v
                front_vert = [False] * n_v
                for i in range(n_v):
                    j = (i + 1) % n_v
                    # Edge vector in world XY (CCW -> outward normal is (ey, -ex))
                    ex = wpts[j][0] - wpts[i][0]
                    ey = wpts[j][1] - wpts[i][1]
                    nx_w, ny_w = ey, -ex
                    # Rotate normal into camera Y (depth axis)
                    ny_cam = nx_w * sy_a + ny_w * cy
                    if ny_cam < 0.0:
                        front_edge[i] = True
                        front_vert[i] = True
                        front_vert[j] = True

                cand = []
                # Rooftop (always visible from above)
                for i in range(n_v):
                    j = (i + 1) % n_v
                    cand.append((top_p[i][0], top_p[i][1], top_p[j][0], top_p[j][1], roof_br))
                # Front-facing walls & vertical edges (back walls culled!)
                if dz_c < 285.0:
                    for i in range(n_v):
                        if front_vert[i]:
                            cand.append((bot_p[i][0], bot_p[i][1], top_p[i][0], top_p[i][1], wall_br))
                if dz_c < 225.0:
                    for i in range(n_v):
                        if front_edge[i]:
                            j = (i + 1) % n_v
                            cand.append((bot_p[i][0], bot_p[i][1], bot_p[j][0], bot_p[j][1], base_br))
                            if h >= 34.0 and _zoom >= 5.2:
                                ma = _proj3d(wpts[i][0], wpts[i][1], h * 0.5, cy, sy_a, cp, sp)
                                mb = _proj3d(wpts[j][0], wpts[j][1], h * 0.5, cy, sy_a, cp, sp)
                                if ma and mb:
                                    cand.append((ma[0], ma[1], mb[0], mb[1], int(54 * depth_fade)))

                # Clip every candidate edge against all closer buildings (true HLR!)
                for x0, y0, x1, y1, inten in cand:
                    if len(bldg_segs) >= 118:
                        break
                    cl = _clip_line(x0, y0, x1, y1)
                    if not cl:
                        continue
                    for px0, py0, px1, py1 in _apply_hlr(cl[0], cl[1], cl[2], cl[3], occluders):
                        if (px1 - px0) ** 2 + (py1 - py0) ** 2 >= 4.0:  # Short-line culling
                            bldg_segs.append((int(round(px0)), int(round(py0)), int(round(px1)), int(round(py1)), inten))
                            if len(bldg_segs) >= 118:
                                break

                # Register this building's solid screen silhouette as an occluder for farther buildings & roads!
                hull = _convex_hull_2d(bot_p + top_p)
                if len(hull) >= 3:
                    xs_h = [p[0] for p in hull]
                    ys_h = [p[1] for p in hull]
                    if (max(xs_h) - min(xs_h)) >= 4.0 and (max(ys_h) - min(ys_h)) >= 4.0:
                        occluders.append((hull, (min(xs_h), min(ys_h), max(xs_h), max(ys_h))))

            # Roads (also hidden-line-clipped behind solid foreground buildings!)
            road_segs = []
            for kind, _bh, _name, pts in road_ways:
                if len(road_segs) >= 48:
                    break
                px = py = None
                for plat, plon in pts:
                    if len(road_segs) >= 48:
                        break
                    wx = ((plon - _cur_lon) / d_lon) * 96.0
                    wy = ((plat - _cur_lat) / span) * 86.0
                    if abs(wx) > 135.0 or abs(wy) > 125.0:
                        px = py = None
                        continue
                    if px is not None:
                        dx, dy = wx - px, wy - py
                        if dx * dx + dy * dy >= 14.0:
                            a = _proj3d(px, py, 0.0, cy, sy_a, cp, sp)
                            b = _proj3d(wx, wy, 0.0, cy, sy_a, cp, sp)
                            if a and b:
                                cl = _clip_line(a[0], a[1], b[0], b[1])
                                if cl:
                                    rbr = 114 if kind == "road" else 80
                                    for px0, py0, px1, py1 in _apply_hlr(cl[0], cl[1], cl[2], cl[3], occluders):
                                        if (px1 - px0) ** 2 + (py1 - py0) ** 2 >= 4.0:
                                            road_segs.append((int(round(px0)), int(round(py0)), int(round(px1)), int(round(py1)), rbr))
                                            if len(road_segs) >= 48:
                                                break
                            px, py = wx, wy
                    else:
                        px, py = wx, wy

            segs.extend(_sort_beam_segs(road_segs + bldg_segs))
        else:
            for g in (-60.0, -30.0, 0.0, 30.0, 60.0):
                p0 = _proj3d(g, -80.0, 0.0, cy, sy_a, cp, sp)
                p1 = _proj3d(g,  80.0, 0.0, cy, sy_a, cp, sp)
                if p0 and p1:
                    cl = _clip_line(p0[0], p0[1], p1[0], p1[1])
                    if cl:
                        segs.append((*cl, 36))
                q0 = _proj3d(-80.0, g, 0.0, cy, sy_a, cp, sp)
                q1 = _proj3d( 80.0, g, 0.0, cy, sy_a, cp, sp)
                if q0 and q1:
                    cl = _clip_line(q0[0], q0[1], q1[0], q1[1])
                    if cl:
                        segs.append((*cl, 36))

        # Live Airplanes flying UP IN THE SKY above the 3D buildings!
        if earth_state["planes_on"]:
            with _planes_lock:
                plist = list(_planes_list)
            # Map aircraft within ~8x street span into the sky dome overhead
            sky_span = max(span * 5.0, 0.045)
            sky_dlon = sky_span / cos_lat
            for alat, alon, alt_ft, trk, flt in plist[:6]:
                wx = ((alon - _cur_lon) / sky_dlon) * 90.0
                wy = ((alat - _cur_lat) / sky_span) * 80.0
                if abs(wx) > 105.0 or abs(wy) > 95.0:
                    continue
                wz = 44.0 + min(34.0, max(0.0, alt_ft / 1000.0))
                pp = _proj3d(wx, wy, wz, cy, sy_a, cp, sp)
                if pp and -102 <= pp[0] <= 102 and -68 <= pp[1] <= 86:
                    _draw_plane_chevron(segs, pp[0], pp[1], trk - math.degrees(_yaw), size=6.0, inten=126)
                    if flt and len(pins) < 2:
                        pins.append((int(pp[0]), int(pp[1]), flt))
    else:
        segs.append((-112, -76, 112, -76, 34))
        segs.append((112, -76, 112, 92, 34))
        segs.append((112, 92, -112, 92, 34))
        segs.append((-112, 92, -112, -76, 34))

        segs.append((-5, 8, 5, 8, 96))
        segs.append((0, 3, 0, 13, 96))

        if ways:
            road_ways = [w for w in ways if w[0] != "bldg"]
            bldg_ways = [w for w in ways if w[0] == "bldg"]
            bldg_ways.sort(key=lambda w: (w[3][0][0] - _cur_lat) ** 2 + (w[3][0][1] - _cur_lon) ** 2)

            for kind, _bldg_h, _name, pts in road_ways:
                if len(segs) >= 74:
                    break
                inten = 120 if kind == "road" else 84
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 74:
                        break
                    sx = ((plon - _cur_lon) / d_lon) * 106.0
                    sy = ((plat - _cur_lat) / span) * 82.0 + 8.0
                    if px is not None:
                        dx, dy = sx - px, sy - py
                        if dx * dx + dy * dy >= 12.0:
                            cl = _clip_line(px, py, sx, sy)
                            if cl:
                                segs.append((*cl, inten))
                            px, py = sx, sy
                    else:
                        px, py = sx, sy

            do_25d = (_zoom >= 4.4)
            ext_scale = min(1.35, max(0.45, (_zoom - 4.0) * 0.32)) if do_25d else 0.0
            for _kind, bldg_h, _name, pts in bldg_ways:
                if len(segs) >= 178:
                    break
                ox = bldg_h * 0.22 * ext_scale
                oy = bldg_h * 0.42 * ext_scale
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 178:
                        break
                    sx = ((plon - _cur_lon) / d_lon) * 106.0
                    sy = ((plat - _cur_lat) / span) * 82.0 + 8.0
                    if px is not None:
                        dx, dy = sx - px, sy - py
                        if dx * dx + dy * dy >= (14.0 if do_25d else 9.0):
                            cl = _clip_line(px, py, sx, sy)
                            if cl:
                                segs.append((*cl, 58 if do_25d else 76))
                            if do_25d and oy >= 3.0 and len(segs) < 178:
                                cl_top = _clip_line(px + ox, py + oy, sx + ox, sy + oy)
                                if cl_top:
                                    segs.append((*cl_top, 114))
                                if len(segs) < 178:
                                    cl_side = _clip_line(px, py, px + ox, py + oy)
                                    if cl_side:
                                        segs.append((*cl_side, 84))
                            px, py = sx, sy
                    else:
                        px, py = sx, sy
        else:
            for gx in (-70, -35, 0, 35, 70):
                segs.append((gx, -72, gx, 88, 32))
            for gy in (-52, -22, 8, 38, 68):
                segs.append((-108, gy, 108, gy, 32))

        # Live Airplanes flying across the 2D city radar overlay!
        if earth_state["planes_on"]:
            with _planes_lock:
                plist = list(_planes_list)
            sky_span = max(span * 5.0, 0.045)
            sky_dlon = sky_span / cos_lat
            for alat, alon, _alt_ft, trk, flt in plist[:6]:
                px = ((alon - _cur_lon) / sky_dlon) * 100.0
                py = ((alat - _cur_lat) / sky_span) * 78.0 + 8.0
                if -102 <= px <= 102 and -68 <= py <= 86:
                    _draw_plane_chevron(segs, px, py, trk, size=5.5, inten=126)
                    if flt and len(pins) < 2:
                        pins.append((int(px), int(py), flt))

    # Top HUD: Mode + Live Weather & Local Clock!
    with _wx_lock:
        wx_hud = _wx_cache["hud"]
    if _osm_fetching:
        top = f"LOADING MAP {wx_hud}"[:25]
    elif not ways and err:
        top = f"{err} {wx_hud}"[:25]
    else:
        tag = "3D" if in_3d else "2D"
        if wx_hud:
            top = f"{tag} {wx_hud}"
        else:
            lat_s = f"{abs(_cur_lat):.2f}{'N' if _cur_lat >= 0 else 'S'}"
            lon_s = f"{abs(_cur_lon):.2f}{'E' if _cur_lon >= 0 else 'W'}"
            top = f"{tag} {lat_s} {lon_s}"

    # Bottom HUD: Bluetooth keyboard typing takes priority, else live street name + B4 hint!
    b4_hint = "B4:2D" if in_3d else "B4:3D"
    now = time.monotonic()
    with _kbd_lock:
        kb = _kbd_buf
    if kb:
        bot = f"GO> {kb[-18:]}_"
    elif now < _kbd_msg_until and _kbd_msg:
        bot = _kbd_msg[:25]
    elif near_street:
        bot = f"{near_street[:18]} {b4_hint}"
    else:
        bot = f"{earth_state['target'][:14]} {b4_hint}"
    return segs, pins, top, bot


def _render_globe_mode():
    radius = 70.0 * _zoom
    segs = []
    pins = []

    sun_lat, sun_lon, (sx_u, sy_u, sz_u) = _solar_position()
    do_dn = bool(earth_state["day_night"])

    # 1. Outer Earth horizon circle (proportional):
    #    When fully inside viewport (r <= 74), send as a single SDK v1.6.0 fast curve (PE_CIR)
    #    on the Vectrex CRT (saves 32 straight segments!), while keeping mirror_segs complete.
    fast_cir_r = int(round(radius)) if radius <= 74.0 else 0
    cir_segs = []
    for i in range(32):
        a0 = (i / 32.0) * 2.0 * math.pi
        a1 = ((i + 1) / 32.0) * 2.0 * math.pi
        cl = _clip_line(math.cos(a0) * radius, math.sin(a0) * radius,
                        math.cos(a1) * radius, math.sin(a1) * radius)
        if cl:
            cir_segs.append((*cl, 58))
    if not fast_cir_r:
        segs.extend(cir_segs)

    # 2. Equator + +/-40 deg graticule (as smooth SDK v1.6.0 fast-curve splines!)
    splines = []   # list of (inten, [(x, y), ...])
    mirror_extra = list(cir_segs) if fast_cir_r else []

    def _emit_chain(chain, inten):
        if len(chain) < 2:
            return
        # Always add segments to mirror_extra so HDMI TV & web mirror see the exact curve
        for k in range(len(chain) - 1):
            cl = _clip_line(chain[k][0], chain[k][1], chain[k + 1][0], chain[k + 1][1])
            if cl:
                mirror_extra.append((*cl, inten))
        # On Vectrex CRT, send chains of >=4 inside-viewport points as a single smooth fast spline!
        inside = [(int(x), int(y)) for (x, y) in chain if -112 <= x <= 112 and -76 <= y <= 92]
        if len(inside) >= 4 and len(splines) < 22:
            splines.append((inten, inside[:26]))
        else:
            for k in range(len(chain) - 1):
                cl = _clip_line(chain[k][0], chain[k][1], chain[k + 1][0], chain[k + 1][1])
                if cl:
                    segs.append((*cl, inten))

    for lat_g in (-40, 0, 40):
        chain = []
        for lon_g in range(-180, 181, 20):
            x, y, z = _project_globe(lat_g, lon_g, _cur_lat, _cur_lon, radius)
            if z > 0.02:
                chain.append((x, y))
            else:
                _emit_chain(chain, 34 if lat_g else 44)
                chain = []
        _emit_chain(chain, 34 if lat_g else 44)

    # 3. Real-Time Day/Night Terminator Great Circle (as a smooth fast-curve spline!)
    if do_dn:
        if abs(sy_u) < 0.9:
            ux, uy, uz = -sz_u, 0.0, sx_u
        else:
            ux, uy, uz = 1.0, 0.0, 0.0
        ul = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
        ux, uy, uz = ux / ul, uy / ul, uz / ul
        vx = sy_u * uz - sz_u * uy
        vy = sz_u * ux - sx_u * uz
        vz = sx_u * uy - sy_u * ux
        chain = []
        for k in range(37):
            ang = (k / 36.0) * 2.0 * math.pi
            ca, sa = math.cos(ang), math.sin(ang)
            px = ux * ca + vx * sa
            py = uy * ca + vy * sa
            pz = uz * ca + vz * sa
            tlat = math.degrees(math.asin(max(-1.0, min(1.0, py))))
            tlon = math.degrees(math.atan2(px, pz))
            gx, gy, gz = _project_globe(tlat, tlon, _cur_lat, _cur_lon, radius)
            if gz > 0.02:
                chain.append((gx, gy))
            else:
                _emit_chain(chain, 74)
                chain = []
        _emit_chain(chain, 74)

    # 4. Continents shaded by real-time Sunlit vs Night-side (smooth fast-curve splines!)
    for poly in CONTINENTS:
        chain = []
        chain_inten = 114
        for lat_p, lon_p in poly:
            x, y, z = _project_globe(lat_p, lon_p, _cur_lat, _cur_lon, radius)
            if z > -0.02:
                if do_dn:
                    lr, lo = math.radians(lat_p), math.radians(lon_p)
                    px_u = math.cos(lr) * math.sin(lo)
                    py_u = math.sin(lr)
                    pz_u = math.cos(lr) * math.cos(lo)
                    sun_dot = px_u * sx_u + py_u * sy_u + pz_u * sz_u
                    inten = 114 + int(max(0.0, sun_dot) * 12.0) if sun_dot >= 0.0 else 46
                else:
                    inten = 85 + int(max(0.0, z) * 40.0)
                if chain and abs(inten - chain_inten) > 25:
                    chain.append((x, y))
                    _emit_chain(chain, chain_inten)
                    chain = [(x, y)]
                    chain_inten = inten
                else:
                    if not chain:
                        chain_inten = inten
                    chain.append((x, y))
            else:
                _emit_chain(chain, chain_inten)
                chain = []
        _emit_chain(chain, chain_inten)

    # 5. Live ISS Marker + Orbit Trail
    if earth_state["iss_ok"]:
        ix, iy, iz = _project_globe(earth_state["iss_lat"], earth_state["iss_lon"], _cur_lat, _cur_lon, radius)
        if iz > 0.0 and -102 <= ix <= 102 and -70 <= iy <= 86:
            pins.append((int(ix), int(iy), "ISS"))
        prev = None
        for tlat, tlon in _iss_trail:
            tx, ty, tz = _project_globe(tlat, tlon, _cur_lat, _cur_lon, radius)
            if tz > 0.0:
                if prev is not None:
                    cl = _clip_line(prev[0], prev[1], tx, ty)
                    if cl:
                        segs.append((*cl, 122))
                prev = (tx, ty)
            else:
                prev = None

    # 6. Live Airplanes around current view center on the Globe!
    if earth_state["planes_on"]:
        with _planes_lock:
            plist = list(_planes_list)
        for alat, alon, _alt_ft, trk, flt in plist[:5]:
            ax, ay, az = _project_globe(alat, alon, _cur_lat, _cur_lon, radius)
            if az > 0.15 and -102 <= ax <= 102 and -70 <= ay <= 86:
                _draw_plane_chevron(segs, ax, ay, trk, size=4.5, inten=126)
                if flt and len(pins) < 3:
                    pins.append((int(ax), int(ay), flt))

    # 7. City Pins
    for t in TARGETS:
        if t["id"] in ("ISS", "FREE"):
            continue
        if t["name"] == earth_state["target"] or _zoom >= 1.25:
            cx, cy, cz = _project_globe(t["lat"], t["lon"], _cur_lat, _cur_lon, radius)
            if cz > 0.15 and -100 <= cx <= 100 and -70 <= cy <= 86 and len(pins) < 4:
                pins.append((int(cx), int(cy), t["id"]))

    with _wx_lock:
        wx_hud = _wx_cache["hud"]
    if wx_hud and earth_state["target"] not in ("ISS LIVE", "FREE SPIN"):
        top = f"{earth_state['target'][:8]} {wx_hud}"
    elif earth_state["iss_ok"]:
        lat_s = f"{abs(earth_state['iss_lat']):.0f}{'N' if earth_state['iss_lat'] >= 0 else 'S'}"
        lon_s = f"{abs(earth_state['iss_lon']):.0f}{'E' if earth_state['iss_lon'] >= 0 else 'W'}"
        top = f"PIEARTH ISS {lat_s} {lon_s}"
    else:
        top = "PIEARTH 3D GLOBE"

    now = time.monotonic()
    with _kbd_lock:
        kb = _kbd_buf
    if kb:
        bot = f"GO> {kb[-18:]}_"
    elif now < _kbd_msg_until and _kbd_msg:
        bot = _kbd_msg[:25]
    else:
        bot = f"{earth_state['target'][:10]} B1/2:ZM B4:3D"
    return segs, pins, top, bot, fast_cir_r, mirror_extra, splines


def _render_frame():
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom, _yaw, _pitch

    in_street = _zoom >= STREET_ZOOM_THRESHOLD
    in_3d = in_street and bool(earth_state["view_3d"])

    jx, jy = _vec_in["jx"], _vec_in["jy"]
    ax = (jx - 28) / 96.0 if jx > 28 else ((jx + 28) / 96.0 if jx < -28 else 0.0)
    ay = (jy - 28) / 96.0 if jy > 28 else ((jy + 28) / 96.0 if jy < -28 else 0.0)
    if ax != 0.0 or ay != 0.0:
        earth_state["auto_spin"] = False
        sx = math.copysign(abs(ax) ** 1.25, ax)
        sy = math.copysign(abs(ay) ** 1.25, ay)
        if in_3d:
            _yaw = (_yaw + sx * 0.14) % (2.0 * math.pi)
            _pitch = max(0.22, min(1.30, _pitch + sy * 0.085))
        elif in_street:
            span = _zoom_to_span(_zoom)
            cos_lat = max(0.2, math.cos(math.radians(_cur_lat)))
            _tgt_lon = ((_tgt_lon + (sx * span * 0.16) / cos_lat + 180.0) % 360.0) - 180.0
            _tgt_lat = max(-82.0, min(82.0, _tgt_lat + sy * span * 0.16))
            earth_state["target"] = "MANUAL"
        else:
            step = 1.0 / max(0.8, _zoom)
            _tgt_lon = ((_tgt_lon + sx * 3.8 * step + 180.0) % 360.0) - 180.0
            _tgt_lat = max(-75.0, min(75.0, _tgt_lat + sy * 2.8 * step))
            earth_state["target"] = "MANUAL"
    elif in_street and earth_state["target"] == "MANUAL":
        _tgt_lat = _cur_lat
        _tgt_lon = _cur_lon

    if _vec_in["b1"]:
        _zoom = min(ZOOM_MAX, _zoom + (0.055 if in_street else 0.038))
    if _vec_in["b2"]:
        _zoom = max(ZOOM_MIN, _zoom - (0.055 if in_street else 0.038))

    in_street = _zoom >= STREET_ZOOM_THRESHOLD
    if not in_street:
        earth_state["mode"] = "3D GLOBE"
        earth_state["street"] = ""
    else:
        earth_state["mode"] = "3D SKYLINE" if earth_state["view_3d"] else "2D STREETS"

    if earth_state["target"] == "ISS LIVE" and earth_state["iss_ok"] and not in_street:
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]

    if earth_state["auto_spin"] and not in_street:
        _tgt_lon = ((_tgt_lon + 1.4 + 180.0) % 360.0) - 180.0

    alpha = 0.45 if in_street else 0.22
    dlon = ((_tgt_lon - _cur_lon + 540.0) % 360.0) - 180.0
    _cur_lon = ((_cur_lon + dlon * alpha + 180.0) % 360.0) - 180.0
    _cur_lat += (_tgt_lat - _cur_lat) * alpha

    earth_state["lat"] = round(_cur_lat, 4 if in_street else 1)
    earth_state["lon"] = round(_cur_lon, 4 if in_street else 1)
    earth_state["zoom"] = round(_zoom, 2)

    fast_cir_r = 0
    mirror_extra = []
    splines = []
    if in_street:
        segs, pins, top, bot = _render_street_mode()
    else:
        segs, pins, top, bot, fast_cir_r, mirror_extra, splines = _render_globe_mode()

    segs = segs[:195]
    with _frame_lock:
        _last_frame["segs"] = (mirror_extra + segs) if mirror_extra else segs
        _last_frame["pins"] = pins[:4]
        _last_frame["top"] = top[:25]
        _last_frame["bot"] = bot[:25]
        _last_frame["ts"] = time.monotonic()
    out = ["PE_CLR\n"]
    if fast_cir_r > 0:
        out.append(f"PE_CIR 0 0 {fast_cir_r} 64\n")
    for s_inten, s_pts in splines[:24]:
        hex_pts = "".join(f"{max(-116, min(116, int(px))) & 0xFF:02X}{max(-102, min(102, int(py))) & 0xFF:02X}" for px, py in s_pts[:26])
        out.append(f"PES {int(s_inten) & 0xFF:02X}{hex_pts}\n")
    chunk = []
    for x0, y0, x1, y1, inten in segs:
        x0 = max(-116, min(116, int(x0)))
        y0 = max(-102, min(102, int(y0)))
        x1 = max(-116, min(116, int(x1)))
        y1 = max(-102, min(102, int(y1)))
        chunk.append(f"{x0 & 0xFF:02X}{y0 & 0xFF:02X}{x1 & 0xFF:02X}{y1 & 0xFF:02X}{int(inten) & 0xFF:02X}")
        if len(chunk) == 11:
            out.append("PEB " + "".join(chunk) + "\n")
            chunk.clear()
    if chunk:
        out.append("PEB " + "".join(chunk) + "\n")
    for px, py, lb in pins[:4]:
        out.append(f"PE_PIN {int(px)} {int(py)} {lb}\n")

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
            time.sleep(0.042)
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
            if int(parts[5]):
                select_target(_target_idx + 1)
            if len(parts) >= 7 and int(parts[6]):
                toggle_3d_view()
        return True
    return False


def update_config(data: dict) -> dict:
    global _zoom
    res = {"ok": True}
    if "search" in data and str(data["search"]).strip():
        res = search_place(str(data["search"]))
    if "target" in data:
        select_target(str(data["target"]))
    if "zoom" in data:
        _zoom = max(ZOOM_MIN, min(ZOOM_MAX, float(data["zoom"])))
    if "zoom_delta" in data:
        _zoom = max(ZOOM_MIN, min(ZOOM_MAX, _zoom + float(data["zoom_delta"])))
    if "auto_spin" in data:
        earth_state["auto_spin"] = bool(data["auto_spin"])
    if data.get("toggle_3d"):
        toggle_3d_view()
    elif "view_3d" in data:
        earth_state["view_3d"] = bool(data["view_3d"])
    if data.get("toggle_planes"):
        earth_state["planes_on"] = not earth_state["planes_on"]
    elif "planes_on" in data:
        earth_state["planes_on"] = bool(data["planes_on"])
    if data.get("toggle_day_night"):
        earth_state["day_night"] = not earth_state["day_night"]
    elif "day_night" in data:
        earth_state["day_night"] = bool(data["day_night"])
    return res


def start(serial_write_fn, speak_fn=None):
    global _serial_write, _speak_fn
    _serial_write = serial_write_fn
    _speak_fn = speak_fn
    threading.Thread(target=_iss_poller, daemon=True).start()
    threading.Thread(target=_planes_poller, daemon=True).start()
    threading.Thread(target=_weather_poller, daemon=True).start()
    threading.Thread(target=_render_worker, daemon=True).start()
