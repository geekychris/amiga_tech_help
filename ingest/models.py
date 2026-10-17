"""Seed the Model nodes.

Curated from public Amiga history: ship year is the original release.
Variant boards (rev numbers, A4000T, A4000CR) collapse into the family
key — refdes belongs to the board, not the variant.
"""

from __future__ import annotations

from typing import Dict, List

from .client import Gravel, wait_for

MODELS: List[Dict] = [
    {"key": "A1000", "label": "Amiga 1000", "year": 1985},
    {"key": "A500",  "label": "Amiga 500",  "year": 1987},
    {"key": "A2000", "label": "Amiga 2000", "year": 1987},
    {"key": "A3000", "label": "Amiga 3000", "year": 1990},
    {"key": "A600",  "label": "Amiga 600",  "year": 1992},
    {"key": "A1200", "label": "Amiga 1200", "year": 1992},
    {"key": "A4000", "label": "Amiga 4000", "year": 1992},
    {"key": "CD32",  "label": "Amiga CD32", "year": 1993},
    {"key": "A4000T","label": "Amiga 4000T", "year": 1994},
]


def run(g: Gravel) -> None:
    print(f"models: upserting {len(MODELS)}")
    for m in MODELS:
        g.upsert_node("Model", m)
    print(f"models: done ({g.stats()['nodes']['Model']} present)")


if __name__ == "__main__":
    run(wait_for())
