#!/usr/bin/env python3
"""
vecpi_earth.py — 3D Wireframe Earth + Live ISS Tracker + 2D Streets & 3D Rotatable Skyline for PiEarth
Runs on Raspberry Pi Zero 2 W and streams compact PEB grayscale vectors to piearth.um2.
  - Globe Mode (zoom < 2.4): 3D wireframe Earth + live ISS + world cities
  - 2D Street Map (zoom >= 2.4, B4 toggles 2D/3D): Pan streets with live street name readout under map!
  - 3D Rotatable Skyline (zoom >= 2.4, B4=3D): Orbit 360 deg (stick L/R) & tilt pitch (stick U/D) around 3D buildings!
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

_osm_lock = threading.Lock()
_osm_cache = {
    "lat": None,
    "lon": None,
    "span": None,
    "ways": [],   # list of (kind, bldg_h, full_name, [(lat, lon), ...])
    "err": "",
}
_osm_fetching = False
_osm_last_req = 0.0


def _zoom_to_span(z: float) -> float:
    sp = 0.011 * (0.50 ** max(0.0, z - STREET_ZOOM_THRESHOLD))
    return max(0.00022, min(0.012, sp))


def _iss_poller():
    while True:
        try:
            req = urllib.request.Request(ISS_API, headers={"User-Agent": "VecPiEarth/2.1"})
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
            req = urllib.request.Request(osm_url, headers={"User-Agent": "VecPiEarth/2.1 (1982 Vectrex)"})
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
                        headers={"User-Agent": "VecPiEarth/2.1 (1982 Vectrex)"},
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
            # Reject non-Latin strings that stripped down to punctuation like "-"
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

        # Keep separate budgets for roads/water and buildings so dense roads NEVER crowd out buildings!
        roads = [w for w in parsed if w[1] != "bldg"]
        bldgs = [w for w in parsed if w[1] == "bldg"]
        roads.sort(key=lambda w: w[0])
        # Sort buildings closest to center first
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
        # Pressing B4 in Globe Mode dives right into 3D Rotatable Skyline!
        _zoom = 4.2
        earth_state["view_3d"] = True
        _maybe_trigger_osm(_cur_lat, _cur_lon, _zoom_to_span(_zoom), force=True)
        if _speak_fn:
            _speak_fn("3D skyline orbit mode.")
    else:
        earth_state["view_3d"] = not earth_state["view_3d"]
        if _speak_fn:
            _speak_fn("3D skyline orbit mode." if earth_state["view_3d"] else "2D street map mode.")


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
        if _speak_fn:
            _speak_fn("Free spin mode.")
    elif t["id"] == "ISS":
        earth_state["auto_spin"] = False
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]
        if _zoom >= STREET_ZOOM_THRESHOLD:
            _zoom = 1.25
        if _speak_fn:
            _speak_fn(f"Tracking International Space Station. Altitude {int(earth_state['iss_alt'])} kilometers.")
    else:
        earth_state["auto_spin"] = False
        _tgt_lat = t["lat"]
        _tgt_lon = t["lon"]
        if _zoom >= STREET_ZOOM_THRESHOLD:
            _cur_lat = _tgt_lat
            _cur_lon = _tgt_lon
            _maybe_trigger_osm(_cur_lat, _cur_lon, _zoom_to_span(_zoom), force=True)
        if _speak_fn:
            _speak_fn(f"Flying to {t['name'].title()}.")


def search_place(query: str) -> dict:
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Empty query"}
    lat = lon = None
    label = q

    try:
        url = f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(q)}&format=json&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/2.1 (1982 Vectrex)"})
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
            req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/2.1"})
            with urllib.request.urlopen(req, timeout=8) as r:
                res = json.loads(r.read().decode("utf-8", errors="ignore")).get("results", [])
            if res:
                lat = float(res[0]["latitude"])
                lon = float(res[0]["longitude"])
                label = res[0].get("name", q)
        except Exception:
            pass

    if lat is None:
        return {"ok": False, "error": f"Location not found: {q}"}

    clean = "".join(c.upper() for c in label if 32 <= ord(c) <= 126)[:14].strip() or "CUSTOM"
    earth_state["auto_spin"] = False
    earth_state["target"] = clean
    _tgt_lat = _cur_lat = lat
    _tgt_lon = _cur_lon = lon
    _zoom = 4.2
    _maybe_trigger_osm(lat, lon, _zoom_to_span(_zoom), force=True)
    if _speak_fn:
        _speak_fn(f"Flying to {label}.")
    return {"ok": True, "name": clean, "lat": round(lat, 5), "lon": round(lon, 5)}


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
    """True right-side-up 3D perspective skyline projection (yaw orbit + pitch tilt)."""
    rx = wx * cy - wy * sy_a
    ry = wx * sy_a + wy * cy
    # ry > 0 is farther away (toward top horizon), ry < 0 is closer (bottom foreground)
    # wz > 0 is building height sticking straight UP toward the sky!
    dy = ry * sp + wz * cp
    dz = ry * cp - wz * sp + 195.0
    if dz < 45.0:
        return None
    inv = 175.0 / dz
    return (rx * inv, dy * inv + 4.0)


def _pt_seg_dist2(x0, y0, x1, y1) -> float:
    """Squared distance from origin (0, 0) to line segment (x0,y0)-(x1,y1)."""
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    if l2 <= 1e-6:
        return x0 * x0 + y0 * y0
    t = max(0.0, min(1.0, -(x0 * dx + y0 * dy) / l2))
    px, py = x0 + t * dx, y0 + t * dy
    return px * px + py * py


def _find_nearest_street(ways, d_lon, span) -> str:
    """Find the named street or landmark closest to the center crosshair (0, 0)."""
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
    """Render 2D Top-Down Street Map OR 3D Rotatable Skyline Orbit + live street readout under map!"""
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
        # --- 3D ROTATABLE SKYLINE ORBIT VIEW ---
        cy, sy_a = math.cos(_yaw), math.sin(_yaw)
        cp, sp = math.cos(_pitch), math.sin(_pitch)

        # Subtle ground horizon box so orientation is crystal clear while spinning!
        corners = [(-95.0, -85.0), (95.0, -85.0), (95.0, 85.0), (-95.0, 85.0)]
        for i in range(4):
            p0 = _proj3d(corners[i][0], corners[i][1], 0.0, cy, sy_a, cp, sp)
            p1 = _proj3d(corners[(i + 1) % 4][0], corners[(i + 1) % 4][1], 0.0, cy, sy_a, cp, sp)
            if p0 and p1:
                cl = _clip_line(p0[0], p0[1], p1[0], p1[1])
                if cl:
                    segs.append((*cl, 36))

        if ways:
            # Separate roads (budget 60) & buildings (budget up to 148) sorted closest to center!
            road_ways = [w for w in ways if w[0] != "bldg"]
            bldg_ways = [w for w in ways if w[0] == "bldg"]
            bldg_ways.sort(key=lambda w: (w[3][0][0] - _cur_lat) ** 2 + (w[3][0][1] - _cur_lon) ** 2)

            # 1. Ground roads & rivers (up to 60 segs)
            for kind, _bh, _name, pts in road_ways:
                if len(segs) >= 64:
                    break
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 64:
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
                                    segs.append((*cl, 118 if kind == "road" else 84))
                            px, py = wx, wy
                    else:
                        px, py = wx, wy

            # 2. Extruded 3D buildings closest to crosshair (ALL vertical corners + mid-story band on tall towers!)
            h_boost = min(2.4, max(1.1, 0.0018 / max(0.00022, span)))
            for kind, bldg_h, _name, pts in bldg_ways:
                if len(segs) >= 165:
                    break
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 165:
                        break
                    wx = ((plon - _cur_lon) / d_lon) * 96.0
                    wy = ((plat - _cur_lat) / span) * 86.0
                    if abs(wx) > 135.0 or abs(wy) > 125.0:
                        px = py = None
                        continue
                    if px is not None:
                        dx, dy = wx - px, wy - py
                        if dx * dx + dy * dy >= 16.0:
                            a = _proj3d(px, py, 0.0, cy, sy_a, cp, sp)
                            b = _proj3d(wx, wy, 0.0, cy, sy_a, cp, sp)
                            if a and b:
                                h = float(bldg_h) * h_boost
                                ta = _proj3d(px, py, h, cy, sy_a, cp, sp)
                                tb = _proj3d(wx, wy, h, cy, sy_a, cp, sp)
                                if ta and tb:
                                    cl0 = _clip_line(a[0], a[1], b[0], b[1])
                                    if cl0:
                                        segs.append((*cl0, 62))   # building base
                                    cl1 = _clip_line(ta[0], ta[1], tb[0], tb[1])
                                    if cl1 and len(segs) < 165:
                                        segs.append((*cl1, 122))  # bright 3D roof
                                    # Draw EVERY vertical corner wall edge so full 3D structure is unmistakable!
                                    if len(segs) < 165:
                                        cl2 = _clip_line(a[0], a[1], ta[0], ta[1])
                                        if cl2:
                                            segs.append((*cl2, 92))
                                    # Mid-story floor band on tall towers when zoomed in close!
                                    if h >= 34.0 and _zoom >= 5.2 and len(segs) < 165:
                                        ma = _proj3d(px, py, h * 0.5, cy, sy_a, cp, sp)
                                        mb = _proj3d(wx, wy, h * 0.5, cy, sy_a, cp, sp)
                                        if ma and mb:
                                            clm = _clip_line(ma[0], ma[1], mb[0], mb[1])
                                            if clm:
                                                segs.append((*clm, 54))
                            px, py = wx, wy
                    else:
                        px, py = wx, wy
        else:
            # 3D ground grid if over ocean / loading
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
    else:
        # --- 2D TOP-DOWN STREET MAP VIEW ---
        segs.append((-112, -76, 112, -76, 34))
        segs.append((112, -76, 112, 92, 34))
        segs.append((112, 92, -112, 92, 34))
        segs.append((-112, 92, -112, -76, 34))

        # Center crosshair reticle (shows exact spot whose street name appears under the map!)
        segs.append((-5, 8, 5, 8, 96))
        segs.append((0, 3, 0, 13, 96))

        if ways:
            # Separate budgets: up to 75 road segs + up to 115 closest building segs!
            road_ways = [w for w in ways if w[0] != "bldg"]
            bldg_ways = [w for w in ways if w[0] == "bldg"]
            bldg_ways.sort(key=lambda w: (w[3][0][0] - _cur_lat) ** 2 + (w[3][0][1] - _cur_lon) ** 2)

            for kind, _bldg_h, _name, pts in road_ways:
                if len(segs) >= 78:
                    break
                inten = 120 if kind == "road" else 84
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 78:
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

            # 2.5D Extruded Buildings in 2D Street View when zoomed in (base + vertical sides + raised roof!)
            do_25d = (_zoom >= 4.4)
            ext_scale = min(1.35, max(0.45, (_zoom - 4.0) * 0.32)) if do_25d else 0.0
            for _kind, bldg_h, _name, pts in bldg_ways:
                if len(segs) >= 188:
                    break
                ox = bldg_h * 0.22 * ext_scale
                oy = bldg_h * 0.42 * ext_scale
                px = py = None
                for plat, plon in pts:
                    if len(segs) >= 188:
                        break
                    sx = ((plon - _cur_lon) / d_lon) * 106.0
                    sy = ((plat - _cur_lat) / span) * 82.0 + 8.0
                    if px is not None:
                        dx, dy = sx - px, sy - py
                        if dx * dx + dy * dy >= (14.0 if do_25d else 9.0):
                            cl = _clip_line(px, py, sx, sy)
                            if cl:
                                segs.append((*cl, 58 if do_25d else 76))
                            if do_25d and oy >= 3.0 and len(segs) < 188:
                                cl_top = _clip_line(px + ox, py + oy, sx + ox, sy + oy)
                                if cl_top:
                                    segs.append((*cl_top, 114))
                                if len(segs) < 188:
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

    # Top HUD: mode + coordinates (or loading status)
    lat_s = f"{abs(_cur_lat):.3f}{'N' if _cur_lat >= 0 else 'S'}"
    lon_s = f"{abs(_cur_lon):.3f}{'E' if _cur_lon >= 0 else 'W'}"
    if _osm_fetching:
        top = f"LOADING {lat_s} {lon_s}"
    elif not ways and err:
        top = f"{err} {lat_s} {lon_s}"
    else:
        tag = "3D ORBIT" if in_3d else "2D MAP"
        top = f"{tag} {lat_s} {lon_s}"

    # Bottom HUD right under the map: LIVE STREET NAME as you pass by it + B4 toggle hint!
    b4_hint = "B4:2D" if in_3d else "B4:3D"
    if near_street:
        bot = f"{near_street[:18]} {b4_hint}"
    else:
        bot = f"{earth_state['target'][:14]} {b4_hint}"
    return segs, pins, top, bot


def _render_globe_mode():
    radius = 70.0 * _zoom
    segs = []

    for i in range(32):
        a0 = (i / 32.0) * 2.0 * math.pi
        a1 = ((i + 1) / 32.0) * 2.0 * math.pi
        cl = _clip_line(math.cos(a0) * radius, math.sin(a0) * radius,
                        math.cos(a1) * radius, math.sin(a1) * radius)
        if cl:
            segs.append((*cl, 58))

    for lat_g in (-40, 0, 40):
        prev = None
        for lon_g in range(-180, 181, 20):
            x, y, z = _project_globe(lat_g, lon_g, _cur_lat, _cur_lon, radius)
            if z > 0.02:
                if prev is not None:
                    cl = _clip_line(prev[0], prev[1], x, y)
                    if cl:
                        segs.append((*cl, 38 if lat_g else 48))
                prev = (x, y)
            else:
                prev = None

    for poly in CONTINENTS:
        prev = None
        for lat_p, lon_p in poly:
            x, y, z = _project_globe(lat_p, lon_p, _cur_lat, _cur_lon, radius)
            if z > -0.02:
                if prev is not None:
                    cl = _clip_line(prev[0], prev[1], x, y)
                    if cl:
                        inten = 85 + int(max(0.0, z) * 40.0)
                        segs.append((*cl, inten))
                prev = (x, y)
            else:
                prev = None

    pins = []
    if earth_state["iss_ok"]:
        ix, iy, iz = _project_globe(earth_state["iss_lat"], earth_state["iss_lon"], _cur_lat, _cur_lon, radius)
        if iz > 0.0 and abs(ix) <= 102 and abs(iy) <= 92:
            pins.append((int(ix), int(iy), "ISS"))
        prev = None
        for tlat, tlon in _iss_trail:
            tx, ty, tz = _project_globe(tlat, tlon, _cur_lat, _cur_lon, radius)
            if tz > 0.0 and abs(tx) <= 112 and abs(ty) <= 98:
                if prev is not None:
                    segs.append((int(prev[0]), int(prev[1]), int(tx), int(ty), 122))
                prev = (tx, ty)
            else:
                prev = None

    for t in TARGETS:
        if t["id"] in ("ISS", "FREE"):
            continue
        if t["name"] == earth_state["target"] or _zoom >= 1.25:
            cx, cy, cz = _project_globe(t["lat"], t["lon"], _cur_lat, _cur_lon, radius)
            if cz > 0.15 and abs(cx) <= 100 and abs(cy) <= 90 and len(pins) < 4:
                pins.append((int(cx), int(cy), t["id"]))

    lat_s = f"{abs(earth_state['iss_lat']):.0f}{'N' if earth_state['iss_lat'] >= 0 else 'S'}"
    lon_s = f"{abs(earth_state['iss_lon']):.0f}{'E' if earth_state['iss_lon'] >= 0 else 'W'}"
    top = f"PIEARTH ISS {lat_s} {lon_s}" if earth_state["iss_ok"] else "PIEARTH 3D GLOBE"
    bot = f"{earth_state['target'][:10]} B1/2:ZM B4:3D"
    return segs, pins, top, bot


def _render_frame():
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom, _yaw, _pitch

    in_street = _zoom >= STREET_ZOOM_THRESHOLD
    in_3d = in_street and bool(earth_state["view_3d"])

    jx, jy = _vec_in["jx"], _vec_in["jy"]
    # Wide deadzone (+/-28) eliminates analog stick drift on 1982 Vectrex controllers!
    ax = (jx - 28) / 96.0 if jx > 28 else ((jx + 28) / 96.0 if jx < -28 else 0.0)
    ay = (jy - 28) / 96.0 if jy > 28 else ((jy + 28) / 96.0 if jy < -28 else 0.0)
    if ax != 0.0 or ay != 0.0:
        earth_state["auto_spin"] = False
        sx = math.copysign(abs(ax) ** 1.25, ax)
        sy = math.copysign(abs(ay) ** 1.25, ay)
        if in_3d:
            # 3D SKYLINE ORBIT: snappy 360-deg spin (L/R) + smooth pitch tilt (U/D)
            _yaw = (_yaw + sx * 0.14) % (2.0 * math.pi)
            _pitch = max(0.22, min(1.30, _pitch + sy * 0.085))
        elif in_street:
            # 2D MAP ROAMING: crisp, responsive panning across streets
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
        # Stop dead with zero coasting/drift when stick is released!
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

    if in_street:
        segs, pins, top, bot = _render_street_mode()
    else:
        segs, pins, top, bot = _render_globe_mode()

    segs = segs[:195]
    out = ["PE_CLR\n"]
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
            time.sleep(0.042)  # ~22-24 fps for super snappy 3D orbit & street panning!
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
            if int(parts[5]):  # B3 edge -> cycle target
                select_target(_target_idx + 1)
            if len(parts) >= 7 and int(parts[6]):  # B4 edge -> toggle 2D Map <-> 3D Skyline Orbit!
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
    return res


def start(serial_write_fn, speak_fn=None):
    global _serial_write, _speak_fn
    _serial_write = serial_write_fn
    _speak_fn = speak_fn
    threading.Thread(target=_iss_poller, daemon=True).start()
    threading.Thread(target=_render_worker, daemon=True).start()
