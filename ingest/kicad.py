"""Push KiCad-derived data into Gravel.

Inputs (all already produced by `extract/`):
  - processed/board_positions.json   refdes → (x_mm, y_mm) per board
  - processed/kicad_sheets.json      refdes → [{sheet, value, model}], by_chip
  - processed/nets.json              net → [{refdes, pad}] per board

Outputs (Gravel):
  - RefdesSlot         one per (board, refdes)
  - Net                one per (board, net_name)
  - located_at         RefdesSlot -> Chip (when value/by_chip resolves)
  - connected_via      RefdesSlot -> Net (with pin = pad)

Board name → Model mapping is fixed here since the data files don't
carry it directly.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .chips import CHIPS
from .client import Gravel, wait_for

# Boards we know how to map to a single Model.
BOARD_MODEL = {
    "amiga2000-rev6.2": "A2000",
    "ramixx500": "A500",
    "reamiga-3000": "A3000",
    "a600reborn": "A600",
    "a4000-acill": "A4000",
    # CD32 controller + bleullama + a4091 don't have a clean 1:1 Model;
    # skip until they earn their own treatment.
}

PROCESSED = Path("processed")


def _load(name: str) -> dict:
    p = PROCESSED / name
    if not p.exists():
        print(f"  ({p} missing — skipping that pass)")
        return {}
    return json.loads(p.read_text())


def _alias_index() -> Dict[str, str]:
    """Lower-case alias / nickname → chip key.

    Same aliases the Chip nodes already carry, flipped into a lookup
    table. Used to resolve KiCad `value` fields like "Fat Agnus" or
    "Paula" to a Chip identity.
    """
    out: Dict[str, str] = {}
    for chip in CHIPS:
        key = chip["key"]
        for alias in chip.get("aliases", []) + [chip["label"], key]:
            out[alias.lower()] = key
    return out


def _resolve_chip(value: Optional[str], aliases: Dict[str, str]) -> Optional[str]:
    if not value:
        return None
    v = value.lower().strip()
    if v in aliases:
        return aliases[v]
    # Some KiCad values prefix with manufacturer ("MOS 8520") or wrap
    # in package suffix ("8372A_PLCC84"). Try a coarse fuzzy match.
    for alias, key in aliases.items():
        if alias in v or v in alias:
            return key
    return None


def run(g: Gravel) -> None:
    bp = _load("board_positions.json")
    sheets = _load("kicad_sheets.json")
    nets = _load("nets.json")
    aliases = _alias_index()

    slot_count = 0
    located_at_count = 0
    net_count = 0
    connected_via_count = 0

    for board, model in BOARD_MODEL.items():
        if board not in bp:
            print(f"  {board}: not in board_positions — skipping")
            continue
        positions: Dict[str, dict] = bp[board].get("refdes", {})
        board_sheets = sheets.get(board, {}).get("by_refdes", {})

        # ---- RefdesSlot nodes + located_at edges ----
        chip_lookup_hits = 0
        for refdes, xy in positions.items():
            slot_key = f"{model}:{refdes}"
            meta = (board_sheets.get(refdes) or [{}])[0]
            slot_fields = {
                "key": slot_key,
                "board": board,
                "refdes": refdes,
            }
            if meta.get("sheet_name"):
                slot_fields["sheet"] = meta["sheet_name"]
            if isinstance(xy, dict):
                if "x" in xy:
                    slot_fields["x_mm"] = float(xy["x"])
                if "y" in xy:
                    slot_fields["y_mm"] = float(xy["y"])
            g.upsert_node("RefdesSlot", slot_fields)
            slot_count += 1

            chip_key = _resolve_chip(meta.get("value"), aliases)
            if chip_key:
                g.upsert_edge(
                    "located_at",
                    ("RefdesSlot", slot_key),
                    ("Chip", chip_key),
                    {"confidence": 1.0, "source": "kicad"},
                )
                located_at_count += 1
                chip_lookup_hits += 1

        # by_chip is the curated chip-name index — pull those too for
        # the chips whose KiCad value field wasn't enough.
        for chip_name, refdes_list in sheets.get(board, {}).get("by_chip", {}).items():
            chip_key = _resolve_chip(chip_name, aliases)
            if not chip_key:
                continue
            for entry in refdes_list:
                refdes = entry.get("refdes") if isinstance(entry, dict) else entry
                if not refdes:
                    continue
                slot_key = f"{model}:{refdes}"
                try:
                    g.upsert_edge(
                        "located_at",
                        ("RefdesSlot", slot_key),
                        ("Chip", chip_key),
                        {"confidence": 1.0, "source": "kicad-by-chip"},
                    )
                    located_at_count += 1
                except Exception as e:
                    # RefdesSlot might not exist if it had no position
                    # entry — skip silently.
                    pass

        # ---- Net nodes + connected_via edges ----
        board_nets = nets.get(board, {}).get("nets", {})
        for net_name, pins in board_nets.items():
            net_key = f"{model}:{net_name}"
            g.upsert_node(
                "Net",
                {"key": net_key, "board": board, "name": net_name},
            )
            net_count += 1
            for pin in pins:
                refdes = pin.get("refdes")
                pad = pin.get("pad") or pin.get("pin")
                if not refdes:
                    continue
                slot_key = f"{model}:{refdes}"
                try:
                    g.upsert_edge(
                        "connected_via",
                        ("RefdesSlot", slot_key),
                        ("Net", net_key),
                        {"pin": str(pad)} if pad is not None else {},
                    )
                    connected_via_count += 1
                except Exception:
                    pass

        print(
            f"  {board} ({model}): {len(positions)} slots, "
            f"{chip_lookup_hits} chip-link hits, {len(board_nets)} nets"
        )

    print(
        f"kicad: {slot_count} RefdesSlot upserts, {located_at_count} located_at, "
        f"{net_count} nets, {connected_via_count} connected_via"
    )
    s = g.stats()["nodes"]
    print(f"  totals: RefdesSlot={s['RefdesSlot']} Net={s['Net']}")


if __name__ == "__main__":
    run(wait_for())
