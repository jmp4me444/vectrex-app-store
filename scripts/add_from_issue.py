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

    title = extract_field(body, "Title")
    if not title:
        title = re.sub(r"^\[Game Submission\]\s*", "", issue_title, flags=re.I).strip()
    author = extract_field(body, "Developer") or "Community Developer"
    category = extract_field(body, "Category") or "Native Games"
    ext = extract_field(body, "Format") or "BIN"
    url = extract_field(body, "Link")
    desc = extract_field(body, "Description") or "Community-submitted Vectrex release."

    if not title or not url or not (url.startswith("http://") or url.startswith("https://")):
        print(f"ERROR: Missing valid Title or http(s) Link. title={title!r} url={url!r}", file=sys.stderr)
        sys.exit(1)

    valid_cats = {
        "UVMC2", "Native Games", "Hacks & Patches", "Demos & Music",
        "VecFever (.v4e)", "Tools & BIOS", "PiTrex & Packs"
    }
    if category not in valid_cats:
        category = "UVMC2" if ext.upper() == "UM2" else "Native Games"

    now = datetime.datetime.utcnow()
    date_str = now.strftime("%b %d, %Y").replace(" 0", " ")
    sort_date = now.strftime("%Y-%m-%d")

    source = "GitHub" if "github.com" in url.lower() else (
        "itch.io" if "itch.io" in url.lower() else (
            "Google Drive" if "drive.google.com" in url.lower() else (
                "Facebook" if "facebook.com" in url.lower() else "Community Link"
            )
        )
    )

    new_item = {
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

    # Avoid exact duplicates by URL
    if any(it.get("url") == url for it in catalog):
        print(f"Item with URL {url} already exists in CATALOG; updating metadata.")
        catalog = [it for it in catalog if it.get("url") != url]

    catalog.insert(0, new_item)
    new_json = json.dumps(catalog, ensure_ascii=False)
    updated_html = html[:arr_start] + new_json + html[line_end:]

    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(updated_html)

    print(f"Successfully added '{title}' by {author} ({len(catalog)} total items).")


if __name__ == "__main__":
    main()
