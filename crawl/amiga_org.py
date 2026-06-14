"""Crawl amiga.org hardware forum threads into raw/amiga_org/<DATE>/...

amiga.org is XenForo-shaped today (2026). No JS-PoW gate, no rate-limit
hostility — vanilla urllib + a polite delay does the job.

Output layout (matches the per-source convention):
    raw/amiga_org/<DATE>/index.jsonl
        one row per thread: {thread_id, title, url, n_posts, captured_at}
    raw/amiga_org/<DATE>/threads/<thread_id>/page-<N>.html

Idempotent — existing files at the same dated dir are skipped. Use
`AMIGA_ORG_OUTPUT_DATE=YYYY-MM-DD` to override the dir name and re-crawl
into the same path.

Env knobs:
    AMIGA_ORG_BASE             default https://www.amiga.org
    AMIGA_ORG_DELAY_S          default 1.5
    AMIGA_ORG_MAX_PAGES        default 1  (index pagination cap per subforum)
    AMIGA_ORG_THREADS_PER_FORUM default 30
    AMIGA_ORG_SUBFORUMS        space-separated subforum slugs (default below)

This module ships as a *skeleton* — the URL templates assume the current
XenForo layout. Before running for real, eyeball one subforum index and
confirm the selectors in `_thread_urls_from_index` still match.
"""
from __future__ import annotations
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BASE         = os.environ.get("AMIGA_ORG_BASE", "https://www.amiga.org").rstrip("/")
DELAY_S      = float(os.environ.get("AMIGA_ORG_DELAY_S", "1.5"))
MAX_PAGES    = int(os.environ.get("AMIGA_ORG_MAX_PAGES", "1"))
THREADS_PER  = int(os.environ.get("AMIGA_ORG_THREADS_PER_FORUM", "30"))
# Default subforums of interest — classic hardware repair, restoration.
DEFAULT_SUBFORUMS = "amiga-hardware-issues"
SUBFORUMS    = os.environ.get("AMIGA_ORG_SUBFORUMS", DEFAULT_SUBFORUMS).split()

UA = "amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"


def date_today() -> str:
    return (os.environ.get("AMIGA_ORG_OUTPUT_DATE")
            or datetime.date.today().isoformat())


def _fetch(url: str, dest: Path | None = None) -> bytes | None:
    """GET `url`; if `dest` is given and exists with non-zero size, skip."""
    if dest is not None and dest.exists() and dest.stat().st_size > 0:
        return None
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
    except (urllib.error.URLError, TimeoutError) as e:
        print(f"  ! fetch failed {url}: {e}", file=sys.stderr)
        return None
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    time.sleep(DELAY_S)
    return data


# XenForo thread URLs look like .../threads/<slug>.<thread_id>/ — the
# trailing int is the thread id. Pattern captures it for filename use.
THREAD_HREF_RE = re.compile(r'href="(/threads/[^"]+\.(\d+)/?)"')


def _thread_urls_from_index(html: str) -> list[tuple[str, str]]:
    """Return [(absolute_url, thread_id)] from a subforum index page."""
    seen: dict[str, str] = {}
    for m in THREAD_HREF_RE.finditer(html):
        path, tid = m.group(1), m.group(2)
        if tid not in seen:
            seen[tid] = BASE + path
    return [(url, tid) for tid, url in seen.items()]


def crawl_subforum(slug: str, dest_root: Path) -> list[dict]:
    """Crawl one subforum's first MAX_PAGES index pages, then fetch
    threads. Returns one summary dict per thread captured."""
    summaries: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        page_url = (f"{BASE}/forums/{slug}/"
                    if page == 1
                    else f"{BASE}/forums/{slug}/page-{page}")
        index_html = _fetch(page_url)
        if not index_html:
            continue
        threads = _thread_urls_from_index(index_html.decode("utf-8", "replace"))
        for url, tid in threads[:THREADS_PER]:
            t_dir = dest_root / "threads" / tid
            for p in range(1, 21):    # cap pages per thread
                thread_url = url if p == 1 else f"{url}page-{p}"
                dest = t_dir / f"page-{p}.html"
                fetched = _fetch(thread_url, dest)
                if fetched is None and not dest.exists():
                    break    # 404 or transient failure with no skip-source
                if dest.exists() and dest.stat().st_size > 0:
                    pass  # got it
                else:
                    break
            summaries.append({
                "thread_id":   tid,
                "url":         url,
                "subforum":    slug,
                "captured_at": int(time.time()),
            })
    return summaries


def main() -> int:
    dest_root = ROOT / "raw" / "amiga_org" / date_today()
    dest_root.mkdir(parents=True, exist_ok=True)
    all_summaries: list[dict] = []
    for slug in SUBFORUMS:
        print(f"== subforum {slug} ==")
        all_summaries.extend(crawl_subforum(slug, dest_root))
    index_path = dest_root / "index.jsonl"
    with index_path.open("w") as fp:
        for s in all_summaries:
            fp.write(json.dumps(s) + "\n")
    print(f"wrote {len(all_summaries)} thread summaries -> {index_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
