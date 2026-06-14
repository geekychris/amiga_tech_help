"""Tests for the amiga.org crawler + extractor."""
from __future__ import annotations
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from crawl import amiga_org as crawler
from extract import run_amiga_org as ext


# ----- thread-URL extraction from index ------------------------------------

INDEX_HTML = """
<html><body>
<div class="structItem">
  <a href="/threads/help-with-yellow-screen.12345/">Help</a>
  <a href="/threads/help-with-yellow-screen.12345/page-2">page 2</a>
</div>
<div class="structItem">
  <a href="/threads/another-thread.99999/">Another</a>
</div>
<a href="/threads/should-not-match-no-id/">irrelevant</a>
</body></html>
"""


def test_thread_urls_dedup_by_id():
    out = crawler._thread_urls_from_index(INDEX_HTML)
    ids = sorted(tid for _, tid in out)
    assert ids == ["12345", "99999"]


def test_thread_urls_absolutise():
    out = dict((tid, url) for url, tid in crawler._thread_urls_from_index(INDEX_HTML))
    assert out["12345"].startswith(crawler.BASE)
    assert out["12345"].endswith("/threads/help-with-yellow-screen.12345/")


# ----- post-HTML parsing -----------------------------------------------------

THREAD_PAGE = """
<html><body>
<article class="message message--post" data-content="post-555">
  <div class="message-userDetails"><a class="username">alice</a></div>
  <div class="message-content"><article class="message-body">
    My A4000 shows a yellow screen on boot. Replaced U175.
    <blockquote><div class="bbCodeBlock">quoted earlier text</div></blockquote>
  </article></div>
</article>
<article class="message message--post" data-content="post-556">
  <div class="message-userDetails"><a class="username">bob</a></div>
  <div class="message-content"><article class="message-body">
    Same here, check C443 too.
  </article></div>
</article>
</body></html>
"""


def test_parse_thread_page_returns_two_posts():
    posts = ext.parse_thread_page(THREAD_PAGE)
    assert len(posts) == 2
    assert posts[0]["post_id"] == "555"
    assert posts[0]["author"] == "alice"
    assert "yellow screen" in posts[0]["body_text"]
    assert "U175" in posts[0]["body_text"]


def test_parse_thread_page_strips_quote_blocks():
    posts = ext.parse_thread_page(THREAD_PAGE)
    assert "quoted earlier text" not in posts[0]["body_text"]


# ----- end-to-end fixture extraction ----------------------------------------

@pytest.fixture
def fixture_mirror(tmp_path):
    """Build a tiny mirror tree on disk so build_pages() walks real files."""
    mirror = tmp_path / "2026-06-13"
    threads = mirror / "threads"
    (threads / "555").mkdir(parents=True)
    (threads / "555" / "page-1.html").write_text(THREAD_PAGE)
    index = mirror / "index.jsonl"
    index.write_text(json.dumps({
        "thread_id":   "555",
        "url":         "https://www.amiga.org/threads/help-with-yellow-screen.555/",
        "subforum":    "amiga-hardware-issues",
        "captured_at": 1_000_000,
    }) + "\n")
    return mirror


def test_build_pages_aggregates_posts(fixture_mirror):
    rows = [json.loads(line)
            for line in (fixture_mirror / "index.jsonl").read_text().splitlines()
            if line.strip()]
    pages = ext.build_pages(fixture_mirror, rows)
    assert len(pages) == 1
    page = pages[0]
    assert page["title"].startswith("amiga.org thread") or page["title"]
    assert page["post_id"] == 555
    assert page["page_type"] == "thread"
    assert page["source_url"].endswith(".555/")
    # Two sections — one per post.
    assert len(page["sections"]) == 2
    refdes_seen = set()
    for s in page["sections"]:
        refdes_seen.update(s["refdes"])
    assert "U175" in refdes_seen
    assert "C443" in refdes_seen


def test_build_pages_skips_threads_with_no_html(fixture_mirror, tmp_path):
    rows = [{"thread_id": "9999", "url": "https://www.amiga.org/threads/x.9999/",
             "subforum": "x", "captured_at": 0}]
    pages = ext.build_pages(fixture_mirror, rows)   # thread dir doesn't exist
    assert pages == []
