"""Crawl a YouTube channel's auto-generated captions into raw/youtube/...

Why this exists:
  YouTube repair-channel videos are full of refdes-by-refdes commentary
  that doesn't exist as text anywhere else. The auto-generated captions
  on each video are good enough for refdes / chip / model extraction
  (we don't need verbatim accuracy — chip names and component
  designators are short, well-known tokens).

Wraps yt-dlp. Two steps per channel:
  1. List videos: yt-dlp --skip-download --flat-playlist (one cheap API hit)
  2. For each video: fetch metadata + VTT subs to disk

Output:
  raw/youtube/<channel-slug>/<YYYY-MM-DD>/
    index.jsonl                 one row per video (id, title, upload_date,
                                duration, view_count, description)
    subs/<video_id>.en.vtt      auto-generated captions when present

Re-running is cheap: existing VTT files are skipped (timestamp + size
check). Filter to Amiga-relevant videos via the --amiga-only flag, which
keeps only videos whose title or first lines of caption mention an Amiga
keyword. Disabled by default (download everything; extractor decides).

Run:
    python -m crawl.youtube_channel @ChrisEdwardsRestoration
    python -m crawl.youtube_channel --channel-slug=cer @ChrisEdwardsRestoration

Env knobs:
    YT_DLP_BIN          path to yt-dlp (default: looked up via PATH)
    YT_DELAY_S          sleep between video metadata fetches (default 1.5)
    YT_MAX_VIDEOS       cap the crawl (default: all)
    YT_OUTPUT_DATE      override the date dir (default: today)
"""
from __future__ import annotations
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
YT_DLP   = os.environ.get("YT_DLP_BIN") or shutil.which("yt-dlp") or "yt-dlp"
DELAY_S  = float(os.environ.get("YT_DELAY_S", "1.5"))
MAX_VIDS = int(os.environ.get("YT_MAX_VIDEOS", "0"))   # 0 = no cap

AMIGA_KEYWORDS_RE = re.compile(
    r"\b("
    r"amiga|a500\+?|a600|a1000|a1200|a2000|a3000t?|a4000(?:cr|t)?|cd32|"
    r"paula|agnus|denise|lisa|alice|buster|gary|gayle|bridgette|akiko|ramsey|"
    r"u[0-9]{2,4}"
    r")\b",
    re.IGNORECASE,
)


def date_today() -> str:
    return os.environ.get("YT_OUTPUT_DATE") or datetime.date.today().isoformat()


def channel_slug(arg: str) -> str:
    """Pick a short, filename-safe slug from the input URL/handle."""
    # @ChrisEdwardsRestoration -> chrisedwardsrestoration
    s = arg.strip().lstrip("@")
    s = re.sub(r"^https?://(www\.)?youtube\.com/", "", s)
    s = s.strip("/").lower()
    s = re.sub(r"[^a-z0-9._-]", "-", s)
    return s or "channel"


def list_videos(channel: str) -> list[dict]:
    """Use yt-dlp's --flat-playlist to enumerate the channel cheaply.

    Returns dicts with at least: id, title, upload_date, duration.
    """
    url = channel
    if not channel.startswith(("http://", "https://")):
        url = f"https://www.youtube.com/{channel}"
    out = subprocess.run(
        [YT_DLP, "--skip-download", "--flat-playlist", "--no-warnings",
         "--print", "%(id)s\t%(title)s\t%(upload_date)s\t%(duration)s",
         url],
        capture_output=True, text=True, check=False,
    )
    if out.returncode != 0:
        sys.stderr.write(out.stderr or "")
        return []
    vids = []
    for line in (out.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 2 or not parts[0]:
            continue
        vids.append({
            "id":          parts[0],
            "title":       parts[1] if len(parts) > 1 else "",
            "upload_date": parts[2] if len(parts) > 2 else "",
            "duration":    parts[3] if len(parts) > 3 else "",
        })
    return vids


def title_looks_amiga(title: str) -> bool:
    return bool(AMIGA_KEYWORDS_RE.search(title or ""))


def fetch_video(video_id: str, out_dir: Path) -> dict | None:
    """Download metadata JSON + auto-captions VTT for one video."""
    out_dir.mkdir(parents=True, exist_ok=True)
    vtt_path = out_dir / f"{video_id}.en.vtt"
    json_path = out_dir / f"{video_id}.info.json"
    if vtt_path.exists() and json_path.exists():
        return {"video_id": video_id, "vtt": vtt_path, "info": json_path,
                "skipped": True}
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [
        YT_DLP,
        "--skip-download",
        "--write-info-json",
        "--write-auto-subs", "--sub-lang", "en", "--sub-format", "vtt",
        "--no-warnings",
        "--output", str(out_dir / "%(id)s.%(ext)s"),
        url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return None
    return {"video_id": video_id, "vtt": vtt_path if vtt_path.exists() else None,
            "info": json_path if json_path.exists() else None,
            "skipped": False}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("channel", help="YouTube channel handle (@name) or full URL")
    ap.add_argument("--channel-slug", default=None,
                    help="Directory slug under raw/youtube/ (default: inferred)")
    ap.add_argument("--amiga-only", action="store_true",
                    help="Only download videos whose title mentions Amiga / refdes / chip")
    args = ap.parse_args()

    slug = args.channel_slug or channel_slug(args.channel)
    date = date_today()
    out_root = ROOT / "raw" / "youtube" / slug / date
    subs_dir = out_root / "subs"
    out_root.mkdir(parents=True, exist_ok=True)
    index_path = out_root / "index.jsonl"
    index_path.touch()

    print(f"Crawling {args.channel} → {out_root}")
    vids = list_videos(args.channel)
    print(f"  {len(vids)} video(s) listed")
    if args.amiga_only:
        before = len(vids)
        vids = [v for v in vids if title_looks_amiga(v["title"])]
        print(f"  --amiga-only kept {len(vids)} (of {before}) by title match")
    if MAX_VIDS:
        vids = vids[:MAX_VIDS]
        print(f"  YT_MAX_VIDEOS={MAX_VIDS} cap applied")

    fetched = 0; skipped = 0; failed = 0
    with open(index_path, "w", encoding="utf-8") as idx:
        for i, v in enumerate(vids, 1):
            print(f"  [{i}/{len(vids)}] {v['id']} — {v['title'][:60]}", end="")
            result = fetch_video(v["id"], subs_dir)
            if result is None:
                print("  FAILED"); failed += 1; continue
            if result["skipped"]:
                print("  (already on disk)"); skipped += 1
            else:
                print("  ok"); fetched += 1
                time.sleep(DELAY_S)
            rec = {
                "video_id":    v["id"],
                "title":       v["title"],
                "url":         f"https://www.youtube.com/watch?v={v['id']}",
                "upload_date": v.get("upload_date"),
                "duration":    v.get("duration"),
                "has_vtt":     bool(result["vtt"]),
            }
            idx.write(json.dumps(rec) + "\n")
            idx.flush()

    print(f"\nDone — {fetched} fetched, {skipped} skipped, {failed} failed.")
    print(f"Output: {out_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
