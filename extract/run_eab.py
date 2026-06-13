"""Extract EAB thread HTML into processed/eab/posts.jsonl.

Reads the mirror written by `python -m crawl.eab_playwright`:

    raw/eab/<YYYY-MM-DD>/threads/<thread_id>/page-N.html
    raw/eab/<YYYY-MM-DD>/index.jsonl

Walks every thread page, pulls per-post bodies out of the vBulletin HTML,
and writes processed/eab/posts.jsonl in the same shape as the hertell
output so api.db can ingest it without code changes.

Output records per thread:
    {
      "source_url":  "https://eab.abime.net/showthread.php?t=12345",
      "post_id":     12345,                # thread id (used as the corpus key)
      "title":       "...",
      "page_type":   "thread",
      "body_text":   concatenation of every post in the thread,
      "sections":    [{"heading": "<author> · #N", "text": "..."}],
    }

We treat one whole thread as one "section group" and each forum post as a
section. That keeps the existing per-section refdes/chip extraction
working — every section gets independently scanned for U175 etc.
"""
from __future__ import annotations
import dataclasses
import json
import re
import sys
from collections import Counter
from pathlib import Path

from bs4 import BeautifulSoup

from .refdes import REFDES_RE, CUSTOM_CHIPS, find_models


ROOT = Path(__file__).resolve().parent.parent


@dataclasses.dataclass
class Post:
    author:   str
    number:   int        # 1-based # within thread
    body:     str


def parse_thread_page(html: str) -> list[Post]:
    """Pull individual posts out of one vBulletin showthread.php page.

    vBulletin post structure (4.x): each post lives in
        <div id="post_message_<post_db_id>" class="...">  body markup  </div>
    The author is in a nearby <a class="username"> within the same row.
    Post numbers come from a small link "#1", "#2" etc.
    """
    soup = BeautifulSoup(html, "lxml")
    posts: list[Post] = []
    bodies = soup.select("div[id^='post_message_']")
    for div in bodies:
        # The post number link is usually within the parent table row.
        parent = div
        for _ in range(8):
            parent = parent.parent if parent and parent.parent else parent
        text = div.get_text("\n", strip=True)
        if not text:
            continue
        # Find author within the same table block — look upward for a
        # <a class="bigusername"> or <a class="username">.
        author = ""
        node = div
        for _ in range(12):
            if node is None: break
            a = node.find("a", class_=re.compile(r"(bigusername|username)"))
            if a:
                author = a.get_text(strip=True)
                break
            node = node.parent
        # Post number — look for "#NNN" link near the body.
        number = len(posts) + 1
        node = div
        for _ in range(12):
            if node is None: break
            m = node.find("a", string=re.compile(r"^#\d+$"))
            if m:
                try:
                    number = int(m.get_text(strip=True).lstrip("#"))
                    break
                except ValueError:
                    pass
            node = node.parent
        posts.append(Post(author=author or "anon", number=number, body=text))
    return posts


def _section_record(text: str) -> dict:
    """Per-section refdes / chip / model tally — same shape hertell uses."""
    refdes = Counter()
    for m in REFDES_RE.finditer(text):
        refdes[f"{m.group(1).upper()}{m.group(2)}"] += 1
    chips = Counter()
    for chip in CUSTOM_CHIPS:
        cnt = len(re.findall(rf"\b{re.escape(chip)}\b", text, re.IGNORECASE))
        if cnt:
            chips[chip] += cnt
    return {
        "refdes": dict(refdes),
        "chips":  dict(chips),
        "models": find_models(text),
        "pdfs":   [],
    }


def main(argv: list[str]) -> int:
    base = ROOT / "raw" / "eab"
    if not base.is_dir():
        raise SystemExit(f"no EAB mirror at {base} — run crawl/eab_playwright.py first")
    dated = sorted(d for d in base.iterdir() if d.is_dir() and d.name[:4].isdigit())
    if not dated:
        raise SystemExit(f"no dated mirror under {base}")
    mirror = Path(argv[1]).resolve() if len(argv) > 1 else dated[-1]

    threads_root = mirror / "threads"
    index_path   = mirror / "index.jsonl"
    if not threads_root.is_dir() or not index_path.is_file():
        raise SystemExit(f"{mirror} doesn't look like an EAB mirror")

    out_dir = ROOT / "processed" / "eab"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "posts.jsonl"

    written = 0
    with open(out_file, "w", encoding="utf-8") as out:
        for line in open(index_path, encoding="utf-8"):
            rec = json.loads(line)
            tid = rec["thread_id"]
            tdir = threads_root / str(tid)
            if not tdir.is_dir():
                continue
            page_files = sorted(tdir.glob("page-*.html"),
                                key=lambda p: int(p.stem.split('-')[1]))
            posts: list[Post] = []
            for pf in page_files:
                try:
                    html = pf.read_text(encoding="utf-8")
                except Exception:
                    continue
                posts.extend(parse_thread_page(html))
            if not posts:
                continue
            # Build the section list — one section per post.
            sections = []
            full_body = []
            for p in posts:
                sec = {"heading": f"{p.author} · #{p.number}",
                       "text":    p.body,
                       **_section_record(p.body)}
                sections.append(sec)
                full_body.append(p.body)
            doc = {
                "source_url":  rec["url"],
                "source_path": str(tdir.relative_to(ROOT)),
                "title":       rec["title"],
                "post_id":     tid,
                "page_type":   "thread",
                "body_text":   "\n\n".join(full_body),
                "sections":    sections,
            }
            out.write(json.dumps(doc) + "\n")
            written += 1

    print(f"wrote {out_file}  ({written} thread(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
