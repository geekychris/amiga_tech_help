"""Pipelines for the EAB crawler.

`RawHtmlFilePipeline` is the only one wired in:

  raw/eab/<DATE>/index.jsonl                 (one row per thread)
  raw/eab/<DATE>/threads/<thread_id>/page-<N>.html

Identical layout to the original Playwright script, so
`extract/run_eab.py` doesn't need changes.

Resume safety:
  - open_spider() pre-populates seen_threads from the existing
    index.jsonl so a JOBDIR-resumed run doesn't double-write.
  - close_spider() sweeps the threads dir and writes a stub row for
    any thread with HTML on disk that's still missing from index.jsonl
    (defends against the spider crashing mid-flush).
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

        self.lock = Lock()
        # Track which thread ids we've already emitted so we only write
        # each into index.jsonl once. Pre-populate from any existing
        # index.jsonl so a resumed crawl doesn't double-write rows.
        self.seen_threads: set[int] = set()
        if self.index_path.exists():
            with self.index_path.open("r", encoding="utf-8") as fp:
                for line in fp:
                    try:
                        rec = json.loads(line)
                        self.seen_threads.add(int(rec["thread_id"]))
                    except Exception:
                        pass
            if self.seen_threads:
                spider.logger.info("resumed: %d threads already in index",
                                   len(self.seen_threads))

        # We append, so a resumed crawl adds new threads without
        # clobbering what the prior run captured.
        self.index_fp = self.index_path.open("a", encoding="utf-8")
        spider.logger.info("EAB output -> %s", self.out_dir)

    def close_spider(self, spider):
        # Final sweep: any thread dir on disk that's NOT in index.jsonl
        # gets a minimal stub row so extract.run_eab will see it. This
        # rescues threads whose item flush was interrupted.
        rescued = 0
        with self.lock:
            for tdir in self.threads_dir.iterdir():
                if not tdir.is_dir():
                    continue
                try:
                    tid = int(tdir.name)
                except ValueError:
                    continue
                if tid in self.seen_threads:
                    continue
                # Anything on disk? (don't write rows for empty dirs)
                if not any(tdir.glob("page-*.html")):
                    continue
                row = {
                    "thread_id":   tid,
                    "subforum":    "",
                    "forum_id":    0,
                    "title":       "",
                    "url":         f"https://eab.abime.net/showthread.php?t={tid}",
                    "captured_at": int(time.time()),
                    "rescued":     True,
                }
                self.index_fp.write(json.dumps(row) + "\n")
                self.seen_threads.add(tid)
                rescued += 1
            self.index_fp.flush()
            self.index_fp.close()
        if rescued:
            spider.logger.info("close: rescued %d undocumented thread(s)",
                               rescued)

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
