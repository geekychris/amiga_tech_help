"""Seed the Chip nodes — Amiga custom + support silicon.

`aliases` capture every nickname / variant code our corpus uses so
that document mentions can later be resolved to a single chip
identity ("Fat Agnus" = "8372A" = "8372" = "Agnus" on A500+/A2000).
"""

from __future__ import annotations

from typing import Dict, List

from .client import Gravel, wait_for
from .embed import embed_many

CHIPS: List[Dict] = [
    # ----- custom chipset (OCS / ECS / AGA) -----
    {
        "key": "8361",
        "label": "Agnus (OCS, 512KB)",
        "aliases": ["Agnus", "8361"],
        "package": "DIP48",
        "description": "Original OCS Agnus: address generator + blitter + copper, 512 KB chip RAM. Found on A1000 and early A500.",
    },
    {
        "key": "8370",
        "label": "Fat Agnus (OCS, 512KB)",
        "aliases": ["Fat Agnus", "8370"],
        "package": "PLCC84",
        "description": "OCS Fat Agnus, PLCC84. 512 KB chip RAM ceiling. A500 rev 5 and early A2000.",
    },
    {
        "key": "8372A",
        "label": "Fat Agnus (ECS, 1MB)",
        "aliases": ["Fat Agnus", "8372", "8372A", "Agnus"],
        "package": "PLCC84",
        "description": "ECS Fat Agnus, addresses 1 MB chip RAM. A500+, A2000 rev 6.x, A3000 (variant).",
    },
    {
        "key": "8375",
        "label": "Fatter Agnus (ECS, 2MB)",
        "aliases": ["Fatter Agnus", "8375"],
        "package": "PLCC84",
        "description": "ECS Agnus addressing 2 MB chip RAM. A500+, A600.",
    },
    {
        "key": "8364",
        "label": "Paula",
        "aliases": ["Paula", "8364"],
        "package": "DIP48",
        "description": "Audio + floppy + serial. Same silicon across OCS/ECS/AGA generations.",
    },
    {
        "key": "8362",
        "label": "Denise (OCS)",
        "aliases": ["Denise", "8362"],
        "package": "DIP48",
        "description": "OCS video output. 32-colour HAM6.",
    },
    {
        "key": "8373",
        "label": "Super Denise (ECS)",
        "aliases": ["Super Denise", "Denise", "8373"],
        "package": "DIP48",
        "description": "ECS video output. Adds productivity / SuperHires modes.",
    },
    {
        "key": "4203",
        "label": "Lisa (AGA)",
        "aliases": ["Lisa", "4203"],
        "package": "PLCC84",
        "description": "AGA video output. 24-bit palette, 256-colour chunky modes via copper.",
    },
    {
        "key": "4202",
        "label": "Alice (AGA)",
        "aliases": ["Alice", "4202"],
        "package": "PLCC84",
        "description": "AGA Agnus replacement. 2 MB chip RAM, 32-bit blitter path.",
    },
    {
        "key": "8520",
        "label": "CIA 8520",
        "aliases": ["CIA", "8520", "8520A", "Cia"],
        "package": "DIP40",
        "description": "Complex Interface Adapter. Two per board (timers, parallel, keyboard, mouse, drive control).",
    },
    # ----- big chips -----
    {
        "key": "68000",
        "label": "Motorola 68000",
        "aliases": ["68000", "MC68000"],
        "package": "DIP64",
        "description": "Original 16/32-bit CPU. A1000, A500, A2000, A600.",
    },
    {
        "key": "68EC020",
        "label": "Motorola 68EC020",
        "aliases": ["68EC020", "EC020", "MC68EC020"],
        "package": "PLCC68",
        "description": "32-bit CPU, no MMU. A1200, CD32.",
    },
    {
        "key": "68030",
        "label": "Motorola 68030",
        "aliases": ["68030", "MC68030"],
        "package": "PGA",
        "description": "A3000 standard CPU. A4000/30 option.",
    },
    {
        "key": "68040",
        "label": "Motorola 68040",
        "aliases": ["68040", "MC68040"],
        "package": "PGA",
        "description": "A4000/40 standard CPU. Higher-spec accelerators.",
    },
    # ----- glue / chipset support -----
    {
        "key": "BUSTER",
        "label": "Buster",
        "aliases": ["Buster", "U900"],
        "package": "PLCC52",
        "description": "Zorro II bus controller on A2000 and A3000.",
    },
    {
        "key": "GARY",
        "label": "Gary",
        "aliases": ["Gary"],
        "package": "DIP48",
        "description": "Address decode + interrupt prioritisation. A500/A2000.",
    },
    {
        "key": "FAT_GARY",
        "label": "Fat Gary",
        "aliases": ["Fat Gary"],
        "package": "PLCC84",
        "description": "Address decode for ECS+ boards (A3000, A4000).",
    },
    {
        "key": "RAMSEY",
        "label": "Ramsey",
        "aliases": ["Ramsey"],
        "package": "PLCC68",
        "description": "DRAM controller (fast RAM). A3000, A4000.",
    },
    {
        "key": "FAT_BUDGIE",
        "label": "Budgie",
        "aliases": ["Budgie"],
        "package": "PLCC84",
        "description": "32-bit bus controller. A1200 (gate array)",
    },
    {
        "key": "AKIKO",
        "label": "Akiko",
        "aliases": ["Akiko"],
        "package": "QFP160",
        "description": "C-to-P (chunky-to-planar) + CDROM controller. CD32-only.",
    },
    {
        "key": "FAT_CIA",
        "label": "Gayle",
        "aliases": ["Gayle"],
        "package": "PLCC84",
        "description": "IDE + PCMCIA controller. A1200, A600.",
    },
    {
        "key": "BRIDGETTE",
        "label": "Bridgette",
        "aliases": ["Bridgette"],
        "package": "PLCC52",
        "description": "Bus arbiter on the A3000/A4000 (replaces Buster role).",
    },
]


def run(g: Gravel) -> None:
    print(f"chips: upserting {len(CHIPS)}")
    descriptions = [c.pop("description") for c in CHIPS]
    print("chips: computing embeddings via Ollama")
    embeddings = embed_many(descriptions, log_every=5)
    for chip, vec in zip(CHIPS, embeddings):
        chip["embedding"] = vec
        g.upsert_node("Chip", chip)
    print(f"chips: done ({g.stats()['nodes']['Chip']} present)")


if __name__ == "__main__":
    run(wait_for())
