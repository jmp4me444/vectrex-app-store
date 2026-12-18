"""
Parses an approved Vectrex App Store GitHub Issue and inserts the new game
into index.html's CATALOG JSON array cleanly and safely.
"""
import datetime
import json
import os
import re
import sys

INDEX_PATH = "index.html"


def extract_field(body, label):
    m = re.search(rf"-\s*\*\*{re.escape(label)}:\*\*\s*(.+)", body)
    return m.group(1).strip() if m else ""


def main():
    body = os.environ.get("ISSUE_BODY", "")
    issue_title = os.environ.get("ISSUE_TITLE", "")

    existing_app_id = extract_field(body, "App ID")
    title = extract_field(body, "Title")
    if not title:
        title = re.sub(r"^\[Game (?:Submission|Update)\]\s*", "", issue_title, flags=re.I).strip()
    author = extract_field(body, "Developer") or "Community Developer"
    category = extract_field(body, "Category") or "Native Games"
    ext = extract_field(body, "Format") or "BIN"
    url = extract_field(body, "Link")
    desc = extract_field(body, "Description") or "Community-submitted Vectrex release."
    screenshot = extract_field(body, "Screenshot")
    if not screenshot:
        # Also support pasted GitHub/Markdown images ![alt](https://...)
        m_img = re.search(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", body)
        if m_img:
            screenshot = m_img.group(1).strip()

    if not title or not url or not (url.startswith("http://") or url.startswith("https://")):
        print(f"ERROR: Missing valid Title or http(s) Link. title={title!r} url={url!r}", file=sys.stderr)
        sys.exit(1)

    # Convert Google Drive /view links to iOS-safe direct download URLs automatically
    m_gd = re.search(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", url)
    if m_gd:
        url = f"https://drive.usercontent.google.com/download?id={m_gd.group(1)}&export=download&confirm=t"

    valid_cats = {
        "UVMC2", "Native Games", "Hacks & Patches", "Demos & Music",
        "VecFever (.v4e)", "Tools & BIOS", "PiTrex & Packs"
    }
    if category == "Vectrex Studio Games":
        category = "UVMC2"
    elif category not in valid_cats:
        category = "UVMC2" if ext.upper() == "UM2" else "Native Games"

    now = datetime.datetime.utcnow()
    date_str = now.strftime("%b %d, %Y").replace(" 0", " ")
    sort_date = now.strftime("%Y-%m-%d")

    source = "Vectrex Studio" if "vectrexstudio.com" in url.lower() else (
        "GitHub" if "github.com" in url.lower() else (
            "itch.io" if "itch.io" in url.lower() else (
                "Google Drive" if "google.com" in url.lower() else (
                    "Facebook" if "facebook.com" in url.lower() else "Community Link"
                )
            )
        )
    )

    app_id = re.sub(r"[^a-z0-9]+", "-", (title + "-" + author).lower()).strip("-")[:96] or f"sub-{int(now.timestamp())}"

    new_item = {
        "id": app_id,
        "title": title[:56] + ("..." if len(title) > 56 else ""),
        "filename": f"{title} ({ext})",
        "ext": ext.upper()[:10],
        "category": category,
        "author": author,
        "date_str": date_str,
        "sort_date": sort_date,
        "url": url,
        "source": source,
        "featured": True,
        "desc": desc,
    }
    if screenshot and (screenshot.startswith("http://") or screenshot.startswith("https://")):
        new_item["img"] = screenshot

    with open(INDEX_PATH, "r", encoding="utf-8") as f:
        html = f.read()

    marker = "const CATALOG = "
    start = html.find(marker)
    if start == -1:
        print("ERROR: Could not find 'const CATALOG = ' in index.html", file=sys.stderr)
        sys.exit(1)

    arr_start = start + len(marker)
    line_end = html.find(";\n", arr_start)
    if line_end == -1:
        print("ERROR: Could not find end of CATALOG JSON line in index.html", file=sys.stderr)
        sys.exit(1)

    catalog = json.loads(html[arr_start:line_end])

    # In-place update when an author submits a [Game Update] with matching App ID
    updated_existing = False
    if existing_app_id:
        for it in catalog:
            if it.get("id") == existing_app_id:
                it["title"] = new_item["title"]
                it["author"] = new_item["author"]
                it["category"] = new_item["category"]
                it["ext"] = new_item["ext"]
                it["url"] = new_item["url"]
                it["desc"] = new_item["desc"]
                if "img" in new_item:
                    it["img"] = new_item["img"]
                updated_existing = True
                print(f"Updated existing listing '{existing_app_id}' in place (preserved ratings & metadata).")
                break

    if not updated_existing:
        # Avoid exact duplicates by URL
        if any(it.get("url") == url for it in catalog):
            print(f"Item with URL {url} already exists in CATALOG; updating metadata.")
            catalog = [it for it in catalog if it.get("url") != url]
        catalog.insert(0, new_item)
        print(f"Successfully added '{title}' by {author} ({len(catalog)} total items).")

    new_json = json.dumps(catalog, ensure_ascii=False)
    updated_html = html[:arr_start] + new_json + html[line_end:]

    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(updated_html)


if __name__ == "__main__":
    main()
