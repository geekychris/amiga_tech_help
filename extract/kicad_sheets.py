"""Index KiCad schematic sheets by refdes and by chip value.

For every .kicad_sch (v6+) and .sch (v5) under kicad/<board>/, extract:
  - the refdes designators on that sheet
  - the (refdes, value) pairs so chip names like "Paula" can be mapped back
    to a refdes for the chip itself (not the decoupling caps around it)

Output: processed/kicad_sheets.json

  {
    "<board_dir>": {
      "by_refdes": { "U200": [ {sheet_name, sheet_path, svg_path, model, value} ] },
      "by_chip":   { "Paula": [ {refdes, sheet_name, ...} ] }
    },
    ...
  }

The schema groups both views under each board so the API can answer
"where is U200" and "where is Paula on this board" with one file.
"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KICAD_DIR = ROOT / "kicad"
SVG_CACHE = KICAD_DIR / "_svg_cache"
OUT_PATH  = ROOT / "processed" / "kicad_sheets.json"


# KiCad 6+ (.kicad_sch) — placed symbols open with `(symbol ...)` and contain
# (property "Reference" "U100" ...) and (property "Value" "Paula" ...) blocks
# in some order, plus nested (effects ...) inside each property. Regex with
# nested parens is brittle, so we extract values inside each symbol block
# using a paren-balanced scan.
V6_SYMBOL_HEADER_RE = re.compile(r"\(symbol\b")
V6_REF_RE   = re.compile(r'\(property\s+"Reference"\s+"([A-Z][A-Z0-9_+/-]*\d{1,4})"')
V6_VALUE_RE = re.compile(r'\(property\s+"Value"\s+"([^"]*)"')

# KiCad 5 symbol fields appear in fixed order: F 0 is the reference, F 1
# is the value, immediately after one another for the same symbol.
KICAD_V5_REF_VAL_RE = re.compile(
    r'^\s*F\s+0\s+"([A-Z][A-Z0-9_+/-]*\d{1,4})".*?\n\s*F\s+1\s+"([^"]*)"',
    re.MULTILINE,
)


def _balanced_block(text: str, start: int) -> tuple[int, int]:
    """Given `text` and a `(` at start, return (start, end) just past `)`."""
    depth = 0
    i = start
    while i < len(text):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return start, i + 1
        i += 1
    return start, len(text)


# Map sheet stem → SVG location in our cache. The build script puts each
# rendered sheet at `_svg_cache/<board>/sch-<stem>/<file>.svg`. The inner
# filename matches the sheet stem (case-preserved).
def svg_path_for(board_dir: str, sheet_stem: str) -> str | None:
    sub = SVG_CACHE / board_dir / f"sch-{sheet_stem}"
    if not sub.is_dir():
        return None
    # Take the first .svg in the directory; in practice there's one per
    # hierarchical page, and we want the top-most.
    for svg in sorted(sub.glob("*.svg")):
        return str(svg.relative_to(ROOT))
    return None


def extract_refdes_values(text: str) -> dict[str, str]:
    """Return {refdes: value} for every placed symbol on a sheet.

    Value is the symbol's printed value — for an IC this is the chip name
    ("Paula", "Agnus", "74F32"); for an R/C it's the component value ("10K",
    "0.1uF"). The first-seen mapping wins on duplicates (alt-symbols).
    """
    out: dict[str, str] = {}

    # KiCad 6+ — walk each (symbol ...) block with a paren-balanced scan,
    # then find Reference and Value inside that block. We skip nested
    # `(symbol "lib:Foo")` references inside the (lib_symbols ...) section
    # by requiring the block to contain a property "Reference" match.
    for m in V6_SYMBOL_HEADER_RE.finditer(text):
        s, e = _balanced_block(text, m.start())
        block = text[s:e]
        ref = V6_REF_RE.search(block)
        if not ref:
            continue
        rd = ref.group(1).upper()
        if rd.startswith("#"):
            continue
        val = V6_VALUE_RE.search(block)
        out.setdefault(rd, (val.group(1).strip() if val else ""))

    # KiCad 5 — F0 is Reference, F1 is Value, written consecutively.
    for m in KICAD_V5_REF_VAL_RE.finditer(text):
        rd = m.group(1).upper()
        if rd.startswith("#"):
            continue
        out.setdefault(rd, m.group(2).strip())

    return out


# Canonical chip vocabulary — when the schematic value matches one of these
# (case-insensitive substring or exact), we record it under the canonical
# form so the UI's chip pills resolve. The order is "most specific first"
# so "Super Agnus" wins over "Agnus".
CHIP_VOCAB = [
    "Super Agnus", "Fat Agnus", "Agnus",
    "Super Denise", "Denise",
    "Super Buster", "Fat Buster", "Buster",
    "Paula", "Alice", "Lisa", "Akiko",
    "Gary", "Fat Gary", "Ramsey", "Amber", "Bridgette",
    "CIA", "8520",
    "Gayle", "Budgie",
]


def canonical_chip(value: str) -> str | None:
    """Return a canonical chip name if `value` matches one, else None.

    Handles common variants like:
      'PAULA'              → 'Paula'
      '8364R7-PAULA'       → 'Paula'
      'FAT_AGNUS_8375'     → 'Fat Agnus'
      'AGNUS8372'          → 'Agnus'    (no separator between letters/digits)
      '8520A-1'            → 'CIA'      (part number, not "CIA" literal)

    Importantly does NOT match 'PCMCIA' as 'CIA'.

    Match rule: the chip name must be preceded by a non-letter (or start of
    string). It may be followed by anything — including digits like the
    Commodore part number suffix.
    """
    if not value:
        return None
    v = value.upper().replace("_", " ").replace("-", " ")
    # 8520 is the CIA part number (Commodore CIA).
    if re.search(r"\b8520\b", v):
        return "CIA"
    for chip in CHIP_VOCAB:
        if chip == "8520":
            continue   # handled above
        name = chip.upper()
        # `(?<![A-Z])` ensures we're at a word start with respect to letters
        # (so 'PCMCIA' doesn't match 'CIA'), but lets a digit suffix follow
        # the name (so 'AGNUS8372' matches 'AGNUS').
        if re.search(rf"(?<![A-Z]){re.escape(name)}", v):
            return chip
    return None


def main() -> int:
    inv_path = KICAD_DIR / "_inventory.json"
    if not inv_path.exists():
        raise SystemExit("missing kicad/_inventory.json — run kicad/_inventory.py first")
    inv = json.loads(inv_path.read_text())

    out: dict[str, dict] = {}

    for board in inv["boards"]:
        board_dir = board["dir"]
        model     = board.get("model")
        sheets    = board.get("schs", [])
        if not sheets:
            continue

        by_refdes: dict[str, list[dict]] = {}
        by_chip:   dict[str, list[dict]] = {}
        sheet_count = 0

        for sh in sheets:
            sh_path = ROOT / sh["path"]
            if not sh_path.exists():
                continue
            try:
                text = sh_path.read_text(errors="replace")
            except Exception:
                continue
            rd_to_val = extract_refdes_values(text)
            if not rd_to_val:
                continue
            sheet_count += 1
            stem = sh_path.stem
            svg = svg_path_for(board_dir, stem)
            for rd, val in rd_to_val.items():
                entry = {
                    "sheet_name": stem,
                    "sheet_path": str(sh_path.relative_to(ROOT)),
                    "svg_path":   svg,
                    "model":      model,
                    "value":      val,
                }
                by_refdes.setdefault(rd, []).append(entry)
                chip = canonical_chip(val)
                if chip:
                    by_chip.setdefault(chip, []).append({
                        "refdes":     rd,
                        "sheet_name": stem,
                        "sheet_path": entry["sheet_path"],
                        "svg_path":   svg,
                        "model":      model,
                        "value":      val,
                    })

        if by_refdes:
            out[board_dir] = {"by_refdes": by_refdes, "by_chip": by_chip}
            print(f"  {board_dir:<32} {len(by_refdes):>4} refdes / "
                  f"{len(by_chip):>2} chip names across {sheet_count} sheets")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(out))
    print(f"\nwrote {OUT_PATH}  ({len(out)} boards)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
