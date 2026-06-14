"""Spider middlewares for the EAB crawler.

`AnubisRecoveryMiddleware` runs after the downloader. If the response
body looks like the Anubis interstitial (rather than the real
vBulletin page), it re-issues the same URL through scrapy-playwright so
the JS challenge can be solved fresh. The Playwright handler will
update the cookie jar; the rest of the crawl carries on.

The detector is conservative — Anubis pages are small (<10 KB), contain
"anubis" and one of a handful of phrases, and do NOT contain vBulletin
markers (`vbulletin`, `showthread.php`, the `posts` table).

`abort_request` is consumed by scrapy-playwright via the
PLAYWRIGHT_ABORT_REQUEST setting (a dotted import path, not a lambda
literal — scrapy_playwright calls load_object on the value).
"""
from __future__ import annotations
import logging

from scrapy import Request
from scrapy.http import Response


def _PageMethod(*args, **kwargs):
    """Lazy import — tests for the detector don't need scrapy-playwright."""
    from scrapy_playwright.page import PageMethod
    return PageMethod(*args, **kwargs)

log = logging.getLogger(__name__)


def abort_request(request) -> bool:
    """Return True for requests scrapy-playwright should drop on the floor.

    We're text-mining EAB; images, videos, fonts cost us bandwidth + EAB
    bandwidth without any value. Always allow document + xhr + script
    so Anubis's JS can run.
    """
    return request.resource_type in {"image", "media", "font"}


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
    """Downloader middleware. Re-routes Anubis-interstitial responses
    through Playwright by returning a fresh Request from
    process_response. Scrapy then re-fetches via the Playwright handler
    and AnubisRecoveryMiddleware sees the result with the
    `anubis_recovered` flag set — passes through.
    """

    def process_response(self, request: Request, response: Response, spider):
        # Already came back from Playwright? Pass through.
        if request.meta.get("anubis_recovered"):
            return response
        if not _looks_like_anubis(response.body):
            return response
        log.warning(
            "Anubis interstitial detected at %s; re-issuing through Playwright",
            response.url)
        return request.replace(
            dont_filter=True,
            meta={**request.meta,
                  "playwright":              True,
                  "playwright_page_methods": [
                      _PageMethod(
                          "wait_for_selector",
                          "a[href*='showthread.php'], "
                          "a[href*='forumdisplay.php']",
                          timeout=30_000,
                      ),
                  ],
                  "anubis_recovered": True},
        )
