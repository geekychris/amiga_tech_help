"""Pipelines for the EAB crawler.

`RawHtmlFilePipeline` is the only one wired in:

  raw/eab/<DATE>/index.jsonl                 (one row per thread)
  raw/eab/<DATE>/threads/<thread_id>/page-<N>.html

Identical layout to the original Playwright script, so
`extract/run_eab.py` doesn't need changes.

The index row is written once per thread — the first time we see any
page of it. Subsequent pages of the same thread skip the index write
but still produce their own per-page HTML file.
"""
from __future__ import annotations
import json
import time
from pathlib import Path
from threading import Lock

from .items import ThreadPageItem


class RawHtmlFilePipeline:
    def open_spider(self, spider):
        from . import settings as eab_settings
        self.out_dir = Path(eab_settings.OUT_DIR)
        self.threads_dir = self.out_dir / "threads"
        self.threads_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.out_dir / "index.jsonl"
        # We append, so a resumed crawl adds new threads without clobbering
        # what the prior run captured.
        self.index_fp = self.index_path.open("a", encoding="utf-8")
        self.lock = Lock()
        # Track which thread ids we've already emitted in this process so
        # we only write each into index.jsonl once.
        self.seen_threads: set[int] = set()
        spider.logger.info("EAB output -> %s", self.out_dir)

    def close_spider(self, spider):
        with self.lock:
            self.index_fp.flush()
            self.index_fp.close()

    def process_item(self, item: ThreadPageItem, spider):
        if not isinstance(item, ThreadPageItem):
            return item
        tid    = int(item["thread_id"])
        page_n = int(item["page_n"])
        # Per-thread dir + per-page HTML file.
        tdir = self.threads_dir / str(tid)
        tdir.mkdir(parents=True, exist_ok=True)
        html_path = tdir / f"page-{page_n}.html"
        # Skip if already on disk (resumability, no clobber).
        if not html_path.exists() or html_path.stat().st_size == 0:
            html_path.write_text(item["html"], encoding="utf-8")
        # First time we see a thread → record an index row.
        with self.lock:
            if tid not in self.seen_threads:
                self.seen_threads.add(tid)
                row = {
                    "thread_id":   tid,
                    "subforum":    item["subforum"],
                    "forum_id":    item["forum_id"],
                    "title":       item.get("title") or "",
                    "url":         item["url"],
                    "captured_at": int(item.get("captured_at") or time.time()),
                }
                self.index_fp.write(json.dumps(row) + "\n")
                self.index_fp.flush()
        return item
