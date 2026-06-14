"""Extract amiga.org thread HTML into processed/amiga_org/posts.jsonl.

Reads the most-recent dated mirror under raw/amiga_org/<DATE>/ and
parses each thread's per-page HTML into one `Section` per post.

XenForo post markup (current as of 2026):
    <article class="message message--post" data-content="post-<post_id>">
      <div class="message-userDetails">
        <a class="username">someone</a>
      </div>
      <div class="message-content">
        <article class="message-body">
          ... plain text + quotes ...
        </article>
      </div>
    </article>

Quote blocks are stripped (we don't want corpus duplication when
quoting an earlier post).
"""
from __future__ import annotations
import dataclasses
import json
import sys
from pathlib import Path

from bs4 import BeautifulSoup

from .refdes import find_refdes, find_custom_chips, find_models

ROOT = Path(__file__).resolve().parent.parent


def latest_mirror(base: Path) -> Path:
    if not base.exists():
        raise SystemExit(f"no mirror under {base}")
    dated = sorted(d for d in base.iterdir()
                   if d.is_dir() and d.name[:4].isdigit())
    if not dated:
        raise SystemExit(f"no dated mirror under {base}")
    return dated[-1]


def parse_thread_page(html: str) -> list[dict]:
    """Return [{post_id, author, body_text}] for one thread page."""
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for art in soup.select('article.message[data-content^="post-"]'):
        data_content = art.get("data-content") or ""
        post_id = data_content.split("post-")[-1] if "post-" in data_content else ""
        author_tag = art.select_one(".username") or art.select_one(".message-name")
        author = author_tag.get_text(strip=True) if author_tag else ""
        body = art.select_one(".message-body") or art.select_one(".message-content")
        if not body:
            continue
        # Drop quoted blocks — they duplicate text from other posts.
        for blockquote in body.find_all(["blockquote", "div"], class_=lambda c: c and "bbCodeBlock" in c):
            blockquote.decompose()
        text = body.get_text(separator="\n", strip=True)
        if not text:
            continue
        posts.append({"post_id": post_id, "author": author, "body_text": text})
    return posts


def build_pages(mirror_dir: Path, index_rows: list[dict]) -> list[dict]:
    """Walk every captured thread, produce one Page per thread."""
    out: list[dict] = []
    for row in index_rows:
        tid = row["thread_id"]
        thread_dir = mirror_dir / "threads" / tid
        if not thread_dir.is_dir():
            continue
        # Aggregate post bodies across all pages of this thread.
        posts: list[dict] = []
        for page_path in sorted(thread_dir.glob("page-*.html")):
            try:
                html = page_path.read_text(errors="replace")
            except Exception:
                continue
            posts.extend(parse_thread_page(html))
        if not posts:
            continue
        # One Page per thread; one Section per post (matching EAB shape).
        sections = []
        total_refdes: dict[str, int] = {}
        total_chips:  dict[str, int] = {}
        total_models: list[str]      = []
        for i, p in enumerate(posts):
            rd = find_refdes(p["body_text"])
            ch = find_custom_chips(p["body_text"])
            mo = find_models(p["body_text"])
            sections.append({
                "heading":      f"post by {p['author']}",
                "text":         p["body_text"],
                "refdes":       dict(rd),
                "custom_chips": dict(ch),
                "models":       mo,
                "linked_pdfs":  [],
                "linked_images": [],
            })
            for k, v in rd.items():
                total_refdes[k] = total_refdes.get(k, 0) + v
            for k, v in ch.items():
                total_chips[k] = total_chips.get(k, 0) + v
            for m in mo:
                if m not in total_models:
                    total_models.append(m)
        page = {
            "source_url":         row["url"],
            "source_path":        f"raw/amiga_org/.../threads/{tid}",
            "title":              row.get("title") or f"amiga.org thread {tid}",
            "post_id":            int(tid),
            "page_type":          "thread",
            "body_text":          "\n\n".join(p["body_text"] for p in posts),
            "sections":           sections,
            "refdes_total":       total_refdes,
            "custom_chips_total": total_chips,
            "models_total":       total_models,
            "linked_pdfs":        [],
            "linked_images":      [],
        }
        out.append(page)
    return out


def main(argv: list[str] | None = None) -> int:
    argv = argv or sys.argv
    base = ROOT / "raw" / "amiga_org"
    mirror_dir = Path(argv[1]).resolve() if len(argv) > 1 else latest_mirror(base)
    index_path = mirror_dir / "index.jsonl"
    if not index_path.exists():
        raise SystemExit(f"missing {index_path}")
    index_rows = [json.loads(line) for line in index_path.read_text().splitlines() if line.strip()]
    pages = build_pages(mirror_dir, index_rows)

    out_dir = ROOT / "processed" / "amiga_org"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "posts.jsonl"
    with out_file.open("w") as fp:
        for p in pages:
            fp.write(json.dumps(p) + "\n")
    print(f"wrote {len(pages)} pages -> {out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
