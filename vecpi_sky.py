#!/usr/bin/env python3
"""
vecpi_sky.py — PiSky Real-Time Night-Sky Planetarium & Deep-Space Telescope (SDK v1.6.0 Fast Curves)
Computes live astronomical positions (J2000 stars, 8 constellations, Moon phase, & planets with Saturn's curved rings!)
for the exact current UTC time and observer location, streaming fast curves to pisky.um2 + HDMI/Web Mirror!
"""
import datetime
import math
import os
import shutil
import signal
import subprocess
import threading
import time

_sky_radio_lock = threading.Lock()
_sky_radio_proc = None


def _sync_sky_radio(active: bool):
    global _sky_radio_proc
    with _sky_radio_lock:
        if active:
            if _sky_radio_proc is not None and _sky_radio_proc.poll() is None:
                return
            if shutil.which("mpg123"):
                try:
                    _sky_radio_proc = subprocess.Popen(
                        ["mpg123", "-q", "-b", "1024", "--preload", "0.25", "https://ice2.somafm.com/deepspaceone-128-mp3"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except Exception:
                    _sky_radio_proc = None
        else:
            if _sky_radio_proc is not None:
                try:
                    os.killpg(_sky_radio_proc.pid, signal.SIGKILL)
                except Exception:
                    try:
                        _sky_radio_proc.kill()
                    except Exception:
                        pass
                try:
                    _sky_radio_proc.wait(timeout=0.5)
                except Exception:
                    pass
                _sky_radio_proc = None

# Major bright stars: name -> (RA_hours, Dec_deg, brightness)
STARS = {
    "Polaris":    (2.53,  89.26, 118),
    # Orion
    "Betelgeuse": (5.92,   7.41, 126), "Rigel":      (5.24,  -8.20, 126),
    "Bellatrix":  (5.42,   6.35, 108), "Saiph":      (5.80,  -9.67, 102),
    "Alnitak":    (5.68,  -1.94, 112), "Alnilam":    (5.60,  -1.20, 116),
    "Mintaka":    (5.53,  -0.30, 108),
    # Ursa Major (Big Dipper)
    "Dubhe":     (11.06,  61.75, 118), "Merak":     (11.03,  56.38, 108),
    "Phecda":    (11.90,  53.69, 104), "Megrez":    (12.26,  57.03,  96),
    "Alioth":    (12.90,  55.96, 118), "Mizar":     (13.40,  54.93, 112),
    "Alkaid":    (13.79,  49.31, 116),
    # Cassiopeia (W shape)
    "Caph":       (0.15,  59.15, 108), "Schedar":    (0.68,  56.54, 112),
    "GammaCas":   (0.95,  60.72, 110), "Ruchbah":    (1.43,  60.24, 104),
    "Segin":      (1.91,  63.67,  98),
    # Cygnus (Northern Cross)
    "Deneb":     (20.69,  45.28, 124), "Sadr":      (20.37,  40.26, 108),
    "Albireo":   (19.51,  27.96, 100), "GienahCyg": (20.77,  33.97, 102),
    "Fawaris":   (19.75,  45.13, 100),
    # Leo
    "Regulus":   (10.14,  11.97, 122), "Denebola":  (11.82,  14.57, 112),
    "Algieba":   (10.33,  19.84, 110), "Zosma":     (11.24,  20.52, 102),
    # Taurus / Gemini / Winter Triangle
    "Aldebaran":  (4.60,  16.51, 124), "Elnath":     (5.44,  28.61, 112),
    "Castor":     (7.58,  31.89, 116), "Pollux":     (7.76,  28.03, 122),
    "Sirius":     (6.75, -16.72, 127), "Procyon":    (7.66,   5.22, 124),
    "Vega":      (18.62,  38.78, 127), "Altair":    (19.85,   8.87, 124),
    "Arcturus":  (14.26,  19.18, 126), "Spica":     (13.42, -11.16, 122),
    "Antares":   (16.49, -26.43, 124),
    # Southern Cross (Crux)
    "Acrux":     (12.44, -63.10, 124), "Mimosa":    (12.80, -59.69, 122),
    "Gacrux":    (12.52, -57.11, 116), "Imai":      (12.25, -58.75, 104),
}

CONSTELLATIONS = [
    ("ORION", [("Betelgeuse","Bellatrix"),("Bellatrix","Mintaka"),("Mintaka","Alnilam"),("Alnilam","Alnitak"),
               ("Alnitak","Betelgeuse"),("Mintaka","Rigel"),("Alnitak","Saiph"),("Rigel","Saiph")]),
    ("DIPPER", [("Dubhe","Merak"),("Merak","Phecda"),("Phecda","Megrez"),("Megrez","Dubhe"),
                ("Megrez","Alioth"),("Alioth","Mizar"),("Mizar","Alkaid")]),
    ("CASSIO", [("Caph","Schedar"),("Schedar","GammaCas"),("GammaCas","Ruchbah"),("Ruchbah","Segin")]),
    ("CYGNUS", [("Deneb","Sadr"),("Sadr","Albireo"),("GienahCyg","Sadr"),("Sadr","Fawaris")]),
    ("LEO",    [("Regulus","Algieba"),("Algieba","Zosma"),("Zosma","Denebola"),("Regulus","Denebola")]),
    ("CRUX",   [("Acrux","Gacrux"),("Mimosa","Imai")]),
]

TARGETS = ["SKY DOME", "SATURN 3D", "JUPITER", "MOON PHASE", "ORION", "BIG DIPPER", "CASSIOPEIA"]

sky_state = {
    "active": False,
    "target": TARGETS[0],
    "target_idx": 0,
    "lat": 40.71,
    "lon": -74.01,
    "az": 180.0,    # 0=N, 90=E, 180=S, 270=W
    "alt": 45.0,
    "zoom": 1.0,
    "lines_on": True,
    "moon_phase": 0.5,
}

_serial_write = None
_last_hb = 0.0
_vec_in = {"jx": 0, "jy": 0, "b1": 0, "b2": 0}
_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PISKY", "bot": "", "ts": 0.0}


def get_mirror_frame() -> dict:
    with _frame_lock:
        return {
            "active": sky_state["active"],
            "mode": sky_state["target"],
            "target": sky_state["target"],
            "lat": sky_state["lat"],
            "lon": sky_state["lon"],
            "zoom": sky_state["zoom"],
            "segs": list(_last_frame["segs"]),
            "pins": list(_last_frame["pins"]),
            "top": _last_frame["top"],
            "bot": _last_frame["bot"],
        }


def _julian_days_j2000():
    now = datetime.datetime.now(datetime.timezone.utc)
    j2000 = datetime.datetime(2000, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
    return (now - j2000).total_seconds() / 86400.0


def _lst_deg(d_j2000: float, lon_deg: float) -> float:
    return (280.46061837 + 360.98564736629 * d_j2000 + lon_deg) % 360.0


def _radec_to_altaz(ra_h: float, dec_deg: float, lat_deg: float, lst_deg: float):
    ha = math.radians((lst_deg - ra_h * 15.0) % 360.0)
    dec = math.radians(dec_deg)
    lat = math.radians(lat_deg)
    sin_alt = math.sin(dec) * math.sin(lat) + math.cos(dec) * math.cos(lat) * math.cos(ha)
    alt = math.asin(max(-1.0, min(1.0, sin_alt)))
    cos_az = (math.sin(dec) - math.sin(alt) * math.sin(lat)) / (max(1e-6, math.cos(alt) * math.cos(lat)))
    az = math.acos(max(-1.0, min(1.0, cos_az)))
    if math.sin(ha) > 0:
        az = 2.0 * math.pi - az
    return math.degrees(alt), math.degrees(az)


def _approx_planets(d: float):
    """Low-precision geocentric RA/Dec for Moon, Venus, Mars, Jupiter, Saturn (great for planetarium dome!)."""
    # Sun mean ecliptic longitude
    sun_l = (280.460 + 0.9856474 * d) % 360.0
    eps = math.radians(23.439)

    def ecl_to_radec(lam_deg, bet_deg=0.0):
        lam, bet = math.radians(lam_deg), math.radians(bet_deg)
        ra = math.degrees(math.atan2(math.sin(lam) * math.cos(eps) - math.tan(bet) * math.sin(eps), math.cos(lam))) % 360.0
        dec = math.degrees(math.asin(max(-1.0, min(1.0, math.sin(bet) * math.cos(eps) + math.cos(bet) * math.sin(eps) * math.sin(lam)))))
        return ra / 15.0, dec

    # Moon
    moon_l = (218.316 + 13.176396 * d) % 360.0
    moon_m = math.radians((134.963 + 13.064993 * d) % 360.0)
    moon_lam = (moon_l + 6.289 * math.sin(moon_m)) % 360.0
    moon_phase = ((moon_lam - sun_l) % 360.0) / 360.0
    sky_state["moon_phase"] = round(moon_phase, 2)

    # Outer & inner planet mean longitudes (approximate geocentric)
    p_lams = {
        "MOON":    moon_lam,
        "VENUS":   (sun_l + 32.0 * math.sin(math.radians(181.98 + 1.60213 * d))) % 360.0,
        "MARS":    (355.43 + 0.524033 * d) % 360.0,
        "JUPITER": (34.35  + 0.083091 * d) % 360.0,
        "SATURN":  (50.08  + 0.033459 * d) % 360.0,
    }
    return {k: ecl_to_radec(v) for k, v in p_lams.items()}


def _render_telescope(tgt: str):
    """SDK v1.6.0 Fast-Curve Telescope Close-Up View (Saturn 3D Rings, Jupiter & Moons, Moon Phase)!"""
    t = time.monotonic()
    cirs = []     # (cx, cy, r, inten)
    splines = []  # (inten, [(x, y), ...])
    segs = []
    pins = []
    z = max(0.8, min(1.5, sky_state["zoom"]))
    tilt = math.radians(18.0 + (sky_state["alt"] - 45.0) * 0.45)

    # Subtle eyepiece reticle
    cirs.append((0, 6, 84, 34))
    segs.append((-88, 6, -78, 6, 44)); segs.append((78, 6, 88, 6, 44))
    segs.append((0, -82, 0, -72, 44)); segs.append((0, 84, 0, 94, 44))

    if tgt == "SATURN 3D":
        r_body = int(26 * z)
        cirs.append((0, 6, r_body, 118))
        # 3 concentric tilted elliptical rings drawn as smooth SDK v1.6.0 fast curves!
        ct, st_t = math.cos(tilt), math.sin(tilt)
        for rx_s, ry_s, inten in ((2.35, 0.72, 124), (2.02, 0.62, 86), (1.68, 0.50, 64)):
            rx, ry = r_body * rx_s, r_body * ry_s
            pts = []
            for i in range(25):
                a = (i / 24.0) * 2.0 * math.pi
                ux, uy = rx * math.cos(a), ry * math.sin(a)
                px = ux * ct - uy * st_t
                py = ux * st_t + uy * ct + 6.0
                pts.append((int(px), int(py)))
            splines.append((inten, pts))
        # Titan moon orbiting
        ta = t * 0.35
        tx, ty = int(70 * math.cos(ta)), int(22 * math.sin(ta) + 6)
        pins.append((tx, ty, "TITAN"))
        top = "PISKY SATURN TELESCOPE"
        bot = "JOY:TILT B1/2:ZM B3:TGT"

    elif tgt == "JUPITER":
        r_body = int(38 * z)
        cirs.append((0, 6, r_body, 122))
        # Curved cloud bands across Jupiter!
        for band_y, inten in ((-18, 72), (-7, 94), (6, 82), (18, 68)):
            by = band_y * z
            if abs(by) >= r_body - 3:
                continue
            hw = math.sqrt(max(1.0, r_body * r_body - by * by))
            pts = []
            for i in range(9):
                u = -1.0 + (i / 8.0) * 2.0
                pts.append((int(u * hw), int(6.0 + by + 3.0 * math.cos(u * 1.5))))
            splines.append((inten, pts))
        # Great Red Spot
        cirs.append((int(12 * z), int(6 - 10 * z), max(3, int(5 * z)), 118))
        # 4 Galilean Moons
        for name, rad, spd in (("IO", 54, 0.9), ("EUROPA", 64, 0.55), ("GANYM", 74, 0.35)):
            mx = int(rad * math.cos(t * spd))
            my = int(6 + rad * 0.14 * math.sin(t * spd))
            pins.append((mx, my, name))
        top = "PISKY JUPITER + MOONS"
        bot = "B1/2:ZM B3:NEXT TARGET"

    else:  # MOON PHASE
        r_m = int(48 * z)
        cirs.append((0, 6, r_m, 114))
        ph = sky_state["moon_phase"]
        # Real-time curved lunar terminator!
        k = math.cos(ph * 2.0 * math.pi)
        pts = []
        for i in range(19):
            a = -math.pi * 0.5 + (i / 18.0) * math.pi
            px = k * r_m * math.cos(a)
            py = r_m * math.sin(a) + 6.0
            pts.append((int(px), int(py)))
        splines.append((96, pts))
        # Iconic craters (Tycho, Copernicus, Mare)
        cirs.append((int(-14 * z), int(22 * z), max(3, int(9 * z)), 54))
        cirs.append((int(16 * z), int(-4 * z), max(3, int(11 * z)), 50))
        cirs.append((int(-4 * z), int(-22 * z), max(2, int(6 * z)), 62))
        pct = int(round((1.0 - math.cos(ph * 2.0 * math.pi)) * 50.0))
        top = f"PISKY MOON {pct}% LIT"
        bot = "B1/2:ZM B3:NEXT TARGET"

    return cirs, splines, segs, pins, top, bot


def _render_sky_dome():
    """Live all-sky planetarium dome for current UTC time & observer lat/lon."""
    d = _julian_days_j2000()
    lst = _lst_deg(d, sky_state["lon"])
    lat = sky_state["lat"]
    az_rot = math.radians(sky_state["az"] - 180.0)
    z = sky_state["zoom"]
    R = 76.0 * z

    cirs = []
    splines = []
    segs = []
    pins = []

    # Fast-curve Horizon Ring & 45-deg Altitude Ring!
    if R <= 84.0:
        cirs.append((0, 6, int(R), 64))
        cirs.append((0, 6, int(R * 0.5), 34))

    def proj_dome(alt_d, az_d):
        if alt_d < -2.0:
            return None
        rr = ((90.0 - max(0.0, alt_d)) / 90.0) * R
        ang = math.radians(az_d) - az_rot
        x = -rr * math.sin(ang)
        y = rr * math.cos(ang) + 6.0
        if abs(x) > 110 or y < -76 or y > 92:
            return None
        return (int(x), int(y))

    # Compass N/E/S/W ticks on horizon
    for lbl, az_c in (("N", 0.0), ("E", 90.0), ("S", 180.0), ("W", 270.0)):
        p = proj_dome(2.0, az_c)
        if p and len(pins) < 4:
            pins.append((p[0], p[1], lbl))

    # Curved Ecliptic Arc (where the Sun, Moon, & Planets travel!) as SDK v1.6.0 spline!
    eps = math.radians(23.439)
    ecl_pts = []
    for lam_d in range(0, 361, 15):
        lam = math.radians(lam_d)
        ra = math.degrees(math.atan2(math.sin(lam) * math.cos(eps), math.cos(lam))) % 360.0
        dec = math.degrees(math.asin(math.sin(eps) * math.sin(lam)))
        alt, az = _radec_to_altaz(ra / 15.0, dec, lat, lst)
        p = proj_dome(alt, az)
        if p:
            ecl_pts.append(p)
        else:
            if len(ecl_pts) >= 3 and len(splines) < 12:
                splines.append((44, ecl_pts[:30]))
            ecl_pts = []
    if len(ecl_pts) >= 3 and len(splines) < 12:
        splines.append((44, ecl_pts[:30]))

    # Project all bright stars
    star_pos = {}
    for name, (ra_h, dec_d, br) in STARS.items():
        alt, az = _radec_to_altaz(ra_h, dec_d, lat, lst)
        p = proj_dome(alt, az)
        if p:
            star_pos[name] = p
            # Crisp 2-pixel star sparkle
            segs.append((p[0] - 1, p[1], p[0] + 1, p[1], br))
            segs.append((p[0], p[1] - 1, p[0], p[1] + 1, br))

    # Constellation stick figures (toggled by Button 4!)
    if sky_state["lines_on"]:
        for _cname, pairs in CONSTELLATIONS:
            for a, b in pairs:
                if a in star_pos and b in star_pos and len(segs) < 185:
                    pa, pb = star_pos[a], star_pos[b]
                    segs.append((pa[0], pa[1], pb[0], pb[1], 68))

    # Live Real-Time Planets + Moon!
    planets = _approx_planets(d)
    for pname, (ra_h, dec_d) in planets.items():
        alt, az = _radec_to_altaz(ra_h, dec_d, lat, lst)
        p = proj_dome(alt, az)
        if p:
            if len(cirs) < 8:
                cirs.append((p[0], p[1], 4 if pname == "MOON" else 3, 126))
            if len(pins) < 6:
                pins.append((p[0], p[1], pname[:5]))

    now_str = datetime.datetime.now().strftime("%H:%M")
    top = f"PISKY LIVE {now_str} AZ:{int(sky_state['az'])}"
    bot = f"{sky_state['target'][:10]} B3:TGT B4:LN"
    return cirs, splines, segs, pins, top, bot


def _render_frame():
    jx, jy = _vec_in["jx"], _vec_in["jy"]
    if abs(jx) > 25:
        sky_state["az"] = (sky_state["az"] + (jx / 127.0) * 3.5) % 360.0
    if abs(jy) > 25:
        sky_state["alt"] = max(10.0, min(85.0, sky_state["alt"] + (jy / 127.0) * 2.0))
    if _vec_in["b1"]:
        sky_state["zoom"] = min(1.8, round(sky_state["zoom"] + 0.03, 2))
    if _vec_in["b2"]:
        sky_state["zoom"] = max(0.75, round(sky_state["zoom"] - 0.03, 2))

    tgt = sky_state["target"]
    if tgt in ("SATURN 3D", "JUPITER", "MOON PHASE"):
        cirs, splines, segs, pins, top, bot = _render_telescope(tgt)
    else:
        cirs, splines, segs, pins, top, bot = _render_sky_dome()

    # Build mirror segs so 1080p HDMI TV & /mirror display everything identically!
    mirror_segs = list(segs)
    for cx, cy, r, inten in cirs:
        for i in range(24):
            a0 = (i / 24.0) * 2.0 * math.pi
            a1 = ((i + 1) / 24.0) * 2.0 * math.pi
            mirror_segs.append((int(cx + r * math.cos(a0)), int(cy + r * math.sin(a0)),
                                int(cx + r * math.cos(a1)), int(cy + r * math.sin(a1)), inten))
    for inten, pts in splines:
        for i in range(len(pts) - 1):
            mirror_segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], inten))

    with _frame_lock:
        _last_frame["segs"] = mirror_segs
        _last_frame["pins"] = pins[:6]
        _last_frame["top"] = top[:25]
        _last_frame["bot"] = bot[:25]
        _last_frame["ts"] = time.monotonic()

    out = ["PK_CLR\n"]
    for cx, cy, r, inten in cirs[:8]:
        out.append(f"PK_CIR {int(cx)} {int(cy)} {int(r)} {int(inten)}\n")
    for inten, pts in splines[:16]:
        hx = "".join(f"{max(-116, min(116, px)) & 0xFF:02X}{max(-96, min(100, py)) & 0xFF:02X}" for px, py in pts[:32])
        out.append(f"PKS {int(inten) & 0xFF:02X}{hx}\n")
    chunk = []
    for x0, y0, x1, y1, inten in segs[:195]:
        chunk.append(f"{x0 & 0xFF:02X}{y0 & 0xFF:02X}{x1 & 0xFF:02X}{y1 & 0xFF:02X}{inten & 0xFF:02X}")
        if len(chunk) == 11:
            out.append("PKB " + "".join(chunk) + "\n")
            chunk.clear()
    if chunk:
        out.append("PKB " + "".join(chunk) + "\n")
    for px, py, lb in pins[:6]:
        out.append(f"PK_PIN {int(px)} {int(py)} {lb}\n")
    out.append(f"PK_TOP {top[:25]}\n")
    out.append(f"PK_BOT {bot[:25]}\n")
    out.append("PK_END\n")
    if _serial_write:
        _serial_write("".join(out))


def _worker():
    while True:
        if time.monotonic() - _last_hb < 3.0:
            sky_state["active"] = True
            _sync_sky_radio(True)
            try:
                _render_frame()
            except Exception:
                pass
            time.sleep(0.065)
        else:
            sky_state["active"] = False
            _sync_sky_radio(False)
            time.sleep(0.4)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb
    if line.startswith("PK_IN "):
        _last_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 7:
            _vec_in["jx"] = int(parts[1])
            _vec_in["jy"] = int(parts[2])
            _vec_in["b1"] = int(parts[3])
            _vec_in["b2"] = int(parts[4])
            if int(parts[5]):  # B3 -> next target
                sky_state["target_idx"] = (sky_state["target_idx"] + 1) % len(TARGETS)
                sky_state["target"] = TARGETS[sky_state["target_idx"]]
            if int(parts[6]):  # B4 -> toggle constellation lines
                sky_state["lines_on"] = not sky_state["lines_on"]
        return True
    return False


def update_config(data: dict) -> dict:
    if "target_idx" in data:
        idx = int(data["target_idx"]) % len(TARGETS)
        sky_state["target_idx"] = idx
        sky_state["target"] = TARGETS[idx]
    if "lines_on" in data:
        sky_state["lines_on"] = bool(data["lines_on"])
    if "lat" in data and "lon" in data:
        sky_state["lat"] = float(data["lat"])
        sky_state["lon"] = float(data["lon"])
    return {"ok": True, "sky": sky_state}


def start(serial_write_fn):
    global _serial_write
    _serial_write = serial_write_fn
    threading.Thread(target=_worker, daemon=True).start()
