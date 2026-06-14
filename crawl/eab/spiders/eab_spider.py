"""EAB Anubis-aware Scrapy spider.

Strategy:
  1. For each subforum, request the index page through Playwright. This
     solves Anubis on the first hit and stores the `techaro.lol-anubis-auth`
     cookie in the Scrapy cookie jar.
  2. Parse the index → yield thread URLs as VANILLA (non-Playwright)
     requests. They reuse the cookie via the default cookie middleware
     and are 30× faster than running Chromium for every fetch.
  3. If a downloaded body comes back looking like the Anubis interstitial
     (the cookie expired), the AnubisRecoveryMiddleware re-issues that
     request through Playwright. The crawl carries on.
  4. Pagination inside a thread is followed by re-yielding the "next page"
     link, capped at MAX_PAGES_PER_THREAD.

Defaults aligned with docs/02-crawl-sources.md:
  THREADS_PER_FORUM = 100
  MAX_INDEX_PAGES   = 5
  MAX_PAGES_PER_THREAD = 20
"""
from __future__ import annotations
import os
import re
import time
from urllib.parse import urljoin

import scrapy
from scrapy.http import Response

from ..items import ThreadPageItem


def _PageMethod(*args, **kwargs):
    """Lazy import so tests that just exercise the regexes don't need
    scrapy-playwright on the path."""
    from scrapy_playwright.page import PageMethod
    return PageMethod(*args, **kwargs)


# Subforum slugs → vBulletin forum ids. Matches the original
# eab_playwright.py HARDWARE_SUBFORUMS set.
HARDWARE_SUBFORUMS = {
    "support-hardware":         34,
    "support-classic-hardware": 50,
    "showroom":                 16,
    "amiga-scene":              13,
}

BASE_URL = "https://eab.abime.net"


THREAD_INDEX_RE = re.compile(
    r'href="(showthread\.php\?(?:t=)?(\d+)[^"]*)"[^>]*id="thread_title_\d+"[^>]*>([^<]+)</a>',
    re.IGNORECASE,
)
NEXT_PAGE_RE = re.compile(
    r'href="(showthread\.php\?[^"]*(?:p|page)=\d+[^"]*)"[^>]*>\s*(?:&gt;|next|>)',
    re.IGNORECASE,
)
NEXT_PAGE_REL_RE = re.compile(
    r'rel="next"[^>]*href="([^"]+)"', re.IGNORECASE)


def _playwright_request(url: str, *, callback, meta_extras: dict | None = None,
                        cb_kwargs: dict | None = None) -> scrapy.Request:
    """A scrapy.Request that routes through scrapy-playwright to solve
    Anubis. We wait for a vBulletin-shaped element to confirm the JS
    challenge cleared before letting Scrapy hand the HTML to the parser.

    `PageMethod` is scrapy-playwright's instance type for orchestrating
    page actions — older docs show a dict shape that the current code
    silently drops (with a `expected PageMethod, got dict` warning).
    """
    meta = {
        "playwright": True,
        "playwright_page_methods": [
            # Wait for ANY of the vBulletin markers — Anubis interstitials
            # never contain these.
            _PageMethod(
                "wait_for_selector",
                "a[href*='showthread.php'], a[href*='forumdisplay.php']",
                timeout=30_000,
            ),
        ],
    }
    if meta_extras:
        meta.update(meta_extras)
    return scrapy.Request(
        url, callback=callback, meta=meta,
        cb_kwargs=cb_kwargs or {},
        dont_filter=False,
    )


class EabSpider(scrapy.Spider):
    name = "eab"
    allowed_domains = ["eab.abime.net"]

    # Tunables — read on spider start; default per docs/02-crawl-sources.md.
    threads_per_forum: int    = int(os.environ.get("EAB_THREADS_PER_FORUM", "100"))
    max_index_pages:   int    = int(os.environ.get("EAB_MAX_INDEX_PAGES",  "5"))
    max_pages_per_thread: int = int(os.environ.get("EAB_MAX_PAGES_PER_THREAD", "20"))
    subforums:         dict[str, int] = HARDWARE_SUBFORUMS

    async def start(self):
        """Scrapy 2.13+ entry point. Was `start_requests()` in older
        versions; the new form must be an async generator so it can
        interleave cleanly with the asyncio reactor scrapy-playwright
        depends on."""
        for slug, forum_id in self.subforums.items():
            for page in range(1, self.max_index_pages + 1):
                url = f"{BASE_URL}/forumdisplay.php?f={forum_id}&order=desc"
                if page > 1:
                    url += f"&page={page}"
                yield _playwright_request(
                    url, callback=self.parse_index,
                    cb_kwargs={"subforum": slug, "forum_id": forum_id,
                               "index_page": page},
                )

    def parse_index(self, response: Response, *,
                    subforum: str, forum_id: int, index_page: int):
        body = response.text
        hits = list(THREAD_INDEX_RE.finditer(body))
        kept = 0
        for m in hits:
            if kept >= self.threads_per_forum:
                break
            href  = m.group(1)
            tid   = int(m.group(2))
            title = m.group(3).strip()
            thread_url = urljoin(BASE_URL + "/", href)
            yield scrapy.Request(
                thread_url,
                callback=self.parse_thread,
                cb_kwargs={"subforum": subforum, "forum_id": forum_id,
                           "thread_id": tid, "title": title, "page_n": 1,
                           "root_url": thread_url},
            )
            kept += 1
        self.logger.info(
            "index %s page=%d → %d threads queued (of %d found)",
            subforum, index_page, kept, len(hits))

    def parse_thread(self, response: Response, *,
                     subforum: str, forum_id: int,
                     thread_id: int, title: str, page_n: int, root_url: str):
        # Emit the page HTML.
        yield ThreadPageItem(
            thread_id=thread_id, subforum=subforum, forum_id=forum_id,
            title=title, url=root_url, page_n=page_n,
            captured_at=int(time.time()),
            html=response.text,
        )
        # Follow pagination if we haven't capped out yet.
        if page_n >= self.max_pages_per_thread:
            return
        nxt = self._next_page_url(response.text, response.url)
        if not nxt:
            return
        yield scrapy.Request(
            nxt, callback=self.parse_thread,
            cb_kwargs={"subforum": subforum, "forum_id": forum_id,
                       "thread_id": thread_id, "title": title,
                       "page_n": page_n + 1, "root_url": root_url},
        )

    @staticmethod
    def _next_page_url(html: str, current_url: str) -> str | None:
        m = NEXT_PAGE_RE.search(html)
        if m:
            return urljoin(current_url, m.group(1))
        m = NEXT_PAGE_REL_RE.search(html)
        if m:
            return urljoin(current_url, m.group(1))
        return None
