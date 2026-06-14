"""Tests for the scrapy-playwright EAB crawler.

We exercise the pure-Python parts only: the index regex, the
thread-pagination heuristic, and the Anubis-interstitial detector. The
network + Playwright side is left for integration tests against a real
EAB cookie when the user runs the spider for the first time.
"""
from __future__ import annotations
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from crawl.eab.spiders.eab_spider import (
    THREAD_INDEX_RE,
    NEXT_PAGE_RE,
    NEXT_PAGE_REL_RE,
    EabSpider,
)
from crawl.eab.middlewares import _looks_like_anubis


# --- index regex -----------------------------------------------------------

INDEX_HTML = """
<html><body>
<table>
  <tr>
    <td><a href="showthread.php?t=123456&order=desc" id="thread_title_123456">Yellow screen on A4000</a></td>
  </tr>
  <tr>
    <td><a href="showthread.php?t=234567" id="thread_title_234567">A1200 no audio fix log</a></td>
  </tr>
  <tr><td><a href="forumdisplay.php?f=34">back to forum</a></td></tr>
</table>
</body></html>
"""


def test_thread_index_regex_finds_threads():
    matches = list(THREAD_INDEX_RE.finditer(INDEX_HTML))
    assert len(matches) == 2
    by_tid = {int(m.group(2)): m.group(3).strip() for m in matches}
    assert by_tid[123456] == "Yellow screen on A4000"
    assert by_tid[234567] == "A1200 no audio fix log"


def test_thread_index_regex_ignores_forumdisplay_links():
    # Should not match the forumdisplay link.
    for m in THREAD_INDEX_RE.finditer(INDEX_HTML):
        assert "showthread.php" in m.group(1)


# --- next-page detection ---------------------------------------------------

THREAD_HTML_WITH_NEXT = """
<html><body>
<div class="pagenav">
  <a href="showthread.php?t=123&page=2">2</a>
  <a href="showthread.php?t=123&page=3">3</a>
  <a href="showthread.php?t=123&page=2" rel="next">&gt;</a>
</div>
</body></html>
"""

THREAD_HTML_LAST_PAGE = """
<html><body>
<div class="pagenav">
  <a href="showthread.php?t=123&page=1">1</a>
  <span class="alt2">2</span>
</div>
</body></html>
"""


def test_next_page_url_finds_next():
    nxt = EabSpider._next_page_url(THREAD_HTML_WITH_NEXT,
                                   "https://eab.abime.net/showthread.php?t=123")
    assert nxt is not None
    assert "page=2" in nxt
    assert nxt.startswith("https://eab.abime.net/")


def test_next_page_url_returns_none_on_last_page():
    nxt = EabSpider._next_page_url(THREAD_HTML_LAST_PAGE,
                                   "https://eab.abime.net/showthread.php?t=123")
    assert nxt is None


# --- Anubis interstitial detector ------------------------------------------

ANUBIS_BODY = b"""
<html><body>
<h1>Making sure you're not a bot!</h1>
<p>This page is protected by Anubis from techaro.lol</p>
<script>// proof of work goes here</script>
</body></html>
"""

REAL_VBULLETIN_BODY = b"""
<html><body>
<table>
<tr><td class="alt1">
<a href="showthread.php?t=123456">Yellow screen on A4000</a>
Powered by vBulletin.
</td></tr>
</table>
</body></html>
"""

# Tricky case: a forum post that happens to MENTION Anubis must NOT be
# treated as the interstitial.
REAL_POST_MENTIONS_ANUBIS = b"""
<html><body>
<table>
<tr><td class="alt1">
<a href="showthread.php?t=123">Anubis is annoying me</a>
Powered by vBulletin.
</td></tr>
</table>
</body></html>
"""


def test_anubis_detector_flags_interstitial():
    assert _looks_like_anubis(ANUBIS_BODY) is True


def test_anubis_detector_passes_real_forum_page():
    assert _looks_like_anubis(REAL_VBULLETIN_BODY) is False


def test_anubis_detector_passes_post_that_mentions_anubis():
    """A forum post quoting 'anubis is annoying' should NOT be re-routed
    through Playwright — vBulletin markers tell us it's a real page."""
    assert _looks_like_anubis(REAL_POST_MENTIONS_ANUBIS) is False


# --- defaults -------------------------------------------------------------

def test_spider_defaults_align_with_doc():
    """docs/02-crawl-sources.md (and roadmap) say the deeper crawl should
    aim for ~1000+ threads. THREADS_PER_FORUM * MAX_INDEX_PAGES * 4
    subforums = the rough upper bound; with the defaults that's 2000."""
    assert EabSpider.threads_per_forum   >= 50
    assert EabSpider.max_index_pages     >= 3
    assert EabSpider.max_pages_per_thread >= 10
