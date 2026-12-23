"""
scripts/check_upstream_updates.py — Cloud-ready Third-Party Update Checker for Vectrex App Store

Runs inside GitHub Actions (even when your PC is off!):
  1. Reads CATALOG from index.html
  2. Checks GitHub releases/commits, HTTP HEAD (ETag/Last-Modified/Content-Length), and Vectrex Studio
  3. Compares against upstream_versions.json
  4. If any third-party updates are detected, stamps app_ver, updated_ts, and updated_str
     straight into index.html's CATALOG JSON so visitors immediately see the green "UPDATE" button!
"""
import concurrent.futures
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urlparse

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML_PATH = os.path.join(REPO_DIR, "index.html")
STATE_PATH = os.path.join(REPO_DIR, "upstream_versions.json")
UA = "VectrexAppStore-UpdateChecker/1.0 (+https://jmp4me444.github.io/vectrex-app-store/)"

SKIP_HOSTS = {
    "www.facebook.com",
    "facebook.com",
    "m.facebook.com",
    "docs.google.com",
    "jmp4me444.github.io",
}


def load_html_and_catalog():
    with open(HTML_PATH, "r", encoding="utf-8") as f:
        html = f.read()
    m = re.search(r"(const CATALOG = )(\[.*?\])(;)", html, re.S)
    if not m:
        raise RuntimeError("Could not find CATALOG JSON in index.html")
    return html, m, json.loads(m.group(2))


def check_github(url):
    m = re.match(r"https?://github\.com/([^/]+)/([^/?#]+)", url, re.I)
    if not m:
        return None
    owner, repo = m.group(1), m.group(2).removesuffix(".git")
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for api_url, kind in (
        (f"https://api.github.com/repos/{owner}/{repo}/releases/latest", "release"),
        (f"https://api.github.com/repos/{owner}/{repo}/commits?per_page=1", "commit"),
    ):
        try:
            req = urllib.request.Request(api_url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8"))
            if kind == "release" and isinstance(d, dict) and d.get("tag_name"):
                return {
                    "kind": "github_release",
                    "fp": f"{d.get('tag_name')}|{d.get('published_at','')}",
                    "label": d.get("tag_name"),
                }
            if kind == "commit" and isinstance(d, list) and d:
                sha = (d[0].get("sha") or "")[:10]
                dt = ((d[0].get("commit") or {}).get("committer") or {}).get("date", "")
                if sha:
                    return {"kind": "github_commit", "fp": f"{sha}|{dt}", "label": sha}
        except Exception:
            continue
    return None


def check_http_head(url):
    headers = {"User-Agent": UA}
    for method in ("HEAD", "GET"):
        try:
            h = dict(headers)
            if method == "GET":
                h["Range"] = "bytes=0-0"
            req = urllib.request.Request(url, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=8) as r:
                etag = (r.headers.get("ETag") or "").strip('"')
                lm = (r.headers.get("Last-Modified") or "").strip()
                cl = (r.headers.get("Content-Length") or "").strip()
                cr = (r.headers.get("Content-Range") or "").strip()
                if cr and "/" in cr:
                    cl = cr.split("/")[-1].strip()
                if etag or lm or cl:
                    fp = f"e={etag}|m={lm}|l={cl}"
                    return {"kind": "http_head", "fp": fp, "label": lm or (f"{cl}B" if cl else etag[:12])}
                return None
        except urllib.error.HTTPError as e:
            if e.code == 405 and method == "HEAD":
                continue
            return None
        except Exception:
            return None
    return None


def check_vectrex_studio():
    out = {}
    try:
        req = urllib.request.Request("https://www.vectrexstudio.com/games", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=12) as r:
            html = r.read().decode("utf-8", errors="ignore")
        for m in re.finditer(r'\\"slug\\":\\"([^\\"]+)\\".*?\\"title\\":\\"([^\\"]+)\\"', html):
            out[m.group(1)] = m.group(2)
    except Exception:
        pass
    return out


def check_item(item):
    url = item.get("dl_url") or item.get("url") or ""
    if not url.startswith("http"):
        return item["id"], None
    host = urlparse(url).netloc.lower()
    if host in SKIP_HOSTS:
        return item["id"], None
    if host == "github.com":
        res = check_github(url)
        if res:
            return item["id"], res
    return item["id"], check_http_head(url)


def main():
    html, match, catalog = load_html_and_catalog()
    prev = {}
    if os.path.isfile(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                prev = json.load(f)
        except Exception:
            prev = {}

    prev_apps = prev.get("apps") or {}
    checkable = [
        it for it in catalog
        if (it.get("dl_url") or it.get("url") or "").startswith("http")
        and urlparse(it.get("dl_url") or it.get("url")).netloc.lower() not in SKIP_HOSTS
    ]

    print(f"Scanning {len(checkable)} external third-party links...")
    t0 = time.time()
    new_apps = dict(prev_apps)
    ok_count = 0
    updated_ids = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(check_item, it): it for it in checkable}
        for fut in concurrent.futures.as_completed(futs):
            it = futs[fut]
            app_id, res = fut.result()
            if not res:
                continue
            ok_count += 1
            old = prev_apps.get(app_id)
            now_ts = int(time.time())
            now_str = datetime.now(timezone.utc).strftime("%b %d, %Y")
            if old and old.get("fp") != res["fp"]:
                entry = {
                    "title": it["title"],
                    "fp": res["fp"],
                    "label": res["label"],
                    "kind": res["kind"],
                    "updated_ts": now_ts,
                    "updated_str": now_str,
                    "app_ver": f"up-{now_ts}",
                }
                new_apps[app_id] = entry
                updated_ids[app_id] = entry
                print(f"  [UPDATE] {it['title']}: {old.get('label','')} -> {res.get('label','')}")
            elif not old:
                new_apps[app_id] = {
                    "title": it["title"],
                    "fp": res["fp"],
                    "label": res["label"],
                    "kind": res["kind"],
                }

    vs_now = check_vectrex_studio()
    vs_prev = prev.get("vectrex_studio") or {}
    vs_new = [f"{title} ({slug})" for slug, title in vs_now.items() if slug not in vs_prev] if vs_prev else []

    if updated_ids:
        for it in catalog:
            if it["id"] in updated_ids:
                u = updated_ids[it["id"]]
                it["app_ver"] = u["app_ver"]
                it["updated_ts"] = u["updated_ts"]
                it["updated_str"] = u["updated_str"]
        new_json = json.dumps(catalog, ensure_ascii=False)
        new_html = html[:match.start(2)] + new_json + html[match.end(2):]
        with open(HTML_PATH, "w", encoding="utf-8") as f:
            f.write(new_html)
        print(f"Patched index.html with {len(updated_ids)} updated third-party app(s).")

    # Only rewrite upstream_versions.json if fingerprints or Vectrex Studio catalog changed
    if updated_ids or vs_new or not os.path.isfile(STATE_PATH) or len(new_apps) != len(prev_apps):
        state = {
            "last_scan_ts": int(time.time()),
            "last_scan_str": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "monitored_count": len(new_apps),
            "apps": new_apps,
            "vectrex_studio": vs_now or vs_prev,
        }
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)

    print(f"Done in {time.time() - t0:.1f}s — monitored {ok_count}/{len(checkable)} external links + {len(vs_now)} Vectrex Studio games.")
    if vs_new:
        print("New Vectrex Studio games detected:", ", ".join(vs_new))


if __name__ == "__main__":
    main()
