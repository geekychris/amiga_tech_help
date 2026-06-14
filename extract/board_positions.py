"""Extract footprint positions from .kicad_pcb files.

Each footprint has an (at X Y [rot]) form and a (property "Reference" "U175"
...) form. We parse them with a small sexpr scanner — KiCad's format is
stable enough for this — and write per-board JSON:

  processed/board_positions.json
  {
    "<board_dir>": {
      "pcb_file":  "<relative path>",
      "viewbox":   {"x":0, "y":0, "w":<mm>, "h":<mm>},
      "refdes":    { "U175": {"x":12.34, "y":56.78}, ... }
    },
    ...
  }

The viewbox lets the viewer translate mm → SVG pixels (the kicad-cli SVGs
encode the board at 1:1 mm with `--fit-page-to-board`).
"""
from __future__ import annotations
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# KiCad 6+ uses (footprint ...); KiCad 5 uses (module ...). Both have an
# `(at X Y [rot])` at the top of the block and a reference designator that
# we read from `(property "Reference" "U7" ...)` (v6+) or
# `(fp_text reference U7 ...)` or `(fp_text reference "U7" ...)` (v5).
FOOTPRINT_HEADER_RE = re.compile(r"\((?:footprint|module)\b")
AT_RE   = re.compile(r"\(at\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)")
REF_RE  = re.compile(r'\(property\s+"Reference"\s+"([^"]+)"')
# Quoted or unquoted reference (v5 sometimes writes unquoted names).
LEGACY_REF_RE = re.compile(r'\(fp_text\s+reference\s+"?([A-Za-z][A-Za-z0-9_+/-]*)"?')
# Board outline rough bounding box: pull all (xy ...) coords inside the
# (gr_line ...) on Edge.Cuts. We over-include and use the extents.
GR_LINE_EDGE_RE = re.compile(
    r"\(gr_line\b[^)]*?\(start\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*\)"
    r"\s*\(end\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s*\)"
    r"[^)]*?\(layer\s+\"Edge\.Cuts\"\s*\)"
)


def _balanced_block(text: str, start: int) -> tuple[int, int]:
    """Given `text` and a `(` at start, return (start, end) where end is
    the index just past the matching `)`."""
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


def parse_board(pcb_path: Path) -> dict:
    """Extract per-refdes positions and a board bounding box."""
    text = pcb_path.read_text(errors="replace")

    refdes_xy: dict[str, dict] = {}

    for m in FOOTPRINT_HEADER_RE.finditer(text):
        s, e = _balanced_block(text, m.start())
        block = text[s:e]
        at = AT_RE.search(block)
        if not at:
            continue
        x, y = float(at.group(1)), float(at.group(2))
        ref = REF_RE.search(block) or LEGACY_REF_RE.search(block)
        if not ref:
            continue
        rd = ref.group(1)
        # Skip ground/unrouted placeholders.
        if not rd or rd.startswith("#"):
            continue
        # Multiple footprints can share a refdes (mirror, alt-footprint); keep
        # the first occurrence — usually the primary placement.
        refdes_xy.setdefault(rd, {"x": round(x, 3), "y": round(y, 3)})

    # Approximate viewbox from Edge.Cuts geometry.
    xs: list[float] = []
    ys: list[float] = []
    for em in GR_LINE_EDGE_RE.finditer(text):
        xs.extend([float(em.group(1)), float(em.group(3))])
        ys.extend([float(em.group(2)), float(em.group(4))])
    if xs and ys:
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        viewbox = {"x": round(x0, 3), "y": round(y0, 3),
                   "w": round(x1 - x0, 3), "h": round(y1 - y0, 3)}
    else:
        # Fallback: compute from refdes extents.
        if refdes_xy:
            xs = [p["x"] for p in refdes_xy.values()]
            ys = [p["y"] for p in refdes_xy.values()]
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            pad = 10.0
            viewbox = {"x": round(x0 - pad, 3), "y": round(y0 - pad, 3),
                       "w": round((x1 - x0) + 2 * pad, 3),
                       "h": round((y1 - y0) + 2 * pad, 3)}
        else:
            viewbox = {"x": 0, "y": 0, "w": 0, "h": 0}

    return {"refdes": refdes_xy, "viewbox": viewbox}


def main() -> int:
    inv = json.loads((ROOT / "kicad" / "_inventory.json").read_text())
    out: dict[str, dict] = {}
    for board in inv["boards"]:
        # A board dir may contain several PCBs (e.g. main board + daughter
        # cards). board_positions.json indexes by board dir alone, so we
        # keep the PCB with the most refdes — that's the "main" board for
        # the cross-reference lookup. Sub-PCBs render fine in KiCanvas
        # (which parses the .kicad_pcb directly) and only lose the refdes
        # jump-to-position helper.
        best: tuple[int, dict] | None = None
        for pcb in board.get("pcbs", []):
            pcb_path = ROOT / pcb["path"]
            if not pcb_path.exists():
                continue
            try:
                rec = parse_board(pcb_path)
            except Exception as e:
                print(f"  skipped {pcb_path}: {e}")
                continue
            if not rec["refdes"]:
                continue
            entry = {
                "pcb_file":  str(pcb_path.relative_to(ROOT)),
                "viewbox":   rec["viewbox"],
                "refdes":    rec["refdes"],
            }
            n = len(rec["refdes"])
            if best is None or n > best[0]:
                best = (n, entry)
        if best is not None:
            out[board["dir"]] = best[1]
            print(f"  {board['dir']:<32} {best[0]:>4} refdes  "
                  f"viewbox {best[1]['viewbox']['w']:.1f}×{best[1]['viewbox']['h']:.1f} mm "
                  f"({Path(best[1]['pcb_file']).name})")

    out_path = ROOT / "processed" / "board_positions.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2))
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
