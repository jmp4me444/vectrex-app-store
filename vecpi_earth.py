#!/usr/bin/env python3
"""
vecpi_earth.py — 3D Wireframe Earth + Live ISS Tracker + Street & 3D Building Zoom for PiEarth
Runs on Raspberry Pi Zero 2 W and streams compact PEB grayscale vectors to piearth.um2.
Zoom continuously from Space (3D Globe) all the way down to live OpenStreetMap Streets & 3D Buildings!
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

# Iconic downtown coordinates so zooming straight in lands on famous streets & 3D buildings!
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
ZOOM_MAX = 6.00

earth_state = {
    "active": False,
    "mode": "GLOBE",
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
    "osm_status": "idle",
    "osm_ways": 0,
    "tilt_3d": True,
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

# Cached OpenStreetMap tile for smooth 12fps street & 3D building panning/zooming
_osm_lock = threading.Lock()
_osm_cache = {
    "lat": None,
    "lon": None,
    "span": None,
    "ways": [],   # list of (kind, bldg_h, name, [(lat, lon), ...])
    "err": "",
}
_osm_fetching = False
_osm_last_req = 0.0


def _zoom_to_span(z: float) -> float:
    """Map street-mode zoom [2.4 .. 6.0] -> geographic half-span in degrees [0.011 .. 0.0008]."""
    sp = 0.011 * (0.48 ** max(0.0, z - STREET_ZOOM_THRESHOLD))
    return max(0.0008, min(0.012, sp))


def _iss_poller():
    while True:
        try:
            req = urllib.request.Request(ISS_API, headers={"User-Agent": "VecPiEarth/2.0"})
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

        # 1. Primary: Official OpenStreetMap 0.6 map.json API (<1s, reliable)
        try:
            sp0 = min(span, 0.0032)
            dl0 = sp0 / cos_lat
            osm_url = (
                f"https://api.openstreetmap.org/api/0.6/map.json?"
                f"bbox={lon - dl0:.5f},{lat - sp0:.5f},{lon + dl0:.5f},{lat + sp0:.5f}"
            )
            req = urllib.request.Request(osm_url, headers={"User-Agent": "VecPiEarth/2.0 (1982 Vectrex)"})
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

        # 2. Fallback: Overpass API mirrors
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
                        headers={"User-Agent": "VecPiEarth/2.0 (1982 Vectrex)"},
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

        # Parse into compact tuples sorted roads -> waterways -> buildings
        parsed = []
        for tags, pts in ways_raw:
            name = tags.get("name", "").strip()
            clean_name = "".join(c.upper() for c in name if 32 <= ord(c) <= 126)[:9].strip() if name else ""
            if "highway" in tags:
                hw = tags.get("highway", "")
                prio = 0 if hw in ("motorway", "trunk", "primary", "secondary", "tertiary", "residential") else 1
                parsed.append((prio, "road", 0, clean_name, pts))
            elif "waterway" in tags:
                parsed.append((1, "water", 0, clean_name, pts))
            elif "building" in tags:
                bldg_h = 14
                if "building:levels" in tags:
                    try:
                        lv = int(float(str(tags["building:levels"]).split(";")[0]))
                        if lv > 0:
                            bldg_h = min(46, 7 + lv * 3)
                    except Exception:
                        pass
                elif "height" in tags:
                    try:
                        hm = int(float(str(tags["height"]).split()[0]))
                        if hm > 0:
                            bldg_h = min(46, 7 + hm // 2)
                    except Exception:
                        pass
                parsed.append((2, "bldg", bldg_h, clean_name, pts))

        parsed.sort(key=lambda w: w[0])
        ways_clean = [(kind, bh, nm, pts) for (_, kind, bh, nm, pts) in parsed[:160]]

        with _osm_lock:
            _osm_cache["lat"] = lat
            _osm_cache["lon"] = lon
            _osm_cache["span"] = span
            _osm_cache["ways"] = ways_clean
            _osm_cache["err"] = "" if ways_clean else (f"NO ROADS" if last_err == "ERR" else f"OSM {last_err}")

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
            # Snap immediately in street mode and load new city streets!
            _cur_lat = _tgt_lat
            _cur_lon = _tgt_lon
            _maybe_trigger_osm(_cur_lat, _cur_lon, _zoom_to_span(_zoom), force=True)
        if _speak_fn:
            _speak_fn(f"Flying to {t['name'].title()}.")


def search_place(query: str) -> dict:
    """Geocode any city, landmark, or street address and fly straight into Street & 3D Building view."""
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "Empty query"}
    lat = lon = None
    label = q

    # 1. Try OpenStreetMap Nominatim (handles full street addresses, landmarks, & cities)
    try:
        url = f"https://nominatim.openstreetmap.org/search?q={urllib.parse.quote(q)}&format=json&limit=1"
        req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/2.0 (1982 Vectrex)"})
        with urllib.request.urlopen(req, timeout=8) as r:
            res = json.loads(r.read().decode("utf-8", errors="ignore"))
        if res:
            lat = float(res[0]["lat"])
            lon = float(res[0]["lon"])
            disp = res[0].get("display_name", q).split(",")[0]
            label = disp or q
    except Exception:
        pass

    # 2. Fallback: Open-Meteo Geocoding
    if lat is None:
        try:
            url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(q)}&count=1&format=json"
            req = urllib.request.Request(url, headers={"User-Agent": "VecPiEarth/2.0"})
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

    clean = "".join(c.upper() for c in label if 32 <= ord(c) <= 126)[:12].strip() or "CUSTOM"
    earth_state["auto_spin"] = False
    earth_state["target"] = clean
    _tgt_lat = _cur_lat = lat
    _tgt_lon = _cur_lon = lon
    _zoom = 4.2  # Dive straight into street & 3D building view!
    _maybe_trigger_osm(lat, lon, _zoom_to_span(_zoom), force=True)
    if _speak_fn:
        _speak_fn(f"Flying to {label}.")
    return {"ok": True, "name": clean, "lat": round(lat, 5), "lon": round(lon, 5)}


def _clip_line(x0, y0, x1, y1, xmin=-112.0, xmax=112.0, ymin=-94.0, ymax=100.0):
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


def _project(lat_deg, lon_deg, cam_lat, cam_lon, radius):
    """Orthographic 3D sphere projection -> (x, y, z_front). z > 0 means front hemisphere."""
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg - cam_lon)
    clat = math.radians(cam_lat)
    x0 = math.cos(lat) * math.sin(lon)
    y0 = math.sin(lat)
    z0 = math.cos(lat) * math.cos(lon)
    y1 = y0 * math.cos(clat) - z0 * math.sin(clat)
    z1 = y0 * math.sin(clat) + z0 * math.cos(clat)
    return x0 * radius, y1 * radius, z1


def _render_street_mode():
    """Render live OpenStreetMap streets, waterways, and 3D extruded buildings!"""
    span = _zoom_to_span(_zoom)
    cos_lat = max(0.2, math.cos(math.radians(_cur_lat)))
    d_lon = span / cos_lat

    _maybe_trigger_osm(_cur_lat, _cur_lon, span)

    with _osm_lock:
        ways = list(_osm_cache["ways"])
        err = _osm_cache["err"]

    segs = []
    pins = []
    seen_lbls = set()

    # Oblique 3D building extrusion vector (stronger as you zoom closer!)
    do_3d = earth_state["tilt_3d"] and (span <= 0.0044)
    extrude_scale = min(1.0, 0.0022 / max(0.0008, span)) if do_3d else 0.0

    # Subtle viewport border frame
    segs.append((-112, -94, 112, -94, 34))
    segs.append((112, -94, 112, 100, 34))
    segs.append((112, 100, -112, 100, 34))
    segs.append((-112, 100, -112, -94, 34))

    # Small center reticle
    segs.append((-4, 0, 4, 0, 62))
    segs.append((0, -4, 0, 4, 62))

    if ways:
        for kind, bldg_h, name, pts in ways:
            if len(segs) >= 192:
                break
            if kind == "road":
                inten = 118
            elif kind == "water":
                inten = 84
            else:
                inten = 54 if do_3d else 72

            # Project points to screen coordinates
            spts = []
            for plat, plon in pts:
                sx = ((plon - _cur_lon) / d_lon) * 106.0
                sy = ((plat - _cur_lat) / span) * 92.0
                spts.append((sx, sy))

            # Draw 2D base polyline (streets, rivers, or building footprint)
            px = py = None
            vis_x = vis_y = vis_n = 0.0
            base_corners = []
            for sx, sy in spts:
                if len(segs) >= 192:
                    break
                if px is not None:
                    dx, dy = sx - px, sy - py
                    if dx * dx + dy * dy >= 14.0:
                        cl = _clip_line(px, py, sx, sy)
                        if cl:
                            segs.append((*cl, inten))
                            vis_x += (cl[0] + cl[2]) * 0.5
                            vis_y += (cl[1] + cl[3]) * 0.5
                            vis_n += 1.0
                            if kind == "bldg" and do_3d:
                                base_corners.append((px, py, sx, sy))
                        px, py = sx, sy
                else:
                    px, py = sx, sy

            # 3D Building Extrusion: raised roof + vertical corner pillars!
            if kind == "bldg" and do_3d and base_corners and len(segs) < 180:
                ox = bldg_h * 0.24 * extrude_scale
                oy = bldg_h * 0.44 * extrude_scale
                if oy >= 3.0:
                    # Raised roof outline (brighter than base!)
                    for bx0, by0, bx1, by1 in base_corners:
                        if len(segs) >= 192:
                            break
                        cl = _clip_line(bx0 + ox, by0 + oy, bx1 + ox, by1 + oy)
                        if cl:
                            segs.append((*cl, 96))
                    # Vertical corner pillars (up to 3 per building to stay flicker-free)
                    step = max(1, len(base_corners) // 3)
                    for idx in range(0, len(base_corners), step):
                        if len(segs) >= 192:
                            break
                        bx0, by0, _, _ = base_corners[idx]
                        cl = _clip_line(bx0, by0, bx0 + ox, by0 + oy)
                        if cl:
                            segs.append((*cl, 70))

            # Street / landmark label pin (up to 4 visible pins)
            if name and vis_n > 0 and len(pins) < 4 and name not in seen_lbls:
                lx = int(vis_x / vis_n)
                ly = int(vis_y / vis_n)
                if -95 <= lx <= 70 and -84 <= ly <= 88:
                    seen_lbls.add(name)
                    pins.append((lx, ly, name))
    else:
        # Ocean / Loading grid so screen is never empty
        for gx in (-70, -35, 0, 35, 70):
            segs.append((gx, -90, gx, 96, 32))
        for gy in (-60, -30, 0, 30, 60):
            segs.append((-108, gy, 108, gy, 32))

    # HUD lines
    lat_s = f"{abs(_cur_lat):.3f}{'N' if _cur_lat >= 0 else 'S'}"
    lon_s = f"{abs(_cur_lon):.3f}{'E' if _cur_lon >= 0 else 'W'}"
    if _osm_fetching:
        top = f"LOADING MAP {lat_s} {lon_s}"
    elif not ways and err:
        top = f"{err} {lat_s} {lon_s}"
    else:
        mode_tag = "3D" if do_3d else "MAP"
        top = f"{mode_tag} {lat_s} {lon_s}"
    bot = f"{earth_state['target'][:10]} B1/2:ZM B3:GO"
    return segs, pins, top, bot


def _render_globe_mode():
    """Render proportional 3D wireframe Earth + live ISS tracker."""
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

    # 2. Latitude graticule (Equator + +/-40 deg, clipped cleanly)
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
        if iz > 0.0 and abs(ix) <= 102 and abs(iy) <= 94:
            pins.append((int(ix), int(iy), "ISS"))
        prev = None
        for tlat, tlon in _iss_trail:
            tx, ty, tz = _project(tlat, tlon, _cur_lat, _cur_lon, radius)
            if tz > 0.0 and abs(tx) <= 112 and abs(ty) <= 100:
                if prev is not None:
                    segs.append((int(prev[0]), int(prev[1]), int(tx), int(ty), 122))
                prev = (tx, ty)
            else:
                prev = None

    # 5. City Pins
    for t in TARGETS:
        if t["id"] in ("ISS", "FREE"):
            continue
        if t["name"] == earth_state["target"] or _zoom >= 1.25:
            cx, cy, cz = _project(t["lat"], t["lon"], _cur_lat, _cur_lon, radius)
            if cz > 0.15 and abs(cx) <= 100 and abs(cy) <= 92 and len(pins) < 4:
                pins.append((int(cx), int(cy), t["id"]))

    lat_s = f"{abs(earth_state['iss_lat']):.0f}{'N' if earth_state['iss_lat'] >= 0 else 'S'}"
    lon_s = f"{abs(earth_state['iss_lon']):.0f}{'E' if earth_state['iss_lon'] >= 0 else 'W'}"
    top = f"PIEARTH ISS {lat_s} {lon_s}" if earth_state["iss_ok"] else "PIEARTH 3D GLOBE"
    bot = f"{earth_state['target'][:10]} B1/2:ZM B3:GO"
    return segs, pins, top, bot


def _render_frame():
    global _cur_lat, _cur_lon, _tgt_lat, _tgt_lon, _zoom

    in_street = _zoom >= STREET_ZOOM_THRESHOLD

    # Apply Vectrex stick & buttons
    jx, jy = _vec_in["jx"], _vec_in["jy"]
    if abs(jx) > 22 or abs(jy) > 22:
        earth_state["auto_spin"] = False
        if in_street:
            span = _zoom_to_span(_zoom)
            cos_lat = max(0.2, math.cos(math.radians(_cur_lat)))
            _tgt_lon = ((_tgt_lon + (jx * span * 0.0014) / cos_lat + 180.0) % 360.0) - 180.0
            _tgt_lat = max(-82.0, min(82.0, _tgt_lat + jy * span * 0.0014))
        else:
            step = 1.0 / max(0.8, _zoom)
            _tgt_lon = ((_tgt_lon + jx * 0.045 * step + 180.0) % 360.0) - 180.0
            _tgt_lat = max(-75.0, min(75.0, _tgt_lat + jy * 0.035 * step))
        earth_state["target"] = "MANUAL"

    if _vec_in["b1"]:
        _zoom = min(ZOOM_MAX, _zoom + (0.065 if in_street else 0.045))
    if _vec_in["b2"]:
        _zoom = max(ZOOM_MIN, _zoom - (0.065 if in_street else 0.045))

    in_street = _zoom >= STREET_ZOOM_THRESHOLD
    earth_state["mode"] = "STREETS & 3D" if in_street else "3D GLOBE"

    # Keep ISS target live if locked on ISS in globe mode
    if earth_state["target"] == "ISS LIVE" and earth_state["iss_ok"] and not in_street:
        _tgt_lat = earth_state["iss_lat"]
        _tgt_lon = earth_state["iss_lon"]

    if earth_state["auto_spin"] and not in_street:
        _tgt_lon = ((_tgt_lon + 1.4 + 180.0) % 360.0) - 180.0

    # Smooth fly-to interpolation (snappier in street mode so panning feels crisp)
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

    # Pack into compact PEB hex lines (11 segs/line, max 195 segs)
    segs = segs[:195]
    out = ["PE_CLR\n"]
    chunk = []
    for x0, y0, x1, y1, inten in segs:
        x0 = max(-116, min(116, int(x0)))
        y0 = max(-104, min(104, int(y0)))
        x1 = max(-116, min(116, int(x1)))
        y1 = max(-104, min(104, int(y1)))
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
            time.sleep(0.085)  # ~12 fps smooth rotation & street panning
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
    if "tilt_3d" in data:
        earth_state["tilt_3d"] = bool(data["tilt_3d"])
    return res


def start(serial_write_fn, speak_fn=None):
    global _serial_write, _speak_fn
    _serial_write = serial_write_fn
    _speak_fn = speak_fn
    threading.Thread(target=_iss_poller, daemon=True).start()
    threading.Thread(target=_render_worker, daemon=True).start()
