"""Seed board photos from Wikimedia Commons.

Each entry in SEEDS is (board_dir_or_dirs, commons_filename, label). The
filename is the same string Commons uses in `File:<NAME>` URLs.

For each seed we:
  1. Resolve the original-resolution URL via the Commons API
     (`prop=imageinfo`).
  2. Skip if a record for this filename + board already exists in
     auth.sqlite (idempotent re-run).
  3. Download with a polite UA and a 1-second sleep between requests.
  4. Call api.board_images.save_image() so the bytes land under
     raw/board_photos/<board>/<filename> and a row is written.

Run inside the container so the relative paths resolve correctly:

    docker compose exec web python3 -m scripts.seed_board_photos

Calibration is up to the admin in the UI — this script only stages the
files. Each photo lands as "pending" until 3+ anchor points have been
dropped.

License posture: all SEEDS entries point at Wikimedia Commons files
documented as public-domain or CC-BY/CC-BY-SA, so re-hosting under our
mirror is legal. If you add new seeds, verify the license tag on the
Commons page first.
"""
from __future__ import annotations
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api import board_images as bim


UA = "amiga_knowledge-bootstrap/0.1 (chris@hitorro.com; personal research)"
DELAY_S = 1.0


# board_dirs that should each get the photo, commons filename, friendly label.
# A given file is staged for every board it applies to (A500 photo → all
# A500-family boards we know about).
SEEDS: list[tuple[list[str], str, str]] = [
    # ---- A500 / A500+ ----
    (["a500r8a", "ramixx500"],
     "Commodore Amiga 500+ motherboard.jpg",
     "Amiga 500+ motherboard — top (Wikimedia Commons)"),
    (["a500r8a", "ramixx500"],
     "20180114 Amiga500 Revision 8a Platine.jpg",
     "Amiga 500 Rev 8a — top (Wikimedia Commons)"),

    # ---- A600 ----
    (["a600r2a", "a600reborn"],
     "Amiga 600 Motherboard.jpg",
     "Amiga 600 motherboard (Wikimedia Commons)"),

    # ---- A1200 ----
    (["a1200r1d1", "a1200r2b"],
     "Amiga 1200 A1200 - IMGP1130.JPG",
     "Amiga 1200 main board (Wikimedia Commons)"),

    # ---- A2000 ----
    (["amiga2000-rev6.2"],
     "Amiga 2000 Motherboard (480615124).jpg",
     "Amiga 2000 motherboard (Wikimedia Commons)"),
    (["amiga2000-rev6.2"],
     "My Amiga 2000 motherboard (5588482845).jpg",
     "Amiga 2000 motherboard alternate (Wikimedia Commons)"),

    # ---- A3000 ----
    (["reamiga-3000"],
     "A3000mb layout.jpg",
     "Amiga 3000 motherboard layout (Wikimedia Commons)"),

    # ---- A4000 ----
    (["a4k", "a4000-acill", "a4000-revB"],
     "A4000_öppen.png",
     "Amiga 4000 open (Wikimedia Commons)"),
    (["a4ktr4"],
     "Amiga 4000T motherboard, revision 4, front side.jpg",
     "Amiga 4000T Rev 4 motherboard, top (Wikimedia Commons)"),

    # ---- CD32 ----
    (["cd32r3", "cd32r4"],
     "Amiga-CD32-Motherboard-Top.jpg",
     "CD32 motherboard top (Wikimedia Commons)"),
    (["cd32r3", "cd32r4"],
     "Amiga-CD32-Motherboard-Bottom.jpg",
     "CD32 motherboard bottom (Wikimedia Commons)"),
]


def resolve_commons_url(filename: str) -> str | None:
    """Hit Commons API for the original-resolution URL of File:<filename>."""
    qs = urllib.parse.urlencode({
        "action": "query",
        "titles": "File:" + filename,
        "prop":   "imageinfo",
        "iiprop": "url|size|mime",
        "format": "json",
    })
    req = urllib.request.Request(
        "https://commons.wikimedia.org/w/api.php?" + qs,
        headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except urllib.error.URLError as e:
        print(f"  ! API failed for {filename!r}: {e}")
        return None
    pages = data.get("query", {}).get("pages", {})
    for _, page in pages.items():
        infos = page.get("imageinfo") or []
        if infos:
            return infos[0].get("url")
    return None


def fetch_bytes(url: str) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.URLError as e:
        print(f"  ! download failed: {e}")
        return None


def already_staged(board_dir: str, label_starts_with: str) -> bool:
    """We use label as the de-dup key — the same Commons file has the
    same label across boards, so re-running won't duplicate rows."""
    for existing in bim.list_for_board(board_dir):
        if (existing.get("label") or "").startswith(label_starts_with[:40]):
            return True
    return False


def main() -> int:
    bim.ensure_schema()
    staged_total = 0
    skipped_total = 0
    for board_dirs, fn, label in SEEDS:
        print(f"\n# {fn}")
        url = resolve_commons_url(fn)
        if not url:
            print(f"  ! could not resolve URL — skipping")
            continue
        print(f"  url: {url}")
        # Same file body, dropped into each target board.
        body = None
        for bd in board_dirs:
            if already_staged(bd, label):
                print(f"  skip {bd}: already staged")
                skipped_total += 1
                continue
            if body is None:
                body = fetch_bytes(url)
                if not body:
                    break
                print(f"  fetched {len(body):,} bytes")
                time.sleep(DELAY_S)
            # Use a path-safe filename derived from the Commons one.
            safe_fn = fn.replace(" ", "_")
            rec = bim.save_image(
                board_dir=bd, filename=safe_fn,
                body=body, label=label, uploaded_by=None)
            print(f"  staged {bd}: id={rec['id']} → {rec['url']}")
            staged_total += 1
    print(f"\n=== staged {staged_total} record(s), skipped {skipped_total} ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
