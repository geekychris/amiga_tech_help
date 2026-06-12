"""Scrapy spider for VCFED's /forums/amiga/ subforum.

VCFED runs XenForo 2.3. URL shapes we care about:
    forum index:    /index.php?forums/amiga/             (and /forums/amiga/page-N)
    thread:         /index.php?threads/<slug>.<id>/      (and /threads/.../page-N)
We accept either the bare /forums/ form or the /index.php?forums/ form.

Run:
    scrapy runspider crawl/vcfed_spider.py \
      -s JOBDIR=raw/vcfed/_jobdir \
      -s DOWNLOAD_DELAY=2 -s CONCURRENT_REQUESTS=2 \
      -s USER_AGENT="amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"

Resumable: JOBDIR persists request queue + dupe filter, so re-runs pick up
where they stopped. Raw HTML lands in
    raw/vcfed/<YYYY-MM-DD>/amiga/<safe-name>.html
"""
from __future__ import annotations
import datetime as _dt
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import scrapy


REPO_ROOT = Path(__file__).resolve().parent.parent
SUBFORUM_PATHS = ("/forums/amiga/", "?forums/amiga/")


def _safe_name(url: str) -> str:
    s = re.sub(r"^https?://", "", url)
    s = re.sub(r"[^A-Za-z0-9._=?&-]+", "_", s)
    if len(s) > 180:
        s = s[:180]
    if not s.endswith(".html"):
        s += ".html"
    return s


class VcfedAmigaSpider(scrapy.Spider):
    name = "vcfed_amiga"
    allowed_domains = ["forum.vcfed.org"]

    start_urls = ["https://forum.vcfed.org/index.php?forums/amiga/"]

    custom_settings = {
        "DOWNLOAD_DELAY": 2,
        "CONCURRENT_REQUESTS": 2,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 2,
        "RETRY_TIMES": 3,
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_TARGET_CONCURRENCY": 1.5,
        # VCFED has no robots.txt, so the obey/ignore choice is moot, but be
        # explicit so a future robots.txt won't surprise us.
        "ROBOTSTXT_OBEY": True,
        "LOG_LEVEL": "INFO",
    }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.date = _dt.datetime.utcnow().strftime("%Y-%m-%d")
        self.out_dir = REPO_ROOT / "raw" / "vcfed" / self.date / "amiga"
        self.out_dir.mkdir(parents=True, exist_ok=True)

    # ----- helpers ----------------------------------------------------------

    @staticmethod
    def _is_amiga_forum_url(url: str) -> bool:
        return any(p in url for p in SUBFORUM_PATHS)

    @staticmethod
    def _is_thread_url(url: str) -> bool:
        return "threads/" in urlparse(url).path or "?threads/" in url

    # ----- parsing ----------------------------------------------------------

    def parse(self, response):
        """Forum index page: emit thread requests + next-page request."""
        if not self._is_amiga_forum_url(response.url):
            return  # safety net
        self._save(response)

        seen = set()
        for href in response.css("a::attr(href)").getall():
            url = urljoin(response.url, href)
            if "forum.vcfed.org" not in url:
                continue
            # Thread links
            if self._is_thread_url(url) and url not in seen:
                seen.add(url)
                # Strip XF's #post-NNN fragments and trailing slashes for dedupe.
                clean = url.split("#")[0]
                yield scrapy.Request(clean, callback=self.parse_thread)
                continue
            # Forum pagination (XenForo uses /page-N)
            if self._is_amiga_forum_url(url) and "page-" in url and url not in seen:
                seen.add(url)
                yield response.follow(url, callback=self.parse)

    def parse_thread(self, response):
        """Thread page: save HTML, follow internal pagination."""
        self._save(response)

        for href in response.css("a::attr(href)").getall():
            url = urljoin(response.url, href)
            if "forum.vcfed.org" not in url:
                continue
            if self._is_thread_url(url) and "page-" in url:
                yield response.follow(url.split("#")[0], callback=self.parse_thread)

    # ----- IO ---------------------------------------------------------------

    def _save(self, response):
        path = self.out_dir / _safe_name(response.url)
        if path.exists() and path.stat().st_size > 0:
            return
        path.write_bytes(response.body)
        self.logger.info("saved %s (%d bytes)", path.name, len(response.body))
