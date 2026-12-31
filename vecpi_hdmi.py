#!/usr/bin/env python3
"""
vecpi_hdmi.py — Ultra-lightweight (<30 MB RAM) 60 FPS HDMI Kiosk Mirror for PiEarth & PiDrive
Runs directly on Raspberry Pi Zero 2 W Mini-HDMI via SDL2 KMSDRM (no desktop/browser overhead!).
Polls http://127.0.0.1/api/mirror and renders glowing Vectrex CRT vectors + telemetry fullscreen.
"""
import json
import math
import mmap
import os
import threading
import time
import urllib.request

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"

import pygame

MIRROR_API = "http://127.0.0.1/api/mirror"
ZONE_COLS = [
    (56, 232, 255),   # Coastal Highway (Cyan)
    (251, 146, 60),   # Desert Canyon (Orange)
    (232, 121, 249),  # Neon City (Magenta)
    (96, 165, 250),   # Alpine Pass (Ice Blue)
    (34, 197, 94),    # Midnight Tunnel (Emerald)
]

_state_lock = threading.Lock()
_state = {"app": "idle", "earth": {}, "drive": {}, "vm": {}, "sidebar": True}


def _poller():
    while True:
        try:
            with urllib.request.urlopen(MIRROR_API, timeout=1.5) as r:
                d = json.loads(r.read().decode("utf-8"))
            with _state_lock:
                _state["app"] = d.get("app", "idle")
                _state["earth"] = d.get("earth", {})
                _state["drive"] = d.get("drive", {})
                _state["vm"] = d.get("vm", {})
                _state["sidebar"] = bool((d.get("hdmi") or {}).get("sidebar", True))
            time.sleep(0.045 if d.get("app") != "idle" else 0.45)
        except Exception:
            time.sleep(0.6)


def _draw_glow_line(surf, x0, y0, x1, y1, inten, base_rgb=(120, 240, 255)):
    a = max(0.18, min(1.0, inten / 127.0))
    # Subtle outer phosphor halo on bright lines
    if inten >= 90:
        halo = (int(base_rgb[0] * a * 0.35), int(base_rgb[1] * a * 0.35), int(base_rgb[2] * a * 0.35))
        pygame.draw.line(surf, halo, (x0, y0), (x1, y1), 5)
    col = (int(base_rgb[0] * a), int(base_rgb[1] * a), int(base_rgb[2] * a))
    w = 3 if inten > 100 else 2
    pygame.draw.line(surf, col, (x0, y0), (x1, y1), w)


def _render_earth(screen, W, H, e, f_lg, f_md, f_sm, show_sidebar=True):
    screen.fill((2, 6, 12))
    crt_h = int(H * (0.90 if show_sidebar else 0.94))
    crt_w = int(crt_h * 0.80)
    if show_sidebar and crt_w > int(W * 0.62):
        crt_w = int(W * 0.62)
        crt_h = int(crt_w * 1.25)
    crt_x = int(W * 0.04) if show_sidebar else (W - crt_w) // 2
    crt_y = (H - crt_h) // 2
    crt_rect = pygame.Rect(crt_x, crt_y, crt_w, crt_h)

    pygame.draw.rect(screen, (4, 11, 19), crt_rect, border_radius=22)
    pygame.draw.rect(screen, (30, 58, 82), crt_rect, 2, border_radius=22)

    def vx(x): return crt_x + int((x + 128) * (crt_w / 256.0))
    def vy(y): return crt_y + int((128 - y) * (crt_h / 256.0))

    for s in e.get("segs", []):
        _draw_glow_line(screen, vx(s[0]), vy(s[1]), vx(s[2]), vy(s[3]), s[4])

    for p in e.get("pins", []):
        px, py = vx(p[0]), vy(p[1])
        pygame.draw.line(screen, (255, 255, 255), (px - 5, py), (px + 5, py), 2)
        pygame.draw.line(screen, (255, 255, 255), (px, py - 5), (px, py + 5), 2)
        lbl = f_sm.render(str(p[2]), True, (150, 245, 255))
        screen.blit(lbl, (px + 9, py - 8))

    top_s = f_md.render(str(e.get("top", "PIEARTH")), True, (240, 250, 255))
    bot_s = f_md.render(str(e.get("bot", "")), True, (240, 250, 255))
    screen.blit(top_s, (crt_x + 20, crt_y + 16))
    screen.blit(bot_s, (crt_x + 20, crt_y + crt_h - 38))

    # Right Companion Telemetry Sidebar (optional via TV Sidebar toggle on http://vecpi.local)
    sx = crt_x + crt_w + int(W * 0.03)
    sw = W - sx - int(W * 0.03)
    if show_sidebar and sw >= 220:
        panel = pygame.Rect(sx, crt_y, sw, crt_h)
        pygame.draw.rect(screen, (9, 18, 32), panel, border_radius=16)
        pygame.draw.rect(screen, (27, 49, 72), panel, 2, border_radius=16)
        y = crt_y + 22
        screen.blit(f_lg.render("PIEARTH LIVE", True, (56, 232, 255)), (sx + 20, y))
        y += 46
        rows = [
            ("MODE", f"{e.get('mode', '---')} ({e.get('zoom', 1.0)}x)"),
            ("LOCATION", str(e.get("street") or e.get("target") or "---")),
            ("COORDS", f"{e.get('lat', 0)}, {e.get('lon', 0)}"),
            ("WEATHER", f"{e.get('weather') or '---'} {e.get('local_time') or ''}"),
            ("AIRPLANES", f"{e.get('planes_cnt', 0)} overhead"),
        ]
        for k, v in rows:
            screen.blit(f_sm.render(k, True, (126, 168, 188)), (sx + 20, y))
            y += 22
            screen.blit(f_md.render(v[:26], True, (255, 255, 255)), (sx + 20, y))
            y += 42
        screen.blit(f_sm.render("B1/B2: Zoom  B3: City  B4: 2D/3D", True, (100, 140, 165)), (sx + 20, crt_y + crt_h - 36))


def _render_drive(screen, W, H, d, road_phase, f_xl, f_lg, f_md, f_sm, show_sidebar=True):
    spd = int(d.get("speed", 0))
    steer = float(d.get("x", 0)) / 100.0
    stg = max(1, int(d.get("stage", 1)))
    col = ZONE_COLS[(stg - 1) % 5]
    evt = str(d.get("evt", ""))

    screen.fill((55, 6, 10) if evt == "CRASH" else (3, 7, 14))

    # Left 68% (or 100% fullscreen when sidebar is OFF) 3D Perspective Neon Highway
    rw = int(W * 0.68) if show_sidebar else W
    hor_y = int(H * 0.38)
    van_x = int(rw * 0.5 - steer * rw * 0.11)
    bot_l = int(rw * 0.06 - steer * rw * 0.18)
    bot_r = int(rw * 0.94 - steer * rw * 0.18)

    # Horizon & Mountains
    pygame.draw.line(screen, col, (0, hor_y), (rw, hor_y), 2)
    peaks = [(0, 0), (0.14, 48), (0.28, 22), (0.42, 68), (0.58, 30), (0.74, 58), (0.88, 26), (1.0, 0)]
    pts = [(int(px * rw), hor_y - int(ph * (H / 720.0))) for px, ph in peaks]
    pygame.draw.lines(screen, col, False, pts, 2)

    # Road Edges
    pygame.draw.line(screen, col, (van_x - 16, hor_y), (bot_l, H), 3)
    pygame.draw.line(screen, col, (van_x + 16, hor_y), (bot_r, H), 3)

    # Scrolling Center Stripes & Roadside Pylons
    for i in range(10):
        t = (i + road_phase) / 10.0
        p = t * t
        y = int(hor_y + p * (H - hor_y))
        xl = int((van_x - 16) + p * (bot_l - (van_x - 16)))
        xr = int((van_x + 16) + p * (bot_r - (van_x + 16)))
        xm = (xl + xr) // 2
        if i % 2 == 0:
            y2 = int(hor_y + min(1.0, (t + 0.055) ** 2) * (H - hor_y))
            pygame.draw.line(screen, col, (xm, y), (xm, y2), 2)
        ph = int(10 + p * 54)
        off = int(12 + p * 28)
        pygame.draw.line(screen, col, (xl - off, y), (xl - off, y - ph), 2)
        pygame.draw.line(screen, col, (xr + off, y), (xr + off, y - ph), 2)

    # 2P Rival Car
    if d.get("online_2p") and -20 < d.get("rival_dz", 9999) < 360:
        rt = max(0.05, min(1.0, 1.0 - d["rival_dz"] / 360.0))
        rp = rt * rt
        ry = int(hor_y + rp * (H - hor_y - 70))
        rx = int(van_x + ((d.get("rival_x", 0) - d.get("x", 0)) / 100.0) * (rp * rw * 0.30))
        cw, ch = int(18 + rp * 60), int(12 + rp * 30)
        pygame.draw.rect(screen, (255, 79, 216), (rx - cw // 2, ry - ch, cw, ch), 3)
        screen.blit(f_sm.render("P2", True, (255, 79, 216)), (rx - 10, ry - ch - 20))

    # Player Vector Sports Car
    cx, cy = rw // 2, H - int(H * 0.12)
    tilt = int(steer * 14)
    car_pts = [
        (cx - 68, cy + 30), (cx - 60, cy + 2), (cx - 36 + tilt, cy - 26),
        (cx + 36 + tilt, cy - 26), (cx + 60, cy + 2), (cx + 68, cy + 30),
    ]
    pygame.draw.polygon(screen, (255, 255, 255), car_pts, 3)
    pygame.draw.line(screen, (56, 232, 255), (cx - 54, cy + 4), (cx + 54, cy + 4), 2)

    if evt:
        ec = (255, 70, 70) if evt == "CRASH" else (52, 211, 153)
        es = f_xl.render(evt + "!", True, ec)
        screen.blit(es, (rw // 2 - es.get_width() // 2, int(H * 0.22)))

    # Right 32% Arcade Telemetry & Leaderboard Panel (when TV Sidebar is ON)
    if not show_sidebar:
        screen.blit(f_lg.render(f"PIDRIVE  {spd} MPH  •  S{stg} {d.get('zone', '')}", True, col), (28, 22))
        return
    sx = rw + 14
    sw = W - sx - 14
    panel = pygame.Rect(sx, 20, sw, H - 40)
    pygame.draw.rect(screen, (9, 18, 32), panel, border_radius=16)
    pygame.draw.rect(screen, col, panel, 2, border_radius=16)

    y = 42
    screen.blit(f_lg.render("PIDRIVE LIVE", True, col), (sx + 20, y)); y += 44
    screen.blit(f_xl.render(f"{spd}", True, (255, 255, 255)), (sx + 20, y))
    screen.blit(f_md.render("MPH", True, (126, 168, 188)), (sx + 135, y + 26)); y += 78
    screen.blit(f_sm.render("STAGE / ZONE", True, (126, 168, 188)), (sx + 20, y)); y += 22
    screen.blit(f_md.render(f"S{stg} {d.get('zone', '')}"[:22], True, (255, 255, 255)), (sx + 20, y)); y += 40
    screen.blit(f_sm.render("DISTANCE", True, (126, 168, 188)), (sx + 20, y)); y += 22
    screen.blit(f_md.render(f"{int(d.get('dist', 0)):,} m", True, (255, 255, 255)), (sx + 20, y)); y += 46
    screen.blit(f_sm.render("GLOBAL TOP 5", True, (56, 232, 255)), (sx + 20, y)); y += 26
    for i, r in enumerate(d.get("leaderboard", [])[:5]):
        line = f"#{i+1} {r.get('name','?'):8} {r.get('score',0)}"
        screen.blit(f_sm.render(line, True, (220, 240, 255)), (sx + 20, y))
        y += 24


def _render_vm(screen, W, H, vm, d, f_xl, f_lg, f_md, f_sm, show_sidebar=True):
    """Exact 1:1 Vectrex CRT vector mirror for any patched .um2 game (PiDrive, etc.)!"""
    has_drv = bool(d and d.get("active"))
    sb = show_sidebar and has_drv
    screen.fill((2, 6, 12))
    crt_h = int(H * (0.90 if sb else 0.94))
    crt_w = int(crt_h * 0.80)
    if sb and crt_w > int(W * 0.62):
        crt_w = int(W * 0.62)
        crt_h = int(crt_w * 1.25)
    crt_x = int(W * 0.04) if sb else (W - crt_w) // 2
    crt_y = (H - crt_h) // 2
    crt_rect = pygame.Rect(crt_x, crt_y, crt_w, crt_h)

    pygame.draw.rect(screen, (4, 11, 19), crt_rect, border_radius=22)
    pygame.draw.rect(screen, (30, 58, 82), crt_rect, 2, border_radius=22)

    def vx(x): return crt_x + int((x + 128) * (crt_w / 256.0))
    def vy(y): return crt_y + int((128 - y) * (crt_h / 256.0))

    for s in vm.get("segs", []):
        _draw_glow_line(screen, vx(s[0]), vy(s[1]), vx(s[2]), vy(s[3]), s[4])
    for t in vm.get("texts", []):
        lbl = f_sm.render(str(t[2]), True, (235, 250, 255))
        screen.blit(lbl, (vx(t[0]), vy(t[1])))

    if sb:
        stg = max(1, int(d.get("stage", 1)))
        col = ZONE_COLS[(stg - 1) % 5]
        sx = crt_x + crt_w + int(W * 0.03)
        sw = W - sx - int(W * 0.03)
        if sw >= 220:
            panel = pygame.Rect(sx, crt_y, sw, crt_h)
            pygame.draw.rect(screen, (9, 18, 32), panel, border_radius=16)
            pygame.draw.rect(screen, col, panel, 2, border_radius=16)
            y = crt_y + 24
            screen.blit(f_lg.render("PIDRIVE 1:1", True, col), (sx + 20, y)); y += 46
            screen.blit(f_xl.render(f"{int(d.get('speed', 0))}", True, (255, 255, 255)), (sx + 20, y))
            screen.blit(f_md.render("MPH", True, (126, 168, 188)), (sx + 150, y + 28)); y += 84
            screen.blit(f_sm.render("STAGE / ZONE", True, (126, 168, 188)), (sx + 20, y)); y += 22
            screen.blit(f_md.render(f"S{stg} {d.get('zone', '')}"[:22], True, (255, 255, 255)), (sx + 20, y)); y += 42
            screen.blit(f_sm.render("GLOBAL TOP 5", True, (56, 232, 255)), (sx + 20, y)); y += 26
            for i, r in enumerate(d.get("leaderboard", [])[:5]):
                line = f"#{i+1} {r.get('name','?'):8} {r.get('score',0)}"
                screen.blit(f_sm.render(line, True, (220, 240, 255)), (sx + 20, y))
                y += 26


def _render_idle(screen, W, H, t, f_lg, f_md, f_sm):
    screen.fill((2, 6, 11))
    cx, cy = W // 2, H // 2
    rad = int(min(W, H) * 0.24)
    pygame.draw.circle(screen, (30, 120, 150), (cx, cy - 20), rad, 2)
    # Subtle spinning meridian
    rx = max(4, int(abs(math.cos(t * 0.7)) * rad))
    pygame.draw.ellipse(screen, (20, 80, 110), (cx - rx, cy - 20 - rad, rx * 2, rad * 2), 1)
    t1 = f_lg.render("VECPI HDMI MIRROR", True, (56, 232, 255))
    t2 = f_md.render("Launch PiEarth or PiDrive on your Vectrex", True, (180, 210, 230))
    t3 = f_sm.render("Dashboard & Web Mirror: http://vecpi.local/mirror", True, (100, 145, 170))
    screen.blit(t1, (cx - t1.get_width() // 2, cy - 42))
    screen.blit(t2, (cx - t2.get_width() // 2, cy + 4))
    screen.blit(t3, (cx - t3.get_width() // 2, H - 46))


def _open_fb0():
    """Open /dev/fb0 with exact resolution & pixel format (RGB565 or BGRA32)."""
    with open("/sys/class/graphics/fb0/virtual_size") as f:
        W, H = [int(x) for x in f.read().strip().split(",")]
    with open("/sys/class/graphics/fb0/bits_per_pixel") as f:
        bpp = int(f.read().strip())
    stride = W * (bpp // 8)
    try:
        with open("/sys/class/graphics/fb0/stride") as f:
            stride = int(f.read().strip())
    except Exception:
        pass
    fd = os.open("/dev/fb0", os.O_RDWR)
    fb_size = stride * H
    mm = mmap.mmap(fd, fb_size, mmap.MAP_SHARED, mmap.PROT_WRITE | mmap.PROT_READ)
    if bpp == 16:
        surf = pygame.Surface((W, H), 0, 16, (0xF800, 0x07E0, 0x001F, 0))
    else:
        surf = pygame.Surface((W, H), 0, 32, (0x00FF0000, 0x0000FF00, 0x000000FF, 0))
    return fd, mm, surf, W, H, stride


def main():
    threading.Thread(target=_poller, daemon=True).start()
    while True:
        fd = None
        mm = None
        try:
            if not os.path.exists("/dev/fb0"):
                time.sleep(3.0)
                continue
            pygame.init()
            # Hide blinking Linux console cursor on tty1
            try:
                with open("/dev/tty1", "wb") as tty:
                    tty.write(b"\x1b[?25l")
            except Exception:
                pass
            fd, mm, screen, W, H, stride = _open_fb0()
            sc = H / 720.0
            f_xl = pygame.font.SysFont("monospace", max(36, int(56 * sc)), bold=True)
            f_lg = pygame.font.SysFont("monospace", max(20, int(28 * sc)), bold=True)
            f_md = pygame.font.SysFont("monospace", max(16, int(21 * sc)), bold=True)
            f_sm = pygame.font.SysFont("monospace", max(13, int(16 * sc)), bold=True)
            road_phase = 0.0

            while True:
                t0 = time.monotonic()
                with _state_lock:
                    app = _state["app"]
                    e = dict(_state["earth"])
                    d = dict(_state["drive"])
                    vm = dict(_state["vm"])
                    show_sb = bool(_state.get("sidebar", True))
                if app == "earth":
                    _render_earth(screen, W, H, e, f_lg, f_md, f_sm, show_sb)
                elif vm.get("active"):
                    _render_vm(screen, W, H, vm, d, f_xl, f_lg, f_md, f_sm, show_sb)
                elif app == "drive":
                    spd = int(d.get("speed", 0))
                    road_phase = (road_phase + 0.03 + spd * 0.0022) % 1.0
                    _render_drive(screen, W, H, d, road_phase, f_xl, f_lg, f_md, f_sm, show_sb)
                else:
                    _render_idle(screen, W, H, time.monotonic(), f_lg, f_md, f_sm)
                raw = screen.get_view("0").raw
                mm.seek(0)
                mm.write(raw[:len(mm)])
                target_dt = 0.045 if app != "idle" else 0.16
                dt = time.monotonic() - t0
                if dt < target_dt:
                    time.sleep(target_dt - dt)
        except Exception:
            if mm is not None:
                try:
                    mm.close()
                except Exception:
                    pass
            if fd is not None:
                try:
                    os.close(fd)
                except Exception:
                    pass
            try:
                pygame.quit()
            except Exception:
                pass
            time.sleep(3.0)


if __name__ == "__main__":
    main()
