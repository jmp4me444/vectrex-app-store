#!/usr/bin/env python3
"""
vecpi_space.py — PiSpace Live 3D Orbital Command, Starlink Trains, 3D Spacecraft & Launchpad!
Streams live vector frames + SDK v1.6.0 curves to pispace.um2 + 1080p HDMI TV & /mirror + BT NASA Audio!
"""
import json
import math
import os
import shutil
import signal
import subprocess
import threading
import time
import urllib.request

VIEWS = ["ORBIT GLOBE", "3D CRAFT", "LAUNCHPAD", "SOLAR ORRERY"]
CRAFTS = ["ISS", "JWST", "SATURN V"]
SATS = ["ISS", "HUBBLE", "TIANGONG", "STARLINK"]
NASA_AUDIO_URL = "https://ice2.somafm.com/missioncontrol-128-mp3"

space_state = {
    "active": False,
    "view": VIEWS[0],
    "view_idx": 0,
    "craft": CRAFTS[0],
    "craft_idx": 0,
    "sat": SATS[0],
    "sat_idx": 0,
    "auto_lock": False,
    "bt_audio": True,
    "iss_lat": 28.5,
    "iss_lon": -80.6,
    "iss_alt": 420,
    "kp": 2.3,
    "launch_name": "FALCON 9 / STARLINK",
    "launch_net": "LIVE LAUNCH DATA",
    "launch_pad": "CAPE CANAVERAL, FL",
    "launch_sim": False,
}

# High-detail 12-landmass world coastlines (lat, lon)
CONTINENTS = [
    # North America (Alaska -> Hudson Bay -> East Coast -> Florida -> Mexico -> Baja -> West Coast)
    [(66,-168),(71,-156),(70,-140),(69,-126),(66,-110),(60,-94),(51,-80),(62,-78),(60,-65),(52,-56),(45,-64),(41,-70),(35,-75),(25,-80),(29,-84),(29,-90),(26,-97),(21,-97),(21,-87),(15,-83),(9,-79),(14,-92),(19,-104),(24,-107),(31,-114),(23,-110),(32,-117),(38,-123),(48,-125),(56,-135),(60,-150),(66,-168)],
    # South America
    [(11,-74),(10,-62),(5,-52),(0,-50),(-6,-35),(-15,-39),(-23,-43),(-35,-58),(-42,-65),(-54,-68),(-52,-75),(-40,-73),(-24,-70),(-18,-70),(-5,-81),(5,-77),(9,-79),(11,-74)],
    # Greenland
    [(60,-44),(66,-36),(74,-20),(82,-30),(81,-56),(72,-55),(64,-52),(60,-44)],
    # Europe + Scandinavia
    [(36,-9),(43,-9),(48,-4),(51,2),(54,8),(57,10),(60,5),(68,14),(71,26),(66,40),(60,30),(55,21),(54,14),(48,13),(45,13),(40,18),(38,15),(44,9),(43,3),(36,-5),(36,-9)],
    # UK & Ireland
    [(50,-5),(54,-3),(58,-5),(57,-2),(52,2),(50,-1),(50,-5)],
    # Africa
    [(35,-6),(37,10),(32,15),(31,32),(22,37),(12,44),(11,51),(2,45),(-10,40),(-26,33),(-34,26),(-34,18),(-22,14),(-6,12),(4,9),(5,-4),(10,-15),(15,-17),(28,-13),(35,-6)],
    # Madagascar
    [(-12,49),(-18,50),(-25,47),(-24,44),(-16,44),(-12,49)],
    # Asia (Middle East -> Siberia -> Kamchatka -> China -> SE Asia -> India)
    [(42,40),(52,50),(62,62),(72,85),(74,115),(70,145),(66,170),(56,162),(52,140),(42,131),(35,129),(39,121),(31,122),(22,114),(16,108),(9,105),(14,100),(2,103),(16,97),(22,90),(16,81),(8,77),(22,69),(25,62),(26,56),(30,48),(36,36),(42,40)],
    # Japan
    [(31,130),(35,139),(41,141),(44,145),(42,140),(36,136),(33,130),(31,130)],
    # Indonesia / Borneo
    [(-6,106),(-8,116),(-8,125),(-5,120),(-6,106)],
    # Australia
    [(-12,130),(-14,136),(-11,142),(-20,149),(-28,153),(-38,149),(-38,141),(-32,132),(-35,117),(-22,114),(-16,123),(-12,130)],
    # New Zealand
    [(-35,173),(-41,175),(-46,167),(-42,171),(-35,173)],
]

# Subtle deep-space background stars outside the globe limb (x, y)
BG_STARS = [
    (-98, 78), (-88, 52), (-96, -34), (-84, -68), (-66, 82), (-58, -72),
    (74, 80), (92, 62), (98, 18), (94, -26), (82, -62), (62, -74), (-22, 86), (26, 88),
]

_serial_write = None
_last_hb = 0.0
_t0 = time.monotonic()
_cam_lon = -74.0
_cam_lat = 22.0
_craft_yaw = 0.45
_craft_pitch = 0.35
_launch_sim_t = 0.0
_vec_in = {"jx": 0, "jy": 0}

_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PISPACE", "bot": "", "ts": 0.0}
_radio_lock = threading.Lock()
_radio_proc = None
_radio_on = False


def _sync_bt_audio(want_on: bool):
    global _radio_proc, _radio_on
    if not space_state.get("bt_audio", True) or not shutil.which("mpg123"):
        want_on = False
    with _radio_lock:
        if want_on == _radio_on and (_radio_proc is None or _radio_proc.poll() is None):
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
                _radio_proc.wait(timeout=0.4)
            except Exception:
                pass
            _radio_proc = None
        if not want_on:
            try:
                subprocess.run(["pkill", "-9", "mpg123"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
        _radio_on = want_on
        if want_on:
            try:
                _radio_proc = subprocess.Popen(
                    ["mpg123", "-q", "-b", "1024", "--preload", "0.25", NASA_AUDIO_URL],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except Exception:
                _radio_proc = None
                _radio_on = False


def _fetch_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers={"User-Agent": "VecPiSpace/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(256 * 1024).decode("utf-8", errors="ignore"))


def _telemetry_worker():
    last_iss = 0.0
    last_kp = 0.0
    last_launch = 0.0
    while True:
        now = time.monotonic()
        if now - _last_hb < 60.0 or last_iss == 0.0:
            if now - last_iss > 8.0:
                last_iss = now
                try:
                    d = _fetch_json("https://api.wheretheiss.at/v1/satellites/25544")
                    space_state["iss_lat"] = round(float(d.get("latitude", space_state["iss_lat"])), 2)
                    space_state["iss_lon"] = round(float(d.get("longitude", space_state["iss_lon"])), 2)
                    space_state["iss_alt"] = int(round(float(d.get("altitude", 420))))
                except Exception:
                    pass
            if now - last_kp > 600.0:
                last_kp = now
                try:
                    arr = _fetch_json("https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json")
                    if isinstance(arr, list) and len(arr) > 1:
                        last = arr[-1]
                        if isinstance(last, dict) and "Kp" in last:
                            space_state["kp"] = round(float(last["Kp"]), 1)
                        elif isinstance(last, list) and len(last) >= 2:
                            space_state["kp"] = round(float(last[1]), 1)
                except Exception:
                    pass
            if now - last_launch > 900.0:
                last_launch = now
                try:
                    d = _fetch_json("https://ll.thespacedevs.com/2.2.0/launch/upcoming/?limit=1")
                    res = (d.get("results") or [None])[0]
                    if res:
                        space_state["launch_name"] = str(res.get("name", "ORBITAL LAUNCH")).upper()[:24]
                        space_state["launch_net"] = str(res.get("net", "")).replace("T", " ").replace("Z", " UTC").upper()[:22]
                        pad = (res.get("pad") or {}).get("name", "")
                        if pad:
                            space_state["launch_pad"] = str(pad).upper()[:24]
                except Exception:
                    pass
        time.sleep(2.0)


def _proj_unit(lat_d: float, lon_d: float, ccl: float, scl: float, cam_lo: float):
    la = math.radians(lat_d)
    dl = math.radians(lon_d) - cam_lo
    cla, sla = math.cos(la), math.sin(la)
    cdl, sdl = math.cos(dl), math.sin(dl)
    return cla * sdl, ccl * sla - scl * cla * cdl, scl * sla + ccl * cla * cdl


def _add_globe_seg(segs, x0, y0, z0, x1, y1, z1, r, cy, br, depth_shade=False):
    if z0 < 0.0 and z1 < 0.0:
        return
    if z0 < 0.0:
        t = -z0 / max(1e-6, z1 - z0)
        x0, y0, z0 = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, 0.0
    elif z1 < 0.0:
        t = z0 / max(1e-6, z0 - z1)
        x1, y1, z1 = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, 0.0
    d0 = math.hypot(x0, y0)
    if d0 > 1.0:
        x0 /= d0; y0 /= d0
    d1 = math.hypot(x1, y1)
    if d1 > 1.0:
        x1 /= d1; y1 /= d1
    sx0, sy0 = int(round(x0 * r)), int(round(y0 * r + cy))
    sx1, sy1 = int(round(x1 * r)), int(round(y1 * r + cy))
    if sx0 != sx1 or sy0 != sy1:
        if depth_shade:
            zm = max(0.0, min(1.0, 0.5 * (z0 + z1)))
            br = int(34 + (br - 34) * (0.25 + 0.75 * zm))
        segs.append((sx0, sy0, sx1, sy1, br))


def _add_globe_curve(splines, lat_lon_pts, ccl, scl, cam_lo, r, cy, br):
    """Project a smooth front-facing arc as SDK v1.6.0 spline(s) cleanly tucked inside r."""
    run = []
    for la, lo in lat_lon_pts:
        x, y, z = _proj_unit(la, lo, ccl, scl, cam_lo)
        if z > 0.03:
            d = math.hypot(x, y)
            if d > 1.0:
                x /= d; y /= d
            run.append((int(round(x * r)), int(round(y * r + cy))))
        else:
            if len(run) >= 3:
                splines.append((br, run))
            run = []
    if len(run) >= 3:
        splines.append((br, run))


def _proj3d(x, y, z, cy, sy, cp, sp, y_off=8):
    x1 = x * cy - z * sy
    z1 = x * sy + z * cy
    y2 = y * cp - z1 * sp
    z2 = y * sp + z1 * cp
    sc = 185.0 / max(45.0, 185.0 - z2)
    return int(round(x1 * sc)), int(round(y2 * sc)) + y_off, z2


def _add_solid_box(segs, cx, cy_, cz, hx, hy, hz, rcy, rsy, rcp, rsp, br):
    """F Flight-style backface-culled 3D solid panel box."""
    verts = [
        (cx - hx, cy_ - hy, cz - hz), (cx + hx, cy_ - hy, cz - hz),
        (cx + hx, cy_ + hy, cz - hz), (cx - hx, cy_ + hy, cz - hz),
        (cx - hx, cy_ - hy, cz + hz), (cx + hx, cy_ - hy, cz + hz),
        (cx + hx, cy_ + hy, cz + hz), (cx - hx, cy_ + hy, cz + hz),
    ]
    p = [_proj3d(vx, vy, vz, rcy, rsy, rcp, rsp) for vx, vy, vz in verts]
    faces = [
        (0, 1, 2, 3), (5, 4, 7, 6), (4, 0, 3, 7),
        (1, 5, 6, 2), (3, 2, 6, 7), (4, 5, 1, 0),
    ]
    drawn = set()
    for a, b, c, d in faces:
        # 2D signed area backface test (front faces only!)
        area = (p[b][0] - p[a][0]) * (p[c][1] - p[a][1]) - (p[b][1] - p[a][1]) * (p[c][0] - p[a][0])
        if area <= 0:
            continue
        for u, v in ((a, b), (b, c), (c, d), (d, a)):
            key = (u, v) if u < v else (v, u)
            if key not in drawn:
                drawn.add(key)
                segs.append((p[u][0], p[u][1], p[v][0], p[v][1], br))


def get_mirror_frame() -> dict:
    with _frame_lock:
        return {
            "active": space_state["active"],
            "mode": space_state["view"],
            "station": space_state["craft"],
            "segs": list(_last_frame["segs"]),
            "pins": list(_last_frame["pins"]),
            "top": _last_frame["top"],
            "bot": _last_frame["bot"],
        }


def _render_frame():
    global _cam_lon, _cam_lat, _craft_yaw, _craft_pitch, _launch_sim_t
    t = time.monotonic() - _t0
    jx, jy = _vec_in["jx"], _vec_in["jy"]
    view = space_state["view"]

    cirs = []      # (cx, cy, r, inten)
    splines = []   # (inten, [(x, y), ...])
    segs = []      # (x0, y0, x1, y1, inten)
    pins = []      # (x, y, label)

    if view == "ORBIT GLOBE":
        if abs(jx) > 20 or abs(jy) > 20:
            space_state["auto_lock"] = False
            _cam_lon = (_cam_lon + jx * 0.075 + 180.0) % 360.0 - 180.0
            _cam_lat = max(-65.0, min(65.0, _cam_lat + jy * 0.055))
        elif space_state["auto_lock"]:
            _cam_lon += (space_state["iss_lon"] - _cam_lon) * 0.10
            _cam_lat += (space_state["iss_lat"] * 0.5 - _cam_lat) * 0.10
        else:
            _cam_lon = (_cam_lon + 0.65 + 180.0) % 360.0 - 180.0

        R, R_IN, CY = 70, 68.2, 8.0
        cirs.append((0, int(CY), R, 96))
        ccl, scl = math.cos(math.radians(_cam_lat)), math.sin(math.radians(_cam_lat))
        cam_lo = math.radians(_cam_lon)

        # Twinkling deep-space stars outside the globe limb
        for idx, (stx, sty) in enumerate(BG_STARS[:10]):
            sb = 78 if ((int(t * 4) + idx) % 5) else 42
            segs.append((stx, sty, stx + 1, sty, sb))

        # Smooth SDK v1.6.0 curved Equator & 2 main Meridians (compact 10-pt splines!)
        _add_globe_curve(splines, [(0.0, float(lo)) for lo in range(-180, 185, 24)], ccl, scl, cam_lo, R_IN, CY, 38)
        for lon_g in (-90.0, 0.0, 90.0, 180.0):
            _add_globe_curve(splines, [(float(la), lon_g) for la in range(-75, 76, 25)], ccl, scl, cam_lo, R_IN, CY, 24)

        # High-detail 12-landmass continents with true 3D spherical depth-cued brightness!
        for cont in CONTINENTS:
            px, py, pz = _proj_unit(cont[0][0], cont[0][1], ccl, scl, cam_lo)
            for la, lo in cont[1:]:
                nx, ny, nz = _proj_unit(la, lo, ccl, scl, cam_lo)
                _add_globe_seg(segs, px, py, pz, nx, ny, nz, R_IN, CY, 118, depth_shade=True)
                px, py, pz = nx, ny, nz

        # Live Day/Night Solar Terminator curve (based on real current UTC time!)
        gm = time.gmtime()
        utc_h = gm.tm_hour + gm.tm_min / 60.0
        sun_lon = (12.0 - utc_h) * 15.0
        sun_dec = 23.44 * math.sin(math.radians((gm.tm_yday - 81) * 360.0 / 365.0))
        sd_r = math.radians(sun_dec)
        term_pts = []
        for lo in range(-180, 181, 24):
            dl_r = math.radians(lo - sun_lon)
            t_lat = math.degrees(math.atan2(-math.cos(dl_r), max(1e-4, math.tan(sd_r))))
            term_pts.append((t_lat, float(lo)))
        _add_globe_curve(splines, term_pts, ccl, scl, cam_lo, R_IN, CY, 52)

        # Smooth SDK v1.6.0 Live Aurora Borealis oval driven by real NOAA Kp!
        aur_lat = max(48.0, 73.0 - space_state["kp"] * 2.8)
        aur_br = 122 if space_state["kp"] >= 4.0 else 78
        aur_pts = [(aur_lat + 2.0 * math.sin(lo * 0.09 + t * 3.0), float(lo)) for lo in range(-180, 185, 24)]
        _add_globe_curve(splines, aur_pts, ccl, scl, cam_lo, R_IN, CY, aur_br)

        # Glowing curved ISS 51.6-deg orbital track ring!
        iss_track = []
        iss_phase = math.asin(max(-1.0, min(1.0, space_state["iss_lat"] / 51.6)))
        for k in range(-6, 7):
            u = k * 18.0
            la = 51.6 * math.sin(iss_phase + math.radians(u))
            lo = ((space_state["iss_lon"] + u + 180.0) % 360.0) - 180.0
            iss_track.append((la, lo))
        _add_globe_curve(splines, iss_track, ccl, scl, cam_lo, R_IN * 1.02, CY, 62)

        # Animated Rocket Launch Trajectory Arc rising from Cape Canaveral (28.5N, -80.6W)!
        arc_pts = []
        for k in range(8):
            u = k / 7.0
            la = 28.5 + u * 18.0
            lo = -80.6 + u * 36.0
            x, y, z = _proj_unit(la, lo, ccl, scl, cam_lo)
            if z > 0.02:
                alt_scale = R_IN * (1.0 + 0.14 * math.sin(u * math.pi))
                arc_pts.append((int(round(x * alt_scale)), int(round(y * alt_scale + CY))))
        if len(arc_pts) >= 3:
            splines.append((108, arc_pts))

        # Live Starlink Train (7 bright satellites streaking in formation along 53 deg inclination!)
        base_phase = (t * 14.0) % 360.0
        for s_i in range(7):
            ph = math.radians(base_phase - s_i * 4.5)
            la = 53.0 * math.sin(ph)
            lo = ((math.degrees(ph) - 65.0 + 180.0) % 360.0) - 180.0
            x, y, z = _proj_unit(la, lo, ccl, scl, cam_lo)
            if z > 0.05:
                sx, sy = int(round(x * (R + 4))), int(round(y * (R + 4) + CY))
                segs.append((sx - 1, sy, sx + 1, sy, 124))
                if s_i == 0:
                    pins.append((sx, sy, "STARLINK"))

        # Live ISS Marker
        ix, iy, iz = _proj_unit(space_state["iss_lat"], space_state["iss_lon"], ccl, scl, cam_lo)
        if iz > -0.02:
            sx, sy = int(round(ix * (R + 3))), int(round(iy * (R + 3) + CY))
            segs.append((sx - 7, sy, sx + 7, sy, 126))
            segs.append((sx - 5, sy - 4, sx - 5, sy + 4, 120))
            segs.append((sx + 5, sy - 4, sx + 5, sy + 4, 120))
            pins.append((sx, sy, "ISS"))

        top = f"PISPACE GLOBE KP:{space_state['kp']:.1f}"
        bot = f"ISS {space_state['iss_lat']:.0f},{space_state['iss_lon']:.0f} {space_state['iss_alt']}KM"

    elif view == "3D CRAFT":
        _craft_yaw += (jx * 0.0007 if abs(jx) > 20 else 0.024)
        if abs(jy) > 20:
            _craft_pitch = max(-1.2, min(1.2, _craft_pitch + jy * 0.0006))
        cy, sy = math.cos(_craft_yaw), math.sin(_craft_yaw)
        cp, sp = math.cos(_craft_pitch), math.sin(_craft_pitch)
        craft = space_state["craft"]

        if craft == "ISS":
            # F Flight-style solid 3D modules + main truss + 4 giant solar wing pairs
            _add_solid_box(segs, 0, -6, 0, 10, 8, 28, cy, sy, cp, sp, 122)
            _add_solid_box(segs, 0, 0, 0, 74, 3, 3, cy, sy, cp, sp, 105)
            for wx in (-64, -44, 44, 64):
                for side in (-1, 1):
                    y0, y1 = side * 7, side * 52
                    p0 = _proj3d(wx - 6, y0, 0, cy, sy, cp, sp)
                    p1 = _proj3d(wx + 6, y0, 0, cy, sy, cp, sp)
                    p2 = _proj3d(wx + 6, y1, 0, cy, sy, cp, sp)
                    p3 = _proj3d(wx - 6, y1, 0, cy, sy, cp, sp)
                    segs.extend([
                        (p0[0], p0[1], p1[0], p1[1], 95), (p1[0], p1[1], p2[0], p2[1], 95),
                        (p2[0], p2[1], p3[0], p3[1], 95), (p3[0], p3[1], p0[0], p0[1], 95),
                    ])
            top = "PISPACE 3D: ISS STATION"
            bot = "109M SPAN  B2:NEXT CRAFT"

        elif craft == "JWST":
            # 5-layer Kapton diamond sunshield + 3D hexagonal golden primary mirror + tripod
            for idx, y in enumerate((-18, -23, -28)):
                br = 118 - idx * 24
                pts = [_proj3d(0, y, 58, cy, sy, cp, sp), _proj3d(42, y, 0, cy, sy, cp, sp),
                       _proj3d(0, y, -58, cy, sy, cp, sp), _proj3d(-42, y, 0, cy, sy, cp, sp)]
                for i in range(4):
                    segs.append((pts[i][0], pts[i][1], pts[(i + 1) % 4][0], pts[(i + 1) % 4][1], br))
            # Hexagonal primary mirror (outer + inner ring)
            for rad, br in ((28, 126), (12, 85)):
                hpts = [_proj3d(rad * math.cos(i * math.pi / 3), 18 + rad * math.sin(i * math.pi / 3), -12, cy, sy, cp, sp) for i in range(6)]
                for i in range(6):
                    segs.append((hpts[i][0], hpts[i][1], hpts[(i + 1) % 6][0], hpts[(i + 1) % 6][1], br))
            sec = _proj3d(0, 18, 32, cy, sy, cp, sp)
            for tx, ty in ((0, 46), (-24, -4), (24, -4)):
                tp = _proj3d(tx, ty, -12, cy, sy, cp, sp)
                segs.append((tp[0], tp[1], sec[0], sec[1], 100))
            top = "PISPACE 3D: JAMES WEBB"
            bot = "6.5M L2 1.5M KM  B2:NEXT"

        else:  # SATURN V
            _add_solid_box(segs, 0, -28, 0, 12, 24, 12, cy, sy, cp, sp, 118)
            _add_solid_box(segs, 0, 12, 0, 9, 18, 9, cy, sy, cp, sp, 110)
            _add_solid_box(segs, 0, 38, 0, 6, 10, 6, cy, sy, cp, sp, 105)
            tip = _proj3d(0, 66, 0, cy, sy, cp, sp)
            for ax, az in ((-6, -6), (6, -6), (6, 6), (-6, 6)):
                bp = _proj3d(ax, 48, az, cy, sy, cp, sp)
                segs.append((bp[0], bp[1], tip[0], tip[1], 125))
            for fx, fz in ((-24, 0), (24, 0), (0, -24), (0, 24)):
                p_in = _proj3d(fx * 0.5, -36, fz * 0.5, cy, sy, cp, sp)
                p_out = _proj3d(fx, -54, fz, cy, sy, cp, sp)
                p_bot = _proj3d(fx * 0.5, -52, fz * 0.5, cy, sy, cp, sp)
                segs.append((p_in[0], p_in[1], p_out[0], p_out[1], 95))
                segs.append((p_out[0], p_out[1], p_bot[0], p_bot[1], 95))
            top = "PISPACE 3D: SATURN V"
            bot = "110.6M APOLLO  B2:NEXT"

    elif view == "LAUNCHPAD":
        if space_state["launch_sim"]:
            _launch_sim_t += 0.045
            if _launch_sim_t > 6.0:
                space_state["launch_sim"] = False
                _launch_sim_t = 0.0
        lift = int(min(95, (_launch_sim_t ** 2) * 8.0)) if space_state["launch_sim"] else 0
        ry = -18 + lift
        # Rocket silhouette
        segs.extend([
            (-9, ry, -9, ry + 54, 120), (9, ry, 9, ry + 54, 120),
            (-9, ry + 54, 0, ry + 78, 126), (9, ry + 54, 0, ry + 78, 126),
            (-9, ry, 9, ry, 100),
            (-9, ry + 12, -22, ry - 8, 95), (-22, ry - 8, -9, ry, 95),
            (9, ry + 12, 22, ry - 8, 95), (22, ry - 8, 9, ry, 95),
        ])
        # Exhaust plume
        plume = (22 + int(22 * abs(math.sin(t * 28)))) if space_state["launch_sim"] else (10 + int(8 * abs(math.sin(t * 16))))
        segs.append((-6, ry, 0, max(-85, ry - plume), 125))
        segs.append((6, ry, 0, max(-85, ry - plume), 125))
        # Pad & umbilical tower
        segs.extend([
            (-86, -26, 86, -26, 68),
            (-52, -26, -52, 54, 60), (-38, -26, -38, 54, 60), (-52, 54, -38, 54, 60),
            (-38, 34, -12 if not space_state["launch_sim"] else -30, 34, 58),
        ])
        pins.append((-96, -52, space_state["launch_name"][:9]))
        top = "PISPACE LAUNCHPAD (B2:SIM)"
        bot = space_state["launch_name"][:24]

    else:  # SOLAR ORRERY
        tilt = 0.48 + (jy * 0.002 if abs(jy) > 20 else 0.0)
        cirs.append((0, 6, 8, 126))
        planets = [
            ("MER", 18, 4.1, 68), ("VEN", 29, 1.6, 82),
            ("EAR", 42, 1.0, 108), ("MAR", 56, 0.53, 92),
            ("JUP", 74, 0.16, 110), ("SAT", 94, 0.08, 116),
        ]
        for nm, rad, spd, br in planets:
            pts = []
            for k in range(25):
                a = (k / 24.0) * 2.0 * math.pi
                pts.append((int(round(rad * math.cos(a))), int(round(rad * math.sin(a) * tilt + 6))))
            splines.append((38, pts))
            ang = t * spd * 0.65 + rad
            px, py = int(round(rad * math.cos(ang))), int(round(rad * math.sin(ang) * tilt + 6))
            cirs.append((px, py, 3 if rad < 70 else 5, br))
            if nm == "SAT":
                segs.append((px - 10, py - 2, px + 10, py + 2, 120))
            if nm in ("EAR", "JUP", "SAT"):
                pins.append((px, py, nm))
        top = "PISPACE 3D SOLAR ORRERY"
        bot = "CURVED ORBITS  B1:VIEW"

    # Build mirror segments for 1080p HDMI TV & /mirror
    mirror_segs = list(segs)
    for cx, cy_, rad, inten in cirs:
        for i in range(24):
            a0, a1 = (i / 24.0) * 2.0 * math.pi, ((i + 1) / 24.0) * 2.0 * math.pi
            mirror_segs.append((
                int(round(cx + rad * math.cos(a0))), int(round(cy_ + rad * math.sin(a0))),
                int(round(cx + rad * math.cos(a1))), int(round(cy_ + rad * math.sin(a1))), inten
            ))
    for inten, pts in splines:
        for i in range(len(pts) - 1):
            mirror_segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], inten))

    with _frame_lock:
        _last_frame["segs"] = mirror_segs
        _last_frame["pins"] = list(pins)
        _last_frame["top"] = top[:25]
        _last_frame["bot"] = bot[:25]
        _last_frame["ts"] = time.monotonic()

    # Stream compact packet to pispace.um2
    out = ["SP_CLR\n"]
    for cx, cy_, rad, inten in cirs[:8]:
        out.append(f"SP_CIR {cx} {cy_} {rad} {inten}\n")
    for inten, pts in splines[:8]:
        hx = "".join(f"{max(-116, min(116, px)) & 0xFF:02X}{max(-96, min(100, py)) & 0xFF:02X}" for px, py in pts[:16])
        out.append(f"SPS {int(inten) & 0xFF:02X}{hx}\n")
    if segs:
        chunk = []
        for x0, y0, x1, y1, inten in segs[:115]:
            chunk.append(f"{max(-116, min(116, x0)) & 0xFF:02X}{max(-96, min(100, y0)) & 0xFF:02X}{max(-116, min(116, x1)) & 0xFF:02X}{max(-96, min(100, y1)) & 0xFF:02X}{int(inten) & 0xFF:02X}")
            if len(chunk) == 11:
                out.append("SPB " + "".join(chunk) + "\n")
                chunk.clear()
        if chunk:
            out.append("SPB " + "".join(chunk) + "\n")
    for px, py, lb in pins[:8]:
        out.append(f"SP_PIN {px} {py} {lb[:9]}\n")
    out.append(f"SP_TOP {top[:25]}\n")
    out.append(f"SP_BOT {bot[:25]}\n")
    out.append("SP_END\n")
    if _serial_write:
        _serial_write("".join(out))


def _audio_watchdog():
    while True:
        if time.monotonic() - _last_hb < 1.5:
            space_state["active"] = True
            _sync_bt_audio(True)
        else:
            space_state["active"] = False
            _sync_bt_audio(False)
        time.sleep(0.25)


def _worker():
    while True:
        if time.monotonic() - _last_hb < 1.5:
            try:
                _render_frame()
            except Exception:
                pass
            time.sleep(0.070)  # ~14 fps smooth & zero USB-CDC overflow!
        else:
            time.sleep(0.3)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb, _launch_sim_t
    if line.startswith("SP_IN "):
        _last_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 7:
            _vec_in["jx"] = int(parts[1])
            _vec_in["jy"] = int(parts[2])
            if int(parts[3]):  # B1 -> cycle view
                space_state["view_idx"] = (space_state["view_idx"] + 1) % len(VIEWS)
                space_state["view"] = VIEWS[space_state["view_idx"]]
            if int(parts[4]):  # B2 -> mode/next craft/launch sim
                if space_state["view"] == "3D CRAFT":
                    space_state["craft_idx"] = (space_state["craft_idx"] + 1) % len(CRAFTS)
                    space_state["craft"] = CRAFTS[space_state["craft_idx"]]
                elif space_state["view"] == "LAUNCHPAD":
                    space_state["launch_sim"] = True
                    _launch_sim_t = 0.0
                else:
                    space_state["auto_lock"] = not space_state["auto_lock"]
            if int(parts[5]):  # B3 -> cycle sat / craft
                if space_state["view"] == "3D CRAFT":
                    space_state["craft_idx"] = (space_state["craft_idx"] + 1) % len(CRAFTS)
                    space_state["craft"] = CRAFTS[space_state["craft_idx"]]
                else:
                    space_state["sat_idx"] = (space_state["sat_idx"] + 1) % len(SATS)
                    space_state["sat"] = SATS[space_state["sat_idx"]]
            if int(parts[6]):  # B4 -> toggle NASA BT audio
                space_state["bt_audio"] = not space_state["bt_audio"]
        return True
    return False


def update_config(data: dict) -> dict:
    global _launch_sim_t
    if "view_idx" in data:
        idx = int(data["view_idx"]) % len(VIEWS)
        space_state["view_idx"] = idx
        space_state["view"] = VIEWS[idx]
    if "craft_idx" in data:
        idx = int(data["craft_idx"]) % len(CRAFTS)
        space_state["craft_idx"] = idx
        space_state["craft"] = CRAFTS[idx]
    if "launch_sim" in data:
        space_state["launch_sim"] = bool(data["launch_sim"])
        _launch_sim_t = 0.0
    if "bt_audio" in data:
        space_state["bt_audio"] = bool(data["bt_audio"])
    return {"ok": True, "space": space_state}


def start(serial_write_fn):
    global _serial_write
    _serial_write = serial_write_fn
    threading.Thread(target=_telemetry_worker, daemon=True).start()
    threading.Thread(target=_audio_watchdog, daemon=True).start()
    threading.Thread(target=_worker, daemon=True).start()
