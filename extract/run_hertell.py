"""CLI: extract Hertell mirror into processed/hertell/posts.jsonl.

Usage:
    python -m extract.run_hertell                # extracts the most recent mirror
    python -m extract.run_hertell raw/hertell/2026-06-11
"""
from __future__ import annotations
import dataclasses
import json
import sys
from pathlib import Path

from .wp_parse import iter_post_files, parse_file


def latest_mirror(base: Path) -> Path:
    dated = sorted(d for d in base.iterdir() if d.is_dir() and d.name[:4].isdigit())
    if not dated:
        raise SystemExit(f"no dated mirror under {base}")
    return dated[-1]


def main(argv: list[str]) -> int:
    repo_root = Path(__file__).resolve().parent.parent

    if len(argv) > 1:
        mirror_date_dir = Path(argv[1]).resolve()
    else:
        mirror_date_dir = latest_mirror(repo_root / "raw" / "hertell")

    mirror_host_root = mirror_date_dir / "wordpress.hertell.nu"
    if not mirror_host_root.is_dir():
        raise SystemExit(f"missing host dir {mirror_host_root}")

    out_dir = repo_root / "processed" / "hertell"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "posts.jsonl"

    # Pass 1: parse everything.
    parsed: list = []
    n_pages_skipped = 0
    for path in iter_post_files(mirror_host_root):
        page = parse_file(path, mirror_host_root)
        if page is None:
            n_pages_skipped += 1
            continue
        parsed.append(page)

    # Pass 2: dedup by post_id.
    # WordPress serves the same content at both ?p=<id> and ?page_id=<id>,
    # and wget mirrors both forms. We prefer whichever URL form matches the
    # actual post type ('post' for ?p=, 'page' for ?page_id=); on a tie we
    # keep the first parsed.
    by_id: dict[int, object] = {}
    n_dupes = 0
    for page in parsed:
        pid = page.post_id
        if pid is None:
            # No id: key by path so we still emit it once.
            by_id[hash(page.source_path)] = page
            continue
        prev = by_id.get(pid)
        if prev is None:
            by_id[pid] = page
            continue
        n_dupes += 1
        # Prefer the URL form that matches the page_type.
        prev_match = prev.page_type == "page" and "page_id=" in prev.source_url
        prev_match = prev_match or (prev.page_type == "post" and "?p=" in prev.source_url)
        page_match = page.page_type == "page" and "page_id=" in page.source_url
        page_match = page_match or (page.page_type == "post" and "?p=" in page.source_url)
        if page_match and not prev_match:
            by_id[pid] = page

    n_pages = 0
    n_sections = 0
    with out_file.open("w", encoding="utf-8") as fh:
        for page in by_id.values():
            n_pages += 1
            n_sections += len(page.sections)
            fh.write(json.dumps(dataclasses.asdict(page), ensure_ascii=False) + "\n")

    print(
        f"wrote {out_file}\n"
        f"  pages parsed:   {n_pages}\n"
        f"  sections:       {n_sections}\n"
        f"  dupes removed:  {n_dupes}\n"
        f"  files skipped:  {n_pages_skipped}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
