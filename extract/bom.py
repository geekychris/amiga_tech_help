"""Per-board BOM index: refdes → value + footprint.

Walks every KiCad source file under `kicad/<board>/` (sexpr `.kicad_sch`
+ `.kicad_pcb`, legacy `.sch`) and builds a per-board map of
`{refdes: {value, footprint, sheet, source}}`. Schematics are the
primary source — values are authored there; PCB `(footprint ...)`
blocks fill in any refdes the schematic missed (or whose value lives
only in the PCB, like a hand-placed test point).

Output:
    processed/bom.json

    {
        "<board_dir>": {
            "C901":  {"value": "100nF",       "footprint": "C_0805",
                       "sheet": "audio",       "source": "sch"},
            "U175":  {"value": "MC68000FN16", "footprint": "PLCC68",
                       "sheet": "cpu",         "source": "sch"},
            "TP1":   {"value": "VCC",          "footprint": "TestPoint_1mm",
                       "sheet": null,          "source": "pcb"},
            ...
        },
        ...
    }

Re-runnable: drops the JSON file and rebuilds. Reads
`kicad/_inventory.json` for the board list + PCB/SCH file references.

This is a mechanical extraction — no LLM. See [[feedback_mechanical_extraction]].
"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KICAD_DIR = ROOT / "kicad"
OUT_PATH = ROOT / "processed" / "bom.json"


# Same paren-balanced approach as extract.kicad_sheets — KiCad sexpr nests
# unpredictably and regex with parens is brittle.
V6_SYMBOL_HEADER_RE = re.compile(r"\(symbol\b")
FOOTPRINT_HEADER_RE = re.compile(r"\(footprint\b")
V6_REF_RE   = re.compile(r'\(property\s+"Reference"\s+"([A-Z][A-Z0-9_+/-]*\d{1,4})"')
V6_VALUE_RE = re.compile(r'\(property\s+"Value"\s+"([^"]*)"')
V6_FP_RE    = re.compile(r'\(property\s+"Footprint"\s+"([^"]*)"')
# KiCad 6 (version ≤ 20221018) used `(fp_text reference "U175" ...)` and
# `(fp_text value "Paula" ...)` inside .kicad_pcb (fp_text user "${REFERENCE}"
# is a separate display field — ignore it). We use these as fallbacks
# when the modern `(property ...)` shape is missing on a footprint.
LEGACY_REF_RE   = re.compile(r'\(fp_text\s+reference\s+"?([A-Za-z][A-Za-z0-9_+/-]*)"?')
LEGACY_VALUE_RE = re.compile(r'\(fp_text\s+value\s+"([^"]*)"')
# In .kicad_pcb files, the footprint identity is the first token of the block:
#   (footprint "Library:Name" ...)
PCB_FP_NAME_RE = re.compile(r'\(footprint\s+"([^"]+)"')

# Legacy KiCad 5 .sch:
#   F 0 "U1" ...    (reference)
#   F 1 "Paula" ... (value)
#   F 2 "..." ...   (footprint)
KICAD_V5_FIELDS_RE = re.compile(
    r'^\s*F\s+0\s+"([A-Z][A-Z0-9_+/-]*\d{1,4})".*?'
    r'\n\s*F\s+1\s+"([^"]*)"(?:.*?'
    r'\n\s*F\s+2\s+"([^"]*)")?',
    re.MULTILINE | re.DOTALL,
)


def _balanced_block(text: str, start: int) -> tuple[int, int]:
    """Given `text` and a `(` at `start`, return [start, end_exclusive)."""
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


def parse_schematic(text: str) -> dict[str, dict]:
    """Return {refdes: {value, footprint}} from one .kicad_sch / .sch file."""
    out: dict[str, dict] = {}

    # KiCad 6+ paren-balanced symbol scan.
    for m in V6_SYMBOL_HEADER_RE.finditer(text):
        s, e = _balanced_block(text, m.start())
        block = text[s:e]
        ref = V6_REF_RE.search(block)
        if not ref:
            continue
        rd = ref.group(1).upper()
        if rd.startswith("#"):
            continue
        val_m = V6_VALUE_RE.search(block)
        fp_m  = V6_FP_RE.search(block)
        out.setdefault(rd, {
            "value":     (val_m.group(1).strip() if val_m else ""),
            "footprint": (fp_m.group(1).strip()  if fp_m  else ""),
        })

    # KiCad 5 — F 0 / F 1 / F 2 in order.
    for m in KICAD_V5_FIELDS_RE.finditer(text):
        rd = m.group(1).upper()
        if rd.startswith("#"):
            continue
        val = (m.group(2) or "").strip()
        fp  = (m.group(3) or "").strip()
        # Don't overwrite a previously-seen v6 hit with a (potentially less
        # complete) v5 fallback.
        if rd in out:
            cur = out[rd]
            if not cur.get("value") and val:
                cur["value"] = val
            if not cur.get("footprint") and fp:
                cur["footprint"] = fp
        else:
            out[rd] = {"value": val, "footprint": fp}

    return out


def parse_pcb(text: str) -> dict[str, dict]:
    """Return {refdes: {value, footprint}} from one .kicad_pcb file.

    Footprint identity comes from the block header `(footprint "Lib:Name" ...)`;
    value comes from `(property "Value" ...)` (KiCad 7+) or `(fp_text value
    ...)` (KiCad 6). Reference designator likewise.
    """
    out: dict[str, dict] = {}
    for m in FOOTPRINT_HEADER_RE.finditer(text):
        s, e = _balanced_block(text, m.start())
        block = text[s:e]
        ref = V6_REF_RE.search(block) or LEGACY_REF_RE.search(block)
        if not ref:
            continue
        rd = ref.group(1).upper()
        if rd.startswith("#"):
            continue
        val_m = V6_VALUE_RE.search(block) or LEGACY_VALUE_RE.search(block)
        fp_m  = PCB_FP_NAME_RE.match(block)
        out.setdefault(rd, {
            "value":     (val_m.group(1).strip() if val_m else ""),
            "footprint": (fp_m.group(1).strip()  if fp_m  else ""),
        })
    return out


def merge_into(target: dict[str, dict], src: dict[str, dict],
               sheet: str | None, source: str) -> None:
    """Merge `src` into `target` without clobbering already-populated fields.

    Schematics carry the authored values; the PCB has the authoritative
    footprint identity. We prefer first-non-empty per field so the merge
    order matters: parse_schematic first (authoritative for value), then
    parse_pcb to fill in footprint identifiers and any refdes the
    schematic missed.
    """
    for rd, fields in src.items():
        if rd not in target:
            target[rd] = {
                "value":     fields.get("value", ""),
                "footprint": fields.get("footprint", ""),
                "sheet":     sheet,
                "source":    source,
            }
            continue
        cur = target[rd]
        if not cur.get("value") and fields.get("value"):
            cur["value"] = fields["value"]
        if not cur.get("footprint") and fields.get("footprint"):
            cur["footprint"] = fields["footprint"]


def build_for_board(board: dict) -> dict[str, dict]:
    """Build the BOM map for one inventory board entry."""
    board_dir = board["dir"]
    out: dict[str, dict] = {}

    # Pass 1: schematic sheets (authoritative for values).
    for sh in board.get("schs", []):
        sh_path = ROOT / sh["path"]
        if not sh_path.exists():
            continue
        try:
            text = sh_path.read_text(errors="replace")
        except Exception:
            continue
        parsed = parse_schematic(text)
        if parsed:
            merge_into(out, parsed, sheet=sh_path.stem, source="sch")

    # Pass 2: PCB layouts (authoritative for footprint identifiers, fallback
    # for any refdes the schematic missed).
    for pcb in board.get("pcbs", []):
        pcb_path = ROOT / pcb["path"]
        if not pcb_path.exists():
            continue
        try:
            text = pcb_path.read_text(errors="replace")
        except Exception:
            continue
        parsed = parse_pcb(text)
        if parsed:
            merge_into(out, parsed, sheet=None, source="pcb")

    return out


def main(_argv: list[str] | None = None) -> int:
    inv_path = KICAD_DIR / "_inventory.json"
    if not inv_path.exists():
        raise SystemExit("missing kicad/_inventory.json — run kicad/_inventory.py first")
    inv = json.loads(inv_path.read_text())

    boards: dict[str, dict] = {}
    for b in inv.get("boards", []):
        bom = build_for_board(b)
        if bom:
            boards[b["dir"]] = bom
            n_val = sum(1 for v in bom.values() if v["value"])
            n_fp  = sum(1 for v in bom.values() if v["footprint"])
            print(f"  {b['dir']:<32} {len(bom):>4} refdes  "
                  f"({n_val} w/ value · {n_fp} w/ footprint)")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(boards))
    print(f"\nwrote {OUT_PATH}  ({len(boards)} boards)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
