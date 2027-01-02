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
FRAME_BYTES = W * H

tv_state = {
    "playing": False,
    "busy": False,
    "url": "",
    "title": "",
    "status": "Launch vectv_wifi.um2 on Vectrex, paste any YouTube URL & tap Stream!",
    "bt_audio": True,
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


def _frame_to_segs(gray, threshold: int, max_segs: int = 165):
    """Fast Pi-optimized Canny + contour RDP vectorization for crisp SDK v1.6.0 curves."""
    blur = cv2.GaussianBlur(gray, (3, 3), 0.8)
    lo = max(18, int(threshold * 0.55))
    hi = max(lo + 20, int(threshold * 1.45))
    edges = cv2.Canny(blur, lo, hi)
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    cnts = sorted(cnts, key=lambda c: cv2.arcLength(c, False), reverse=True)

    segs = []
    for cnt in cnts[:55]:
        if len(cnt) < 4:
            continue
        is_closed = cv2.contourArea(cnt) > 25.0
        pts_in = cnt if is_closed else cnt[: max(2, len(cnt) // 2 + 1)]
        approx = cv2.approxPolyDP(pts_in, 2.2, is_closed)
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
        inten = 112 if len(cnt) > 35 else 82
        for i in range(len(vpts) - 1):
            segs.append((vpts[i][0], vpts[i][1], vpts[i + 1][0], vpts[i + 1][1], inten))
            if len(segs) >= max_segs:
                return segs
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
        vproc = subprocess.Popen(vcmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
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
        t_fps = time.monotonic()
        while my_ver == _ver:
            raw = vproc.stdout.read(FRAME_BYTES)
            if not raw or len(raw) < FRAME_BYTES:
                break
            gray = np.frombuffer(raw, dtype=np.uint8).reshape((H, W))
            segs = _frame_to_segs(gray, int(tv_state.get("threshold", 65)), max_segs=165)
            pkt = _pack_frame(segs, bool(tv_state.get("smooth_curves", True)))
            _udp.sendto(pkt, ("127.0.0.1", 4242))
            tv_state["segs"] = len(segs)
            f_cnt += 1
            now = time.monotonic()
            if now - t_fps >= 1.0:
                tv_state["fps"] = round(f_cnt / (now - t_fps), 1)
                f_cnt = 0
                t_fps = now

        if my_ver == _ver:
            stop_stream(f"✅ Finished playing: {title}")
    except Exception as e:
        if my_ver == _ver:
            stop_stream(f"❌ Stream error: {str(e)[:90]}")


def update_config(data: dict) -> dict:
    global _ver
    act = str(data.get("action", "")).strip()
    if "bt_audio" in data:
        tv_state["bt_audio"] = bool(data["bt_audio"])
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
