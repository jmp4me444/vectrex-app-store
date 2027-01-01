#!/usr/bin/env python3
"""
vecpi_maker.py — PiMaker AI Vectrex Game Studio
Type any game idea in http://vecpi.local -> AI generates Python -> runs live on your 1982 Vectrex CRT in ~3s!
Includes 5 instant built-in starter games (no API key needed), safe sandbox, My Games library & 1080p HDMI mirror!
"""
import json
import math
import os
import random
import re
import subprocess
import threading
import time
import urllib.request

_BASE_DIR = "/home/jmp4me" if os.path.isdir("/home/jmp4me") else "/opt/vecpi"
_GAMES_DIR = os.path.join(_BASE_DIR, "pimaker_games")
_KEY_FILE = os.path.join(_BASE_DIR, "vecpi_maker_key.txt")
os.makedirs(_GAMES_DIR, exist_ok=True)

SFX_MAP = {"laser": 1, "boom": 2, "explosion": 2, "blip": 3, "coin": 3, "thrust": 4, "powerup": 5, "levelup": 5}

# ==================== 5 BUILT-IN INSTANT STARTER GAMES ====================
STARTER_GAMES = {
    "ASTEROIDS": '''
def init(api):
    api.s = {"x": 0.0, "y": 0.0, "vx": 0.0, "vy": 0.0, "a": 1.57, "bullets": [], "rocks": [], "score": 0, "cd": 0.0, "dead": False}
    for _ in range(5):
        ang = random.uniform(0, 6.28)
        api.s["rocks"].append([math.cos(ang)*75, math.sin(ang)*65, random.uniform(-22,22), random.uniform(-22,22), 18])

def update(api, dt, jx, jy, b1, b2, b3, b4):
    s = api.s
    if s["dead"]:
        if b1: init(api)
        return
    if abs(jx) > 20: s["a"] -= (jx / 127.0) * 4.2 * dt
    if jy > 25 or b2:
        s["vx"] += math.cos(s["a"]) * 90 * dt
        s["vy"] += math.sin(s["a"]) * 90 * dt
        if random.random() < 0.35: api.sfx("thrust")
    s["vx"] *= 0.98; s["vy"] *= 0.98
    s["x"] = ((s["x"] + s["vx"]*dt + 110) % 220) - 110
    s["y"] = ((s["y"] + s["vy"]*dt + 90) % 180) - 90
    s["cd"] = max(0.0, s["cd"] - dt)
    if b1 and s["cd"] <= 0:
        s["bullets"].append([s["x"], s["y"], math.cos(s["a"])*145, math.sin(s["a"])*145, 0.9])
        s["cd"] = 0.22
        api.sfx("laser")
    nb = []
    for b in s["bullets"]:
        b[0] += b[2]*dt; b[1] += b[3]*dt; b[4] -= dt
        if b[4] > 0 and abs(b[0]) < 115 and abs(b[1]) < 95: nb.append(b)
    s["bullets"] = nb
    nr = []
    for r in s["rocks"]:
        r[0] = ((r[0] + r[2]*dt + 110) % 220) - 110
        r[1] = ((r[1] + r[3]*dt + 90) % 180) - 90
        hit = False
        for b in s["bullets"]:
            if math.hypot(b[0]-r[0], b[1]-r[1]) < r[4] + 3:
                b[4] = 0; hit = True; s["score"] += 20; api.sfx("boom")
                if r[4] > 10:
                    nr.append([r[0], r[1], random.uniform(-34,34), random.uniform(-34,34), 9])
                    nr.append([r[0], r[1], random.uniform(-34,34), random.uniform(-34,34), 9])
                break
        if not hit:
            if math.hypot(s["x"]-r[0], s["y"]-r[1]) < r[4] + 6:
                s["dead"] = True; api.sfx("boom")
            nr.append(r)
    if not nr:
        api.sfx("powerup")
        for _ in range(5):
            ang = random.uniform(0, 6.28)
            nr.append([math.cos(ang)*82, math.sin(ang)*72, random.uniform(-28,28), random.uniform(-28,28), 18])
    s["rocks"] = nr

def draw(api):
    s = api.s
    api.hud(f"ASTEROIDS  SCORE {s['score']}", "JOY:ROT/THR B1:FIRE" if not s["dead"] else "GAME OVER - B1 RESTART")
    if not s["dead"]:
        x, y, a = s["x"], s["y"], s["a"]
        pts = [(x+math.cos(a)*10, y+math.sin(a)*10), (x+math.cos(a+2.5)*8, y+math.sin(a+2.5)*8), (x+math.cos(a-2.5)*8, y+math.sin(a-2.5)*8)]
        api.poly(pts, 125)
    for b in s["bullets"]:
        api.line(b[0], b[1], b[0]-b[2]*0.03, b[1]-b[3]*0.03, 120)
    for r in s["rocks"]:
        api.circle(r[0], r[1], r[4], 90)
''',
    "LUNAR LANDER": '''
def init(api):
    api.s = {"x": -40.0, "y": 72.0, "vx": 12.0, "vy": 0.0, "fuel": 100.0, "pad_x": 30.0, "done": "", "score": 0}

def update(api, dt, jx, jy, b1, b2, b3, b4):
    s = api.s
    if s["done"]:
        if b1: init(api)
        return
    s["vy"] -= 22.0 * dt
    if s["fuel"] > 0:
        if jy > 25 or b1:
            s["vy"] += 48.0 * dt; s["fuel"] = max(0.0, s["fuel"] - 22.0*dt)
            if random.random() < 0.4: api.sfx("thrust")
        if abs(jx) > 20:
            s["vx"] += (jx / 127.0) * 38.0 * dt; s["fuel"] = max(0.0, s["fuel"] - 10.0*dt)
    s["x"] = max(-102.0, min(102.0, s["x"] + s["vx"]*dt))
    s["y"] += s["vy"]*dt
    if s["y"] <= -64.0:
        s["y"] = -64.0
        if abs(s["x"] - s["pad_x"]) < 20 and abs(s["vy"]) < 18 and abs(s["vx"]) < 14:
            s["done"] = "SAFE LANDING!"; s["score"] = int(s["fuel"] * 10); api.sfx("powerup")
        else:
            s["done"] = "CRASHED!"; api.sfx("boom")

def draw(api):
    s = api.s
    api.hud(f"LUNAR LANDER FUEL:{int(s['fuel'])}", s["done"] + " B1:RETRY" if s["done"] else f"VY:{int(s['vy'])} B1/UP:THRUST")
    # Terrain & landing pad
    terr = [(-110,-60),(-75,-42),(-40,-68),(-10,-52),(10,-72),(50,-72),(78,-40),(110,-64)]
    api.poly(terr, 72, closed=False)
    api.line(s["pad_x"]-18, -72, s["pad_x"]+18, -72, 126)
    x, y = s["x"], s["y"]
    api.poly([(x, y+10), (x-7, y-2), (x+7, y-2)], 122)
    api.line(x-6, y-2, x-10, y-8, 100); api.line(x+6, y-2, x+10, y-8, 100)
    if not s["done"] and s["fuel"] > 0 and s["vy"] > -15:
        api.line(x-3, y-3, x, y-12-random.randint(0,6), 125)
        api.line(x+3, y-3, x, y-12-random.randint(0,6), 125)
''',
    "TRON CYCLES": '''
def init(api):
    api.s = {"px": -50, "py": 0, "pdx": 2, "pdy": 0, "pt": [(-50,0)], "ex": 50, "ey": 0, "edx": -2, "edy": 0, "et": [(50,0)], "msg": "", "acc": 0.0}

def update(api, dt, jx, jy, b1, b2, b3, b4):
    s = api.s
    if s["msg"]:
        if b1: init(api)
        return
    if abs(jx) > abs(jy) and abs(jx) > 35:
        ndx = 2 if jx > 0 else -2
        if ndx != -s["pdx"]: s["pdx"], s["pdy"] = ndx, 0
    elif abs(jy) > 35:
        ndy = 2 if jy > 0 else -2
        if ndy != -s["pdy"]: s["pdx"], s["pdy"] = 0, ndy
    s["acc"] += dt
    if s["acc"] < 0.055: return
    s["acc"] = 0.0
    occ = set(s["pt"]) | set(s["et"])
    nx, ny = s["px"] + s["pdx"]*2, s["py"] + s["pdy"]*2
    if abs(nx) > 102 or abs(ny) > 84 or (nx, ny) in occ:
        s["msg"] = "AI WINS!"; api.sfx("boom"); return
    s["px"], s["py"] = nx, ny; s["pt"].append((nx, ny))
    if len(s["pt"]) > 90: s["pt"].pop(0)
    # Smart AI steering
    best = None
    for dx, dy in ((s["edx"], s["edy"]), (0,2), (0,-2), (2,0), (-2,0)):
        if dx == -s["edx"] and dy == -s["edy"]: continue
        tx, ty = s["ex"] + dx*2, s["ey"] + dy*2
        if abs(tx) <= 100 and abs(ty) <= 82 and (tx, ty) not in occ:
            best = (dx, dy, tx, ty); break
    if not best:
        s["msg"] = "YOU WIN!"; api.sfx("powerup"); return
    s["edx"], s["edy"], s["ex"], s["ey"] = best
    s["et"].append((s["ex"], s["ey"]))
    if len(s["et"]) > 90: s["et"].pop(0)

def draw(api):
    s = api.s
    api.hud("TRON LIGHT CYCLES", s["msg"] + " B1:RETRY" if s["msg"] else "JOY:TURN  DON'T CRASH!")
    api.rect(-104, -86, 208, 172, 48)
    for i in range(0, len(s["pt"])-1, 2):
        api.line(s["pt"][i][0], s["pt"][i][1], s["pt"][min(len(s["pt"])-1,i+2)][0], s["pt"][min(len(s["pt"])-1,i+2)][1], 125)
    for i in range(0, len(s["et"])-1, 2):
        api.line(s["et"][i][0], s["et"][i][1], s["et"][min(len(s["et"])-1,i+2)][0], s["et"][min(len(s["et"])-1,i+2)][1], 80)
    api.circle(s["px"], s["py"], 4, 127)
    api.circle(s["ex"], s["ey"], 4, 95)
''',
    "BREAKOUT": '''
def init(api):
    bricks = []
    for row in range(3):
        for col in range(6):
            bricks.append([-90 + col*32, 66 - row*16, True])
    api.s = {"px": 0.0, "bx": 0.0, "by": -50.0, "vx": 56.0, "vy": 68.0, "bricks": bricks, "score": 0, "lives": 3}

def update(api, dt, jx, jy, b1, b2, b3, b4):
    s = api.s
    if s["lives"] <= 0:
        if b1: init(api)
        return
    if abs(jx) > 15: s["px"] = max(-82.0, min(82.0, s["px"] + (jx/127.0)*145*dt))
    s["bx"] += s["vx"]*dt; s["by"] += s["vy"]*dt
    if s["bx"] < -102 or s["bx"] > 102: s["vx"] = -s["vx"]; api.sfx("blip")
    if s["by"] > 84: s["vy"] = -abs(s["vy"]); api.sfx("blip")
    if s["by"] < -68 and s["by"] > -80 and abs(s["bx"] - s["px"]) < 24 and s["vy"] < 0:
        s["vy"] = abs(s["vy"]); s["vx"] = (s["bx"] - s["px"]) * 3.2; api.sfx("blip")
    if s["by"] < -90:
        s["lives"] -= 1; s["bx"], s["by"], s["vy"] = s["px"], -50.0, 68.0; api.sfx("boom")
    alive = 0
    for br in s["bricks"]:
        if not br[2]: continue
        alive += 1
        if abs(s["bx"] - (br[0]+13)) < 15 and abs(s["by"] - br[1]) < 7:
            br[2] = False; s["vy"] = -s["vy"]; s["score"] += 10; api.sfx("laser"); break
    if alive == 0:
        api.sfx("powerup"); init(api)

def draw(api):
    s = api.s
    api.hud(f"BREAKOUT SCORE:{s['score']}", f"LIVES:{s['lives']} JOY:MOVE" if s["lives"]>0 else "GAME OVER - B1 RETRY")
    api.rect(-104, -86, 208, 174, 42)
    # Curved SDK 1.6 paddle!
    px = s["px"]
    api.spline([(px-22,-74), (px-10,-70), (px+10,-70), (px+22,-74)], 126)
    api.circle(s["bx"], s["by"], 4, 125)
    for br in s["bricks"]:
        if br[2]: api.rect(br[0], br[1]-5, 26, 10, 92)
''',
    "SNAKE": '''
def init(api):
    api.s = {"body": [(0,0),(-10,0),(-20,0)], "dx": 10, "dy": 0, "food": (40,20), "acc": 0.0, "score": 0, "dead": False}

def update(api, dt, jx, jy, b1, b2, b3, b4):
    s = api.s
    if s["dead"]:
        if b1: init(api)
        return
    if abs(jx) > abs(jy) and abs(jx) > 35:
        ndx = 10 if jx > 0 else -10
        if ndx != -s["dx"]: s["dx"], s["dy"] = ndx, 0
    elif abs(jy) > 35:
        ndy = 10 if jy > 0 else -10
        if ndy != -s["dy"]: s["dx"], s["dy"] = 0, ndy
    s["acc"] += dt
    if s["acc"] < 0.13: return
    s["acc"] = 0.0
    hx = ((s["body"][0][0] + s["dx"] + 100) % 200) - 100
    hy = ((s["body"][0][1] + s["dy"] + 80) % 160) - 80
    if (hx, hy) in s["body"]:
        s["dead"] = True; api.sfx("boom"); return
    s["body"].insert(0, (hx, hy))
    if math.hypot(hx - s["food"][0], hy - s["food"][1]) < 12:
        s["score"] += 10; api.sfx("blip")
        s["food"] = (random.randrange(-90, 91, 10), random.randrange(-70, 71, 10))
    else:
        s["body"].pop()

def draw(api):
    s = api.s
    api.hud(f"VECTOR SNAKE SCORE:{s['score']}", "GAME OVER - B1 RETRY" if s["dead"] else "JOY:STEER  WRAP WALLS")
    api.rect(-104, -84, 208, 168, 45)
    api.circle(s["food"][0], s["food"][1], 5, 126)
    for i, (x, y) in enumerate(s["body"]):
        api.rect(x-4, y-4, 8, 8, 125 if i==0 else 86)
''',
}


class VectrexGameAPI:
    def __init__(self):
        self.s = {}
        self.segs = []
        self.cirs = []
        self.splines = []
        self.txts = []
        self.sfx_q = []
        self.top = "PIMAKER"
        self.bot = "JOY + B1..B4"

    def begin_frame(self):
        self.segs.clear()
        self.cirs.clear()
        self.splines.clear()
        self.txts.clear()
        self.sfx_q.clear()

    def line(self, x0, y0, x1, y1, br=100):
        if len(self.segs) < 210:
            self.segs.append((int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1)), int(max(20, min(127, br)))))

    def rect(self, x, y, w, h, br=100):
        self.line(x, y, x + w, y, br)
        self.line(x + w, y, x + w, y + h, br)
        self.line(x + w, y + h, x, y + h, br)
        self.line(x, y + h, x, y, br)

    def circle(self, cx, cy, r, br=100):
        if len(self.cirs) < 12 and r >= 2:
            self.cirs.append((int(round(cx)), int(round(cy)), int(max(2, min(88, round(r)))), int(max(20, min(127, br)))))

    def poly(self, pts, br=100, closed=True):
        n = len(pts)
        if n < 2:
            return
        for i in range(n - 1):
            self.line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], br)
        if closed and n >= 3:
            self.line(pts[-1][0], pts[-1][1], pts[0][0], pts[0][1], br)

    def spline(self, pts, br=100):
        if len(self.splines) < 10 and len(pts) >= 3:
            clean = [(int(round(p[0])), int(round(p[1]))) for p in pts[:20]]
            self.splines.append((int(max(20, min(127, br))), clean))

    def text(self, x, y, txt):
        if len(self.txts) < 6:
            self.txts.append((int(round(x)), int(round(y)), str(txt).upper()[:17]))

    def hud(self, top="", bot=""):
        if top:
            self.top = str(top).upper()[:25]
        if bot:
            self.bot = str(bot).upper()[:25]

    def sfx(self, name):
        sid = SFX_MAP.get(str(name).lower(), 3)
        if len(self.sfx_q) < 2:
            self.sfx_q.append(sid)


maker_state = {
    "active": False,
    "busy": False,
    "build_started": 0.0,
    "build_sec": 0.0,
    "last_build_sec": 0.0,
    "build_ok": False,
    "game_name": "ASTEROIDS",
    "status": "Ready! Pick a starter game or type any game idea to generate live.",
    "has_key": False,
    "provider": "none",
    "starters": list(STARTER_GAMES.keys()),
    "saved": [],
}

_serial_write = None
_last_hb = 0.0
_vec_in = {"jx": 0, "jy": 0, "b1": 0, "b2": 0, "b3": 0, "b4": 0}
_game_lock = threading.Lock()
_api = VectrexGameAPI()
_game_ns = {}
_current_code = ""
_frame_lock = threading.Lock()
_last_frame = {"segs": [], "pins": [], "top": "PIMAKER", "bot": "", "ts": 0.0}

_SAFE_BUILTINS = {
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict, "enumerate": enumerate,
    "float": float, "int": int, "len": len, "list": list, "max": max, "min": min,
    "range": range, "round": round, "set": set, "sorted": sorted, "str": str,
    "sum": sum, "tuple": tuple, "zip": zip,
}


def _load_key() -> str:
    try:
        k = open(_KEY_FILE, "r", encoding="utf-8").read().strip()
        maker_state["has_key"] = bool(k)
        if k.startswith("AIza"):
            maker_state["provider"] = "Gemini"
        elif k.startswith("sk-or-"):
            maker_state["provider"] = "OpenRouter"
        elif k.startswith("gsk_"):
            maker_state["provider"] = "Groq"
        elif k.startswith("sk-"):
            maker_state["provider"] = "OpenAI"
        elif k:
            maker_state["provider"] = "Custom"
        else:
            maker_state["provider"] = "none"
        return k
    except Exception:
        maker_state["has_key"] = False
        maker_state["provider"] = "none"
        return ""


def _list_saved():
    try:
        names = sorted(f[:-3] for f in os.listdir(_GAMES_DIR) if f.endswith(".py"))
        maker_state["saved"] = names
    except Exception:
        maker_state["saved"] = []


def _compile_and_load(name: str, code: str) -> str:
    """Safely compile, dry-run test, and hot-swap a Python game onto the Vectrex!"""
    global _game_ns, _current_code
    ns = {"__builtins__": _SAFE_BUILTINS, "math": math, "random": random}
    exec(compile(code, f"<pimaker:{name}>", "exec"), ns, ns)
    for fn in ("init", "update", "draw"):
        if fn not in ns or not callable(ns[fn]):
            raise ValueError(f"Generated game missing required function: {fn}()")
    # Dry-run test on a fresh API before swapping live!
    test_api = VectrexGameAPI()
    ns["init"](test_api)
    ns["update"](test_api, 0.05, 0, 0, 0, 0, 0, 0)
    test_api.begin_frame()
    ns["draw"](test_api)
    with _game_lock:
        _game_ns = ns
        _current_code = code
        _api.s = {}
        _game_ns["init"](_api)
    maker_state["game_name"] = name.upper()[:22]
    maker_state["status"] = f"🟢 LIVE on Vectrex: {maker_state['game_name']}!"
    return ""


_SYSTEM_PROMPT = """You write tiny, super-fun arcade games in Python for a 1982 Vectrex vector CRT (coordinates X: -105..105, Y: -85..85).
Return ONLY valid Python code (no explanations) defining EXACTLY 3 functions:
  def init(api): ...
  def update(api, dt, jx, jy, b1, b2, b3, b4): ...
  def draw(api): ...

Rules:
- Store all game state in `api.s` (a dict). `math` and `random` are already imported (do NOT write import statements).
- `dt` is seconds (~0.055), `jx`/`jy` are -127..127 (deadzone ~20), `b1`..`b4` are 0 or 1.
- Drawing API:
    api.line(x0, y0, x1, y1, br=100)
    api.rect(x, y, w, h, br=100)
    api.circle(cx, cy, r, br=100)
    api.poly(pts, br=100, closed=True)   # pts = [(x,y), ...]
    api.spline(pts, br=100)              # smooth curved line, 3..16 pts
    api.text(x, y, "LABEL")              # max 6 short labels
    api.hud("TOP TITLE", "BOTTOM HELP")  # always set concise HUD
    api.sfx("laser"|"boom"|"blip"|"thrust"|"powerup")
- Keep total segments under 140 per frame so the 1982 CRT stays crisp and flicker-free!
- Always include a score, collision/gameplay loop, and B1 restart on Game Over."""


_gen_ver = 0
_gen_proc = None


def _http_post_json(url: str, payload: dict, headers: dict, max_sec: int = 35) -> dict:
    """Wall-clock bounded HTTP POST via curl --max-time so keep-alive spaces can NEVER hang the build!"""
    global _gen_proc
    cmd = ["curl", "-sS", "--max-time", str(max_sec), "-w", "\n%{http_code}", "-X", "POST", url]
    for k, v in headers.items():
        cmd += ["-H", f"{k}: {v}"]
    cmd += ["--data-binary", "@-"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    _gen_proc = p
    try:
        out, err = p.communicate(input=json.dumps(payload).encode("utf-8"), timeout=max_sec + 3)
    except subprocess.TimeoutExpired:
        p.kill()
        p.communicate()
        raise TimeoutError(f"AI timed out after {max_sec}s — tap Generate again (free router can be busy)")
    finally:
        if _gen_proc is p:
            _gen_proc = None
    if p.returncode != 0:
        msg = err.decode("utf-8", errors="ignore").strip()
        if p.returncode == 28:
            raise TimeoutError(f"AI timed out after {max_sec}s — tap Generate again!")
        raise RuntimeError(msg or f"HTTP failed (curl rc={p.returncode})")
    txt = out.decode("utf-8", errors="ignore")
    body, _, code_s = txt.rpartition("\n")
    code = int(code_s.strip()) if code_s.strip().isdigit() else 0
    if code >= 400 or code == 0:
        raise RuntimeError(f"HTTP {code}: {body.strip()[:100]}")
    return json.loads(body.strip())


def _call_llm(api_key: str, user_prompt: str) -> str:
    if api_key.startswith("AIza"):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.4, "maxOutputTokens": 2048},
        }
        d = _http_post_json(url, payload, {"Content-Type": "application/json"}, max_sec=35)
        return d["candidates"][0]["content"]["parts"][0]["text"]
    elif api_key.startswith("sk-or-"):
        url = "https://openrouter.ai/api/v1/chat/completions"
        models = ("openrouter/free", "openrouter/free", "openrouter/auto")
    elif api_key.startswith("gsk_"):
        url = "https://api.groq.com/openai/v1/chat/completions"
        models = ("llama-3.3-70b-versatile",)
    else:
        url = "https://api.openai.com/v1/chat/completions"
        models = ("gpt-4o-mini",)
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    if api_key.startswith("sk-or-"):
        headers["HTTP-Referer"] = "https://jmp4me444.github.io/vectrex-app-store/"
        headers["X-Title"] = "PiMaker Vectrex Game Studio"
    last_err = None
    for model in models:
        payload = {
            "model": model,
            "temperature": 0.4,
            "max_tokens": 3500,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            d = _http_post_json(url, payload, headers, max_sec=35)
            msg = ((d.get("choices") or [{}])[0]).get("message") or {}
            content = (msg.get("content") or "").strip()
            if not content:
                raise RuntimeError(f"{model} returned empty content")
            return content
        except Exception as e:
            last_err = e
    raise last_err


def _extract_code(text: str) -> str:
    text = text or ""
    m = re.search(r"```(?:python)?\s*(.*?)```", text, re.S)
    code = m.group(1) if m else text
    # Strip accidental import statements (math & random are pre-injected in sandbox)
    lines = [ln for ln in code.splitlines() if not re.match(r"^\s*(import|from)\s+", ln)]
    return "\n".join(lines).strip()


def _generate_worker(prompt: str, tweak: bool, my_ver: int):
    maker_state["busy"] = True
    maker_state["build_ok"] = False
    t_start = time.monotonic()
    maker_state["build_started"] = t_start
    maker_state["build_sec"] = 0.0
    try:
        key = _load_key()
        if not key:
            maker_state["status"] = "⚠️ Enter an OpenRouter, Gemini, Groq, or OpenAI API key first!"
            return
        maker_state["status"] = f"Step 1/3: Contacting {maker_state['provider']} AI (max 35s)..."
        full_prompt = (
            f"Modify this existing Vectrex game based on the user's request:\nREQUEST: {prompt}\n\nCURRENT CODE:\n{_current_code}"
            if (tweak and _current_code)
            else f"Create a brand-new Vectrex game:\n{prompt}"
        )
        raw = _call_llm(key, full_prompt)
        if my_ver != _gen_ver:
            return
        maker_state["status"] = "Step 2/3: Testing & loading game onto Vectrex..."
        code = _extract_code(raw)
        title = re.sub(r"[^A-Za-z0-9 ]+", "", prompt).strip()[:18] or "AI GAME"
        try:
            _compile_and_load(title, code)
        except Exception as e1:
            if my_ver != _gen_ver:
                return
            maker_state["status"] = f"Step 2/3: Auto-fixing code ({str(e1)[:36]})..."
            fix_raw = _call_llm(key, f"Fix this error in the Vectrex game code: {e1}\n\nCODE:\n{code}")
            if my_ver != _gen_ver:
                return
            _compile_and_load(title, _extract_code(fix_raw))
        elapsed = round(time.monotonic() - t_start, 1)
        maker_state["last_build_sec"] = elapsed
        maker_state["build_sec"] = elapsed
        maker_state["build_ok"] = True
        maker_state["status"] = f"✅ Step 3/3: BUILT & LIVE ON VECTREX: {maker_state['game_name']} ({elapsed}s)!"
    except Exception as e:
        if my_ver != _gen_ver:
            return
        maker_state["build_sec"] = round(time.monotonic() - t_start, 1)
        maker_state["build_ok"] = False
        maker_state["status"] = f"❌ Build failed ({maker_state['build_sec']}s): {str(e)[:85]}"
    finally:
        if my_ver == _gen_ver:
            maker_state["busy"] = False


def get_mirror_frame() -> dict:
    with _frame_lock:
        return {
            "active": maker_state["active"],
            "mode": "PIMAKER",
            "station": maker_state["game_name"],
            "segs": list(_last_frame["segs"]),
            "pins": list(_last_frame["pins"]),
            "top": _last_frame["top"],
            "bot": _last_frame["bot"],
        }


def _step_and_stream(dt: float):
    with _game_lock:
        if "update" not in _game_ns or "draw" not in _game_ns:
            return
        try:
            _game_ns["update"](
                _api, dt,
                _vec_in["jx"], _vec_in["jy"],
                _vec_in["b1"], _vec_in["b2"], _vec_in["b3"], _vec_in["b4"],
            )
            _api.begin_frame()
            _game_ns["draw"](_api)
        except Exception as e:
            maker_state["status"] = f"⚠️ Runtime error: {str(e)[:70]}"
            return
        segs = list(_api.segs)
        cirs = list(_api.cirs)
        splines = list(_api.splines)
        txts = list(_api.txts)
        sfx_q = list(_api.sfx_q)
        top = _api.top
        bot = _api.bot

    # Build mirror frame for 1080p HDMI TV & /mirror
    mirror_segs = list(segs)
    for cx, cy_, rad, inten in cirs:
        for i in range(16):
            a0, a1 = (i / 16.0) * 6.283185, ((i + 1) / 16.0) * 6.283185
            mirror_segs.append((int(round(cx + rad * math.cos(a0))), int(round(cy_ + rad * math.sin(a0))),
                                int(round(cx + rad * math.cos(a1))), int(round(cy_ + rad * math.sin(a1))), inten))
    for inten, pts in splines:
        for i in range(len(pts) - 1):
            mirror_segs.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1], inten))
    with _frame_lock:
        _last_frame["segs"] = mirror_segs
        _last_frame["pins"] = [(x, y, t) for x, y, t in txts]
        _last_frame["top"] = top[:25]
        _last_frame["bot"] = bot[:25]
        _last_frame["ts"] = time.monotonic()

    # Stream compact frame to pimaker.um2
    out = ["PM_CLR\n"]
    for sid in sfx_q[:2]:
        out.append(f"PM_SFX {sid}\n")
    for cx, cy_, rad, inten in cirs[:12]:
        out.append(f"PM_CIR {cx} {cy_} {rad} {inten}\n")
    for inten, pts in splines[:8]:
        hx = "".join(f"{max(-116, min(116, px)) & 0xFF:02X}{max(-96, min(100, py)) & 0xFF:02X}" for px, py in pts[:18])
        out.append(f"PMS {int(inten) & 0xFF:02X}{hx}\n")
    if segs:
        chunk = []
        for x0, y0, x1, y1, inten in segs[:140]:
            chunk.append(f"{max(-116, min(116, x0)) & 0xFF:02X}{max(-96, min(100, y0)) & 0xFF:02X}{max(-116, min(116, x1)) & 0xFF:02X}{max(-96, min(100, y1)) & 0xFF:02X}{int(inten) & 0xFF:02X}")
            if len(chunk) == 11:
                out.append("PMB " + "".join(chunk) + "\n")
                chunk.clear()
        if chunk:
            out.append("PMB " + "".join(chunk) + "\n")
    for tx, ty, lb in txts[:6]:
        out.append(f"PM_TXT {tx} {ty} {lb}\n")
    out.append(f"PM_TOP {top[:25]}\n")
    out.append(f"PM_BOT {bot[:25]}\n")
    out.append("PM_END\n")
    if _serial_write:
        _serial_write("".join(out))


def _worker():
    last_t = time.monotonic()
    while True:
        now = time.monotonic()
        if maker_state["busy"] and maker_state["build_started"] > 0:
            maker_state["build_sec"] = round(now - maker_state["build_started"], 1)
        if now - _last_hb < 1.5:
            maker_state["active"] = True
            dt = max(0.015, min(0.10, now - last_t))
            last_t = now
            _step_and_stream(dt)
            time.sleep(0.055)  # ~18 fps crisp vector arcade loop!
        else:
            maker_state["active"] = False
            last_t = now
            time.sleep(0.3)


def handle_vectrex_line(line: str) -> bool:
    global _last_hb
    if line.startswith("PM_IN "):
        _last_hb = time.monotonic()
        parts = line.split()
        if len(parts) >= 7:
            _vec_in["jx"] = int(parts[1])
            _vec_in["jy"] = int(parts[2])
            _vec_in["b1"] = int(parts[3])
            _vec_in["b2"] = int(parts[4])
            _vec_in["b3"] = int(parts[5])
            _vec_in["b4"] = int(parts[6])
        return True
    return False


def update_config(data: dict) -> dict:
    act = str(data.get("action", "")).strip()
    if act == "save_key":
        k = str(data.get("api_key", "")).strip()
        with open(_KEY_FILE, "w", encoding="utf-8") as f:
            f.write(k)
        _load_key()
        maker_state["status"] = f"🔑 Saved {maker_state['provider']} API key on Pi!" if k else "API key cleared."
    elif act == "load_starter":
        nm = str(data.get("name", "ASTEROIDS")).upper()
        if nm in STARTER_GAMES:
            _compile_and_load(nm, STARTER_GAMES[nm])
    elif act == "cancel":
        global _gen_ver
        _gen_ver += 1
        if _gen_proc is not None:
            try:
                _gen_proc.kill()
            except Exception:
                pass
        maker_state["busy"] = False
        maker_state["status"] = "⏹ Build cancelled."
    elif act == "generate" and not maker_state["busy"]:
        prompt = str(data.get("prompt", "")).strip()
        if prompt:
            _gen_ver += 1
            threading.Thread(target=_generate_worker, args=(prompt, False, _gen_ver), daemon=True).start()
    elif act == "tweak" and not maker_state["busy"]:
        prompt = str(data.get("prompt", "")).strip()
        if prompt:
            _gen_ver += 1
            threading.Thread(target=_generate_worker, args=(prompt, True, _gen_ver), daemon=True).start()
    elif act == "save_game":
        nm = re.sub(r"[^A-Za-z0-9_-]+", "_", str(data.get("name") or maker_state["game_name"]).strip())[:24] or "MY_GAME"
        if _current_code:
            with open(os.path.join(_GAMES_DIR, f"{nm}.py"), "w", encoding="utf-8") as f:
                f.write(_current_code)
            _list_saved()
            maker_state["status"] = f"💾 Saved '{nm}' to My Games library!"
    elif act == "load_saved":
        nm = re.sub(r"[^A-Za-z0-9_-]+", "", str(data.get("name", "")))
        p = os.path.join(_GAMES_DIR, f"{nm}.py")
        if os.path.isfile(p):
            _compile_and_load(nm, open(p, "r", encoding="utf-8").read())
    elif act == "delete_saved":
        nm = re.sub(r"[^A-Za-z0-9_-]+", "", str(data.get("name", "")))
        p = os.path.join(_GAMES_DIR, f"{nm}.py")
        if os.path.isfile(p):
            os.remove(p)
            _list_saved()
            maker_state["status"] = f"Deleted '{nm}'."
    return {"ok": True, "maker": maker_state}


def start(serial_write_fn):
    global _serial_write
    _serial_write = serial_write_fn
    _load_key()
    _list_saved()
    _compile_and_load("ASTEROIDS", STARTER_GAMES["ASTEROIDS"])
    threading.Thread(target=_worker, daemon=True).start()
