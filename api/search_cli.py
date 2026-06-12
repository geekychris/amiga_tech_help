"""Quick CLI to poke at extracted records.

Examples:
    python -m api.search_cli refdes U175
    python -m api.search_cli chip Paula
    python -m api.search_cli model A4000
    python -m api.search_cli text "green screen"
    python -m api.search_cli stats
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSONL = ROOT / "processed" / "hertell" / "posts.jsonl"


def load_pages() -> list[dict]:
    if not JSONL.exists():
        raise SystemExit(f"missing {JSONL}; run extract.run_hertell first")
    return [json.loads(l) for l in JSONL.read_text(encoding="utf-8").splitlines()]


def cmd_stats(_args: list[str]) -> int:
    pages = load_pages()
    from collections import Counter
    refdes, chips, models = Counter(), Counter(), Counter()
    for p in pages:
        for k, v in p["refdes_total"].items(): refdes[k] += v
        for k, v in p["custom_chips_total"].items(): chips[k] += v
        for m in p["models_total"]: models[m] += 1
    print(f"pages:           {len(pages)}")
    print(f"sections:        {sum(len(p['sections']) for p in pages)}")
    print(f"unique refdes:   {len(refdes)}")
    print(f"unique chips:    {len(chips)}")
    print(f"unique models:   {len(models)}")
    print("\ntop 15 refdes:")
    for k, v in refdes.most_common(15):
        print(f"  {k:<6}  {v}")
    print("\ntop chips:")
    for k, v in chips.most_common():
        print(f"  {k:<14} {v}")
    print("\nmodels by page count:")
    for k, v in models.most_common():
        print(f"  {k:<8} {v}")
    return 0


def _matching_sections(pages, predicate) -> list[tuple[dict, dict]]:
    """Return (page, section) pairs where predicate(page, section) is True."""
    hits = []
    for p in pages:
        for s in p["sections"]:
            if predicate(p, s):
                hits.append((p, s))
    return hits


def _print_hits(hits: list[tuple[dict, dict]], limit: int = 10) -> None:
    if not hits:
        print("(no matches)")
        return
    for p, s in hits[:limit]:
        head = s["heading"] or "(intro)"
        print(f"  [p={p['post_id']}] {p['title'][:60]}")
        print(f"      § {head}")
        snippet = s["text"][:200].replace("\n", " ")
        print(f"      {snippet}…")
        print(f"      url: {p['source_url']}")
        print()
    if len(hits) > limit:
        print(f"  …and {len(hits) - limit} more")


def cmd_refdes(args: list[str]) -> int:
    if not args:
        raise SystemExit("usage: refdes <REFDES> (e.g. U175)")
    q = args[0].upper()
    pages = load_pages()
    hits = _matching_sections(pages, lambda p, s: q in s["refdes"])
    print(f"refdes {q}: {len(hits)} section matches")
    _print_hits(hits)
    return 0


def cmd_chip(args: list[str]) -> int:
    if not args:
        raise SystemExit("usage: chip <ChipName> (e.g. Paula)")
    q = args[0]
    pages = load_pages()
    hits = _matching_sections(
        pages, lambda p, s: q in (s.get("custom_chips") or {})
    )
    print(f"chip {q}: {len(hits)} section matches")
    _print_hits(hits)
    return 0


def cmd_model(args: list[str]) -> int:
    if not args:
        raise SystemExit("usage: model <Model> (e.g. A4000)")
    q = args[0].upper()
    pages = load_pages()
    hits = _matching_sections(pages, lambda p, s: q in (s.get("models") or []))
    print(f"model {q}: {len(hits)} section matches")
    _print_hits(hits)
    return 0


def cmd_text(args: list[str]) -> int:
    if not args:
        raise SystemExit('usage: text "phrase"')
    q = " ".join(args).lower()
    pages = load_pages()
    hits = _matching_sections(pages, lambda p, s: q in s["text"].lower())
    print(f'text "{q}": {len(hits)} section matches')
    _print_hits(hits)
    return 0


COMMANDS = {
    "stats":  cmd_stats,
    "refdes": cmd_refdes,
    "chip":   cmd_chip,
    "model":  cmd_model,
    "text":   cmd_text,
}


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in COMMANDS:
        print(__doc__)
        print("commands:", ", ".join(COMMANDS))
        return 1
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
