"""Scrapy settings for the EAB Anubis-gated crawler.

Two scheduler modes:
  - Initial cold-cache request (the subforum index) routes through
    scrapy-playwright to solve Anubis's JS proof-of-work and harvest the
    `techaro.lol-anubis-auth` cookie. Slow (~5 s).
  - Every subsequent request reuses that cookie via the vanilla Scrapy
    HTTP downloader. Fast (~150 ms + the polite DOWNLOAD_DELAY).
  - When the cookie expires (Anubis rotates roughly every 30 min) any
    HTTP response that looks like the Anubis interstitial triggers a
    re-route through Playwright to re-solve.

Resumable: JOBDIR persists scheduler + dupes-filter state under
`raw/eab/.jobdir/` so re-runs pick up where the last left off.
"""
from __future__ import annotations
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
RAW_ROOT = ROOT / "raw" / "eab"

BOT_NAME = "eab"
SPIDER_MODULES = ["crawl.eab.spiders"]
NEWSPIDER_MODULE = "crawl.eab.spiders"

# --- politeness -------------------------------------------------------------

USER_AGENT = "amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"
ROBOTSTXT_OBEY = True

# AUTOTHROTTLE learns the server's response curve and slows down when EAB
# starts taking longer. Floor at DOWNLOAD_DELAY.
DOWNLOAD_DELAY        = float(os.environ.get("EAB_DOWNLOAD_DELAY", "2.0"))
RANDOMIZE_DOWNLOAD_DELAY = True
AUTOTHROTTLE_ENABLED  = True
AUTOTHROTTLE_START_DELAY     = DOWNLOAD_DELAY
AUTOTHROTTLE_MAX_DELAY       = 10.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 1.0
AUTOTHROTTLE_DEBUG    = False

CONCURRENT_REQUESTS = 4
CONCURRENT_REQUESTS_PER_DOMAIN = 4

# Be a good citizen — don't follow paginated indexes deeper than configured.
DEPTH_LIMIT = int(os.environ.get("EAB_DEPTH_LIMIT", "0"))   # 0 = unlimited (we self-limit)

# --- resume + dedup --------------------------------------------------------

# Per-run job dir + the standard dupe-filter keeps weekly re-crawls from
# re-downloading unchanged threads.
JOBDIR = str(RAW_ROOT / ".jobdir")
DUPEFILTER_DEBUG = False

# Persistent cookies across runs — the Anubis cookie typically lives 30
# min; persisting through a job restart avoids re-solving when we
# resume immediately.
COOKIES_ENABLED = True
COOKIES_DEBUG   = False

# --- retries + timeouts ----------------------------------------------------

RETRY_ENABLED = True
RETRY_TIMES   = 3
RETRY_HTTP_CODES = [429, 500, 502, 503, 504, 522, 524, 408, 403]
DOWNLOAD_TIMEOUT = 60

# --- middlewares -----------------------------------------------------------

DOWNLOAD_HANDLERS = {
    "http":  "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
    "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
}
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

PLAYWRIGHT_BROWSER_TYPE = "chromium"
PLAYWRIGHT_LAUNCH_OPTIONS = {
    "headless": True,
    "args": ["--disable-blink-features=AutomationControlled"],
}
PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT = 60_000
# scrapy_playwright.load_object() the value here; it's a dotted Python
# path to a callable, NOT a lambda literal.
PLAYWRIGHT_ABORT_REQUEST = "crawl.eab.middlewares.abort_request"

# Downloader middleware to detect Anubis interstitial in non-playwright
# responses and re-issue through Playwright. Priority 100 puts it
# before the retry middleware (500) so we get one Playwright-fresh
# response before retry logic kicks in.
DOWNLOADER_MIDDLEWARES = {
    "crawl.eab.middlewares.AnubisRecoveryMiddleware": 100,
}

# --- pipelines -------------------------------------------------------------

ITEM_PIPELINES = {
    # Writes one raw HTML file per (thread_id, page_n) + appends to
    # raw/eab/<DATE>/index.jsonl.
    "crawl.eab.pipelines.RawHtmlFilePipeline": 300,
}

# --- output dirs -----------------------------------------------------------

import datetime as _dt
DATE_DIR = os.environ.get("EAB_OUTPUT_DATE") or _dt.date.today().isoformat()
OUT_DIR = RAW_ROOT / DATE_DIR
OUT_DIR.mkdir(parents=True, exist_ok=True)

# --- log -------------------------------------------------------------------

LOG_LEVEL = os.environ.get("EAB_LOG_LEVEL", "INFO")
LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)s %(message)s"
