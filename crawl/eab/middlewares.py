"""Spider middlewares for the EAB crawler.

`AnubisRecoveryMiddleware` runs after the downloader. If the response
body looks like the Anubis interstitial (rather than the real
vBulletin page), it re-issues the same URL through scrapy-playwright so
the JS challenge can be solved fresh. The Playwright handler will
update the cookie jar; the rest of the crawl carries on.

The detector is conservative — Anubis pages are small (<10 KB), contain
"anubis" and one of a handful of phrases, and do NOT contain vBulletin
markers (`vbulletin`, `showthread.php`, the `posts` table).
"""
from __future__ import annotations
import logging

from scrapy import Request
from scrapy.http import Response

log = logging.getLogger(__name__)


ANUBIS_MARKERS = (b"anubis", b"making sure you're not a bot",
                  b"techaro.lol", b"proof of work")
VBULLETIN_MARKERS = (b"vbulletin", b"showthread.php", b"forumdisplay.php",
                     b"class=\"alt1\"", b"class=\"alt2\"")


def _looks_like_anubis(body: bytes) -> bool:
    low = body[:32 * 1024].lower()  # only scan the first 32 KB
    has_anubis = any(m in low for m in ANUBIS_MARKERS)
    has_forum  = any(m in low for m in VBULLETIN_MARKERS)
    return has_anubis and not has_forum


class AnubisRecoveryMiddleware:
    """Re-route Anubis-interstitial responses through Playwright."""

    def process_spider_input(self, response: Response, spider):
        if response.meta.get("anubis_recovered"):
            return None    # already came back through Playwright; trust it
        if not _looks_like_anubis(response.body):
            return None
        log.warning(
            "Anubis interstitial detected at %s; re-issuing through Playwright",
            response.url)
        # Tell the scheduler to re-fetch via Playwright.
        retry_req: Request = response.request.replace(
            dont_filter=True,
            meta={**response.request.meta,
                  "playwright":          True,
                  "playwright_page_methods": [
                      # Wait for vBulletin shell to appear.
                      {"method": "wait_for_selector",
                       "args":   ["a[href*='showthread.php']",
                                  {"timeout": 30_000}]},
                  ],
                  "anubis_recovered": True},
        )
        spider.crawler.engine.crawl(retry_req)
        # Stop normal item processing — the new request will produce
        # the real response.
        raise StopAsyncIteration   # using StopIteration on sync paths
