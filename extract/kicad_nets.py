"""Per-board net graph: which refdes/pads share which net.

Parses `.kicad_pcb` files. KiCad sexpr PCBs carry both the net dictionary
and the per-pad net assignment, so no netlister round-trip is needed.

Source structure:
    (net 0 "")
    (net 39 "GND")
    (net 210 "DRD8")
    ...
    (footprint "Library:Name" ...
      (property "Reference" "U400" ...)
      (pad "12" smd rect (at ...) (net 210 "DRD8"))
      (pad "13" ...                (net 39 "GND"))
      ...
    )

Output: processed/nets.json

  {
    "<board_dir>": {
      "pcb_file":  "kicad/<board>/.../board.kicad_pcb",
      "nets":     { "DRD8": [{ "refdes": "U400", "pad": "12" }, ...] },
      "by_refdes": {
         "U400": { "12": "DRD8", "13": "GND", ... }, ...
      }
    },
    ...
  }

Used by:
  - /api/net/{board}/{net} — list every pin on a named net
  - /api/connected/{board}/{refdes} — list every pin/net for one refdes
  - advise() prompt — when the symptom mentions a refdes, the top nets
    that touch it are included as ground truth.

Net 0 (the "" net) is dropped — those are unrouted pads.
"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KICAD_DIR = ROOT / "kicad"
OUT_PATH  = ROOT / "processed" / "nets.json"

# Top-level net dictionary entries: `(net <id> "<name>")` — both quoted.
NET_DEF_RE = re.compile(r'\(net\s+(\d+)\s+"([^"]*)"\s*\)')
# Footprint block header.
FOOTPRINT_HEADER_RE = re.compile(r"\(footprint\b")
# Reference designator inside a footprint block. KiCad 7+ uses `(property
# "Reference" "U175" ...)`; KiCad 6 (versions ≤ 20221018) uses
# `(fp_text reference "U175" ...)` instead. We try the modern form first,
# then fall back. Legacy form allows lowercase prefix (the regex used by
# extract.board_positions does the same, intentionally permissive).
REF_RE        = re.compile(r'\(property\s+"Reference"\s+"([A-Z][A-Z0-9_+/-]*\d{1,4})"')
LEGACY_REF_RE = re.compile(r'\(fp_text\s+reference\s+"?([A-Za-z][A-Za-z0-9_+/-]*)"?')
# Pad block header: `(pad "12" smd rect ...)`. We capture just the pad name.
PAD_HEADER_RE = re.compile(r'\(pad\s+"([^"]+)"\s')
# Pad's net assignment: `(net 210 "DRD8")`. Within a pad block this appears
# at most once — we only need the name.
PAD_NET_RE = re.compile(r'\(net\s+\d+\s+"([^"]*)"\s*\)')


def _balanced_block(text: str, start: int) -> tuple[int, int]:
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


def parse_pcb(text: str) -> dict:
    """Return {"nets": {netname: [{refdes, pad}, ...]},
              "by_refdes": {refdes: {pad: netname}}}."""
    by_refdes: dict[str, dict[str, str]] = {}
    nets:      dict[str, list[dict]]     = {}

    for fm in FOOTPRINT_HEADER_RE.finditer(text):
        f_s, f_e = _balanced_block(text, fm.start())
        block = text[f_s:f_e]
        ref_m = REF_RE.search(block) or LEGACY_REF_RE.search(block)
        if not ref_m:
            continue
        rd = ref_m.group(1).upper()
        if rd.startswith("#"):
            continue
        # Walk pad blocks inside this footprint.
        for pm in PAD_HEADER_RE.finditer(block):
            p_s, p_e = _balanced_block(block, pm.start())
            pad_block = block[p_s:p_e]
            pad_name = pm.group(1)
            net_m = PAD_NET_RE.search(pad_block)
            if not net_m:
                continue   # unassigned pad
            net_name = net_m.group(1)
            if not net_name:
                continue   # the "" net is unrouted — skip
            by_refdes.setdefault(rd, {})[pad_name] = net_name
            nets.setdefault(net_name, []).append(
                {"refdes": rd, "pad": pad_name})

    # Keep nets in the order they appeared so the JSON is diff-friendly.
    return {"nets": nets, "by_refdes": by_refdes}


def build_for_board(board: dict) -> dict | None:
    """Build the net graph for one inventory board.

    A board with multiple PCBs uses the same heuristic as
    board_positions: pick the PCB with the most refdes (the "main board"
    for cross-source lookup).
    """
    best: tuple[int, dict, Path] | None = None
    for pcb in board.get("pcbs", []):
        pcb_path = ROOT / pcb["path"]
        if not pcb_path.exists():
            continue
        try:
            text = pcb_path.read_text(errors="replace")
        except Exception:
            continue
        rec = parse_pcb(text)
        n = len(rec["by_refdes"])
        if not n:
            continue
        if best is None or n > best[0]:
            best = (n, rec, pcb_path)
    if best is None:
        return None
    n, rec, pcb_path = best
    return {
        "pcb_file":  str(pcb_path.relative_to(ROOT)),
        "nets":      rec["nets"],
        "by_refdes": rec["by_refdes"],
    }


def main(_argv: list[str] | None = None) -> int:
    inv_path = KICAD_DIR / "_inventory.json"
    if not inv_path.exists():
        raise SystemExit("missing kicad/_inventory.json — run kicad/_inventory.py first")
    inv = json.loads(inv_path.read_text())

    out: dict[str, dict] = {}
    for b in inv.get("boards", []):
        rec = build_for_board(b)
        if rec is None:
            continue
        out[b["dir"]] = rec
        n_refdes = len(rec["by_refdes"])
        n_nets   = len(rec["nets"])
        n_conn   = sum(len(v) for v in rec["nets"].values())
        print(f"  {b['dir']:<32} {n_refdes:>4} refdes · {n_nets:>4} nets · "
              f"{n_conn:>5} pin-connections "
              f"({Path(rec['pcb_file']).name})")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(out))
    print(f"\nwrote {OUT_PATH}  ({len(out)} boards)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
