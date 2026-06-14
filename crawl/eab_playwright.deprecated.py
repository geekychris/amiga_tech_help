"""DEPRECATED — kept as reference. Use `scrapy crawl eab` (crawl/eab/) instead.

The replacement is a Scrapy project at `crawl/eab/`. It uses
scrapy-playwright to solve Anubis on the first request, then reuses the
techaro.lol-anubis-auth cookie through the vanilla Scrapy HTTP downloader
for ~30× speed on the bulk fetches. Resumable via JOBDIR.

What's in this file is the original Playwright-only script. Left in tree
because the Anubis-recovery logic in crawl/eab/middlewares.py was
informed by what worked here.

Original docstring follows.

---

Crawl English Amiga Board hardware subforums via Playwright (gets past Anubis).

EAB at https://eab.abime.net is fronted by Anubis, a JavaScript
proof-of-work challenge that plain HTTP clients (requests, scrapy) can't
solve. Playwright drives a real Chromium that runs the challenge JS,
gets the resulting cookie, then continues crawling like a normal browser.

What this script does:
  - Launches a headless Chromium with a polite UA + a small viewport.
  - Visits each subforum index URL in HARDWARE_SUBFORUMS. The first hit
    runs Anubis; the cookie persists for the rest of the session.
  - For each thread in the index (page 1 only by default — extend via
    MAX_INDEX_PAGES), pulls the showthread.php pages until the thread is
    fully captured (capped at MAX_PAGES_PER_THREAD).
  - Saves raw HTML to raw/eab/<YYYY-MM-DD>/threads/<thread_id>/page-<N>.html
    and writes raw/eab/<YYYY-MM-DD>/index.jsonl with one record per thread
    (id, subforum, title, url, n_pages, captured_at).
  - Polite by default: NAV_DELAY_S=2.0 sleep between fetches. EAB is
    small and the maintainer asked for slow crawls.

Run:
  python -m playwright install chromium   # one-time
  python -m crawl.eab_playwright

Env:
  EAB_THREADS_PER_FORUM   default 30 — limits how many threads per subforum
  EAB_MAX_INDEX_PAGES     default 1  — how many index pages per subforum
  EAB_NAV_DELAY_S         default 2.0
  EAB_OUTPUT_DATE         default today (YYYY-MM-DD)
"""
from __future__ import annotations
import json
import os
import re
import sys
import time
import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

try:
    from playwright.sync_api import sync_playwright  # noqa
except ImportError:
    sys.stderr.write(
        "playwright is not installed.\n"
        "  pip install playwright\n"
        "  python -m playwright install chromium\n"
    )
    raise SystemExit(2)

ROOT = Path(__file__).resolve().parent.parent

# Subforum slugs from the EAB nav. Add/remove to taste. Each entry's int is
# the vBulletin forum id (used in URL as forumdisplay.php?f=<id>).
HARDWARE_SUBFORUMS = {
    "support-hardware":         34,   # Support / Hardware
    "support-classic-hardware": 50,   # Classic Hardware Issues
    "showroom":                 16,   # Hardware projects / showroom
    "amiga-scene":              13,   # Amiga Scene (broad — keep for context)
}

THREADS_PER_FORUM    = int(os.environ.get("EAB_THREADS_PER_FORUM", "30"))
MAX_INDEX_PAGES      = int(os.environ.get("EAB_MAX_INDEX_PAGES",   "1"))
MAX_PAGES_PER_THREAD = int(os.environ.get("EAB_MAX_PAGES_PER_THREAD", "20"))
NAV_DELAY_S          = float(os.environ.get("EAB_NAV_DELAY_S",     "2.0"))

BASE_URL = "https://eab.abime.net"
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:120.0) Gecko/20100101 Firefox/120.0"


def date_today() -> str:
    return os.environ.get("EAB_OUTPUT_DATE") or datetime.date.today().isoformat()


def _wait_for_real_page(page, timeout: float = 30.0) -> bool:
    """Sit on a page until the Anubis challenge has cleared.

    Anubis serves an interstitial whose body contains "Making sure you're
    not a bot" or similar. We poll for a vBulletin-shaped element. Returns
    True if the real page came up, False if it timed out.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            # vBulletin's forum pages always include a #posts table or
            # a .navbar with showthread.php links. Anubis pages don't.
            if page.locator("body").inner_text(timeout=2000).lower().find("anubis") == -1:
                # And the content actually has something forum-shaped.
                if (page.locator("text=Reply").first.count()
                        or page.locator("link[href*='showthread.php']").count()
                        or page.locator("td.alt1, td.alt2").count()):
                    return True
        except Exception:
            pass
        time.sleep(1.0)
    return False


THREAD_ID_RE = re.compile(r"showthread\.php\?(?:t=)?(\d+)")
THREAD_TITLE_FALLBACK = re.compile(r"<title>([^<]+)</title>", re.IGNORECASE)


def _thread_ids_from_index_html(html: str) -> list[tuple[int, str, str]]:
    """Pull thread IDs + titles out of the subforum index page HTML.

    Returns a list of (thread_id, title, absolute_url). We deliberately
    parse the served HTML rather than rely on Playwright locators because
    vBulletin's markup is consistent but the rendering depends on user
    prefs we don't set.
    """
    out: list[tuple[int, str, str]] = []
    # vBulletin thread row format: <a href="showthread.php?t=NNNNN" id="thread_title_NNNN">TITLE</a>
    rx = re.compile(
        r'href="(showthread\.php\?(?:t=)?(\d+)[^"]*)"[^>]*id="thread_title_\d+"[^>]*>([^<]+)</a>',
        re.IGNORECASE,
    )
    for m in rx.finditer(html):
        href, tid, title = m.group(1), int(m.group(2)), m.group(3).strip()
        out.append((tid, title, urljoin(BASE_URL + "/", href)))
    return out


def _next_thread_page_url(html: str, current_url: str) -> str | None:
    """Find the 'next page' link inside a showthread.php page, or None
    if we're on the last page. vBulletin convention: rel="next" or
    text "Next".
    """
    rx = re.compile(
        r'href="(showthread\.php\?[^"]*(?:p|page)=\d+[^"]*)"[^>]*>\s*(?:&gt;|next|>)',
        re.IGNORECASE,
    )
    m = rx.search(html)
    if m:
        return urljoin(current_url, m.group(1))
    # rel="next" form
    rx2 = re.compile(r'rel="next"[^>]*href="([^"]+)"', re.IGNORECASE)
    m = rx2.search(html)
    if m:
        return urljoin(current_url, m.group(1))
    return None


def main() -> int:
    date = date_today()
    out_root = ROOT / "raw" / "eab" / date
    threads_root = out_root / "threads"
    threads_root.mkdir(parents=True, exist_ok=True)
    index_jsonl = open(out_root / "index.jsonl", "w", encoding="utf-8")
    print(f"Output: {out_root}")
    captured_threads = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(user_agent=USER_AGENT,
                                      viewport={"width": 1280, "height": 900})
        # Disable images (faster + politer; we don't need them for text mining).
        context.route(
            "**/*",
            lambda r: r.abort() if r.request.resource_type in {"image", "media", "font"} else r.continue_(),
        )
        page = context.new_page()

        for slug, forum_id in HARDWARE_SUBFORUMS.items():
            for index_n in range(1, MAX_INDEX_PAGES + 1):
                idx_url = f"{BASE_URL}/forumdisplay.php?f={forum_id}&order=desc"
                if index_n > 1:
                    idx_url += f"&page={index_n}"
                print(f"\n=== {slug} (f={forum_id}) page {index_n} ===")
                try:
                    page.goto(idx_url, wait_until="domcontentloaded", timeout=60_000)
                except Exception as e:
                    print(f"  goto failed: {e}; skipping subforum")
                    break
                if not _wait_for_real_page(page):
                    print("  Anubis didn't clear — skipping")
                    break
                idx_html = page.content()
                threads = _thread_ids_from_index_html(idx_html)[:THREADS_PER_FORUM]
                print(f"  found {len(threads)} thread(s)")

                for (tid, title, url) in threads:
                    tdir = threads_root / str(tid)
                    if tdir.exists() and (tdir / "page-1.html").exists():
                        print(f"  skip thread {tid} (already captured)")
                        continue
                    tdir.mkdir(exist_ok=True)
                    pages_captured = []
                    cur_url = url
                    for pn in range(1, MAX_PAGES_PER_THREAD + 1):
                        try:
                            page.goto(cur_url, wait_until="domcontentloaded", timeout=60_000)
                        except Exception as e:
                            print(f"    thread {tid} page {pn} goto failed: {e}")
                            break
                        if not _wait_for_real_page(page):
                            print(f"    thread {tid} page {pn} blocked")
                            break
                        html = page.content()
                        (tdir / f"page-{pn}.html").write_text(html, encoding="utf-8")
                        pages_captured.append(pn)
                        time.sleep(NAV_DELAY_S)
                        nxt = _next_thread_page_url(html, cur_url)
                        if not nxt:
                            break
                        cur_url = nxt
                    rec = {
                        "thread_id":   tid,
                        "subforum":    slug,
                        "forum_id":    forum_id,
                        "title":       title,
                        "url":         url,
                        "n_pages":     len(pages_captured),
                        "captured_at": int(time.time()),
                    }
                    index_jsonl.write(json.dumps(rec) + "\n")
                    index_jsonl.flush()
                    captured_threads += 1
                    print(f"    thread {tid} captured {len(pages_captured)} page(s) — {title[:60]}")
                # Polite between index pages too.
                time.sleep(NAV_DELAY_S)

        browser.close()

    index_jsonl.close()
    print(f"\nDone — {captured_threads} thread(s) captured into {out_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
