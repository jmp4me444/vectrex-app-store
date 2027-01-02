#!/usr/bin/env python3
"""
vecpi_tv.py — PiTV PC-Free YouTube & Video-to-Vectrex Streamer!
Paste any YouTube or MP4 URL into http://vecpi.local -> Pi decodes via yt-dlp + ffmpeg + OpenCV
-> streams SDK v1.6.0 smooth vector curves directly to vectv_wifi.um2 (UDP 127.0.0.1:4242) + BT speaker audio!
"""
import os
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time

try:
    import cv2
    import numpy as np
except Exception:
    cv2 = None
    np = None

W, H = 160, 120
FRAME_BYTES = W * H  # Clean grayscale — crispest, least noisy outlines on 360p YouTube!

tv_state = {
    "playing": False,
    "busy": False,
    "url": "",
    "title": "",
    "status": "Launch vectv_wifi.um2 on Vectrex, paste any YouTube URL & tap Stream!",
    "bt_audio": True,
    "preset": "classic",   # "classic" (best clean outlines), "cartoon", "high", "scanline"
    "threshold": 65,
    "smooth_curves": True,
    "fps": 0.0,
    "segs": 0,
}

_lock = threading.Lock()
_ver = 0
_vproc = None
_aproc = None
_aplay = None
_udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def _kill_pg(proc):
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=0.4)
    except Exception:
        pass


def stop_stream(msg: str = "⏹ Stream stopped."):
    global _ver, _vproc, _aproc, _aplay
    with _lock:
        _ver += 1
        _kill_pg(_vproc)
        _kill_pg(_aproc)
        _kill_pg(_aplay)
        _vproc = None
        _aproc = None
        _aplay = None
    tv_state["playing"] = False
    tv_state["busy"] = False
    tv_state["fps"] = 0.0
    tv_state["segs"] = 0
    tv_state["status"] = msg


def _frame_to_scanline_segs(gray, threshold: int = 65):
    """Low-flicker shaded monochrome Scanline TV: 28 full-height scanlines, never cuts off bottom!"""
    rows, cols = 28, 52
    small = cv2.resize(gray, (cols, rows), interpolation=cv2.INTER_AREA)
    # 1D horizontal smoothing eliminates single-pixel confetti that wastes vector budget
    small = cv2.GaussianBlur(small, (3, 1), 0.8).astype(np.float32)

    # Gentle auto-contrast stretch so faces & shadows pop on the monochrome CRT
    p_lo = float(np.percentile(small, 6))
    p_hi = float(np.percentile(small, 96))
    span = max(28.0, p_hi - p_lo)
    norm = np.clip((small - p_lo) * (255.0 / span), 0.0, 255.0)
    bias = (65.0 - float(threshold)) * 0.45
    norm = np.clip(norm + bias, 0.0, 255.0)

    # 3-level shaded luminance: 0=black(skip), 1=dim(48), 2=mid(84), 3=bright(122)
    lvl = np.zeros_like(norm, dtype=np.uint8)
    lvl[norm >= 76] = 1
    lvl[norm >= 138] = 2
    lvl[norm >= 196] = 3
    br_map = (0, 48, 84, 122)

    x_min, x_max = -104, 104
    y_min, y_max = -84, 84
    raw_rows = []
    total = 0
    for r in range(rows):
        row = lvl[r]
        if not row.any():
            continue
        vy = int(round(y_max - (r / float(rows - 1)) * (y_max - y_min)))
        runs = []
        c = 0
        while c < cols:
            lv = int(row[c])
            if lv == 0:
                c += 1
                continue
            s = c
            while c < cols and int(row[c]) == lv:
                c += 1
            x0 = int(round(x_min + (s / float(cols)) * (x_max - x_min)))
            x1 = int(round(x_min + (c / float(cols)) * (x_max - x_min)))
            if x1 - x0 >= 4:
                runs.append((x0, vy, x1, vy, br_map[lv]))
        if runs:
            raw_rows.append((r, runs))
            total += len(runs)

    # Keep total <= 155 runs for steady, low-flicker CRT! Prune uniformly across ALL rows (never cut bottom!)
    max_runs = 155
    if total > max_runs:
        # Step 1: drop tiny dim specks across whole screen
        pruned = []
        total = 0
        for r, runs in raw_rows:
            keep = [seg for seg in runs if not (seg[4] <= 48 and (seg[2] - seg[0]) <= 10)]
            if keep:
                pruned.append((r, keep))
                total += len(keep)
        raw_rows = pruned
    if total > max_runs and raw_rows:
        # Step 2: cap per-row runs evenly (keeping longest/brightest per row) so full height stays intact!
        per_row = max(2, max_runs // len(raw_rows))
        capped = []
        for r, runs in raw_rows:
            if len(runs) > per_row:
                runs = sorted(runs, key=lambda s: (s[4], s[2] - s[0]), reverse=True)[:per_row]
                runs.sort(key=lambda s: s[0])
            capped.append((r, runs))
        raw_rows = capped

    # Serpentine sweep: alternate L->R and R->L per scanline for minimal CRT jumps!
    segs = []
    for idx, (_r, runs) in enumerate(raw_rows):
        if idx & 1:
            for x0, y0, x1, y1, br in reversed(runs):
                segs.append((x1, y1, x0, y0, br))
        else:
            segs.extend(runs)
    return segs[:max_runs]


def _frame_to_segs(gray, preset: str = "classic", threshold: int = 65):
    """Crisp, low-jitter grayscale Canny + contour RDP vectorization (or Scanline TV) for 1982 Vectrex CRT!"""
    if preset == "scanline":
        return _frame_to_scanline_segs(gray, threshold=threshold)
    if preset == "cartoon":
        max_segs, eps, lo_m, hi_m, blur_k = 140, 2.4, 0.65, 1.65, (5, 5)
    elif preset == "high":
        max_segs, eps, lo_m, hi_m, blur_k = 205, 1.85, 0.45, 1.25, (3, 3)
    else:  # classic (default — cleanest & sharpest!)
        max_segs, eps, lo_m, hi_m, blur_k = 165, 2.2, 0.55, 1.45, (3, 3)

    blur = cv2.GaussianBlur(gray, blur_k, 0.85)
    lo = max(18, int(threshold * lo_m))
    hi = max(lo + 20, int(threshold * hi_m))
    edges = cv2.Canny(blur, lo, hi)
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    cnts = sorted(cnts, key=lambda c: cv2.arcLength(c, False), reverse=True)

    chains = []
    total_segs = 0
    for cnt in cnts[:55]:
        if len(cnt) < 4:
            continue
        is_closed = cv2.contourArea(cnt) > 25.0
        pts_in = cnt if is_closed else cnt[: max(2, len(cnt) // 2 + 1)]
        approx = cv2.approxPolyDP(pts_in, eps, is_closed)
        vpts = []
        for p in approx:
            x, y = int(p[0][0]), int(p[0][1])
            vx = max(-118, min(118, int((x / float(W - 1) - 0.5) * 224.0)))
            vy = max(-96, min(96, int((0.5 - y / float(H - 1)) * 188.0)))
            if not vpts or vpts[-1] != (vx, vy):
                vpts.append((vx, vy))
        if is_closed and len(vpts) >= 3 and vpts[-1] != vpts[0]:
            vpts.append(vpts[0])
        if len(vpts) < 2:
            continue
        need = len(vpts) - 1
        if total_segs + need > max_segs:
            vpts = vpts[: max_segs - total_segs + 1]
            if len(vpts) < 2:
                break
        inten = 114 if len(cnt) > 35 else 82
        chains.append((vpts, inten))
        total_segs += len(vpts) - 1
        if total_segs >= max_segs:
            break

    # Lightweight nearest-neighbor beam ordering across contours (cuts CRT beam jumps & flicker!)
    segs = []
    cx, cy = 0, 0
    while chains:
        best_i = 0
        best_d2 = 10**9
        best_rev = False
        for idx, (pts, _br) in enumerate(chains):
            dx0, dy0 = pts[0][0] - cx, pts[0][1] - cy
            d0 = dx0 * dx0 + dy0 * dy0
            if d0 < best_d2:
                best_d2, best_i, best_rev = d0, idx, False
            dx1, dy1 = pts[-1][0] - cx, pts[-1][1] - cy
            d1 = dx1 * dx1 + dy1 * dy1
            if d1 < best_d2:
                best_d2, best_i, best_rev = d1, idx, True
        pts, inten = chains.pop(best_i)
        if best_rev:
            pts = pts[::-1]
        for i in range(len(pts) - 1):
            segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], inten))
        cx, cy = pts[-1]
    return segs


def _pack_frame(segs, smooth: bool = True) -> bytes:
    mode = 2 if smooth else 1
    out = bytearray(struct.pack("<BBBH", 0xAA, 0x55, mode, len(segs)))
    for x0, y0, x1, y1, inten in segs:
        out.extend(struct.pack("<bbbbB", x0, y0, x1, y1, inten))
    return bytes(out)


def _resolve_url(url: str):
    """Resolve YouTube/web video URL via yt-dlp -> returns (video_url, audio_url, title)."""
    if any(url.lower().endswith(ext) for ext in (".mp4", ".webm", ".mkv", ".m3u8", ".mov")):
        return url, url, os.path.basename(url)[:28]
    ytdlp = "/usr/local/bin/yt-dlp" if os.path.isfile("/usr/local/bin/yt-dlp") else shutil.which("yt-dlp")
    if not ytdlp:
        raise RuntimeError("yt-dlp not installed on Pi")
    cmd = [
        ytdlp, "--no-playlist", "--no-warnings",
        "-f", "bv*[height<=360]+ba/b[height<=360]/b",
        "--print", "title", "--print", "urls", url,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    if r.returncode != 0 or len(lines) < 2:
        err = (r.stderr or r.stdout or "yt-dlp failed").strip().splitlines()[-1][:90]
        raise RuntimeError(err)
    title = lines[0][:34]
    urls = [ln for ln in lines[1:] if ln.startswith("http")]
    if not urls:
        raise RuntimeError("No playable stream URL returned")
    v_url = urls[0]
    a_url = urls[1] if len(urls) >= 2 else urls[0]
    return v_url, a_url, title


def _read_exact(stream, n: int) -> bytes:
    """Read exactly n bytes from a Linux pipe (avoids premature EOF on partial pipe reads!)."""
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return b""
        buf.extend(chunk)
    return bytes(buf)


def _stream_worker(my_ver: int, url: str):
    global _vproc, _aproc, _aplay
    tv_state["busy"] = True
    tv_state["playing"] = False
    tv_state["url"] = url
    tv_state["status"] = "🔎 Resolving video stream via yt-dlp..."
    try:
        if cv2 is None or np is None:
            raise RuntimeError("python3-opencv / numpy missing on Pi")
        if not shutil.which("ffmpeg"):
            raise RuntimeError("ffmpeg missing on Pi")

        v_url, a_url, title = _resolve_url(url)
        if my_ver != _ver:
            return
        tv_state["title"] = title
        tv_state["status"] = f"📺 Starting vector stream: {title}"

        vcmd = [
            "ffmpeg", "-nostdin", "-loglevel", "error", "-re",
            "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
            "-i", v_url,
            "-vf", f"scale={W}:{H},fps=14,format=gray",
            "-f", "rawvideo", "-",
        ]
        vproc = subprocess.Popen(vcmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        aproc = None
        aplay = None
        if tv_state.get("bt_audio", True) and shutil.which("aplay"):
            acmd = [
                "ffmpeg", "-nostdin", "-loglevel", "error", "-re",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
                "-i", a_url, "-vn",
                "-f", "s16le", "-ar", "22050", "-ac", "1", "-",
            ]
            aproc = subprocess.Popen(acmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
            aplay = subprocess.Popen(
                ["aplay", "-q", "-f", "S16_LE", "-r", "22050", "-c", "1"],
                stdin=aproc.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            aproc.stdout.close()

        with _lock:
            if my_ver != _ver:
                _kill_pg(vproc); _kill_pg(aproc); _kill_pg(aplay)
                return
            _vproc, _aproc, _aplay = vproc, aproc, aplay

        tv_state["busy"] = False
        tv_state["playing"] = True
        tv_state["status"] = f"🟢 LIVE on VecTV: {title}"

        f_cnt = 0
        total_frames = 0
        t_fps = time.monotonic()
        while my_ver == _ver:
            raw = _read_exact(vproc.stdout, FRAME_BYTES)
            if not raw:
                break
            gray = np.frombuffer(raw, dtype=np.uint8).reshape((H, W))
            pr = str(tv_state.get("preset", "classic"))
            segs = _frame_to_segs(gray, pr, int(tv_state.get("threshold", 65)))
            pkt = _pack_frame(segs, False if pr == "scanline" else bool(tv_state.get("smooth_curves", True)))
            _udp.sendto(pkt, ("127.0.0.1", 4242))
            tv_state["segs"] = len(segs)
            f_cnt += 1
            total_frames += 1
            now = time.monotonic()
            if now - t_fps >= 1.0:
                tv_state["fps"] = round(f_cnt / (now - t_fps), 1)
                f_cnt = 0
                t_fps = now

        if my_ver == _ver:
            if total_frames == 0:
                try:
                    verr = vproc.stderr.read().decode("utf-8", errors="ignore").strip().splitlines()[-1][:110]
                except Exception:
                    verr = "ffmpeg exited with 0 frames"
                stop_stream(f"❌ Video error: {verr}")
            else:
                stop_stream(f"✅ Finished playing: {title}")
    except Exception as e:
        if my_ver == _ver:
            stop_stream(f"❌ Stream error: {str(e)[:90]}")


def update_config(data: dict) -> dict:
    global _ver
    act = str(data.get("action", "")).strip()
    if "bt_audio" in data:
        tv_state["bt_audio"] = bool(data["bt_audio"])
    if "preset" in data and str(data["preset"]) in ("classic", "cartoon", "high", "scanline"):
        tv_state["preset"] = str(data["preset"])
    if "smooth_curves" in data:
        tv_state["smooth_curves"] = bool(data["smooth_curves"])
    if "threshold" in data:
        tv_state["threshold"] = max(25, min(160, int(data["threshold"])))
    if act == "stop":
        stop_stream("⏹ Stream stopped.")
    elif act == "play":
        url = str(data.get("url", "")).strip()
        if url:
            stop_stream("Starting new stream...")
            with _lock:
                _ver += 1
                my_ver = _ver
            threading.Thread(target=_stream_worker, args=(my_ver, url), daemon=True).start()
    return {"ok": True, "pitv": tv_state}
