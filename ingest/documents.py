"""Push corpus sections from `knowledge.sqlite` into Gravel as Document nodes.

Each row in `sections` becomes one Document node keyed by
`<source>:<section_id>`. Tag fields collected from the existing
`section_models`, `section_refdes`, and `section_chips` edge tables
let us emit `applies_to` and `mentions_chip` edges in the same pass.

Embeddings come from Ollama (`nomic-embed-text`); we cache by sha1
of the section text so re-running this script is cheap.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Dict, List

from .chips import CHIPS
from .client import Gravel, GravelError, wait_for
from .embed import embed

DB = Path("processed/knowledge.sqlite")

# Char ceiling for what we send to Ollama (and store as `text`). Long
# sections like the A4000 Hardware index are ~1800 chars; we keep the
# first 4000 to stay under most embed-model context windows.
MAX_TEXT = 4000


def _alias_index() -> Dict[str, str]:
    out: Dict[str, str] = {}
    for chip in CHIPS:
        for alias in chip.get("aliases", []) + [chip["label"], chip["key"]]:
            out[alias.lower()] = chip["key"]
    return out


def run(g: Gravel, limit: int | None = None) -> None:
    if not DB.exists():
        print(f"documents: {DB} missing — skipping")
        return
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    aliases = _alias_index()

    rows = conn.execute(
        """
        SELECT s.id, s.source_url, s.title, s.heading, s.text, src.name AS source_name
        FROM sections s
        JOIN sources src ON src.id = s.source_id
        ORDER BY s.id
        """
    ).fetchall()
    if limit:
        rows = rows[:limit]
    print(f"documents: ingesting {len(rows)} sections")
    t0 = time.time()
    applies = mentions = 0

    for i, row in enumerate(rows, 1):
        sid = row["id"]
        text = (row["text"] or "")[:MAX_TEXT]
        key = f"{row['source_name']}:{sid}"

        # Models referenced.
        models = [
            r[0]
            for r in conn.execute(
                "SELECT model FROM section_models WHERE section_id = ?", (sid,)
            )
        ]

        # Chips referenced — pull the chip name and resolve via alias.
        chip_keys: List[str] = []
        for (chip_name,) in conn.execute(
            "SELECT chip FROM section_chips WHERE section_id = ?", (sid,)
        ):
            ck = aliases.get((chip_name or "").lower())
            if ck and ck not in chip_keys:
                chip_keys.append(ck)

        # Embed.
        try:
            vec = embed(text)
        except Exception as e:
            print(f"  warn: embed failed for section {sid}: {e}")
            vec = None

        fields = {
            "key": key,
            "title": row["title"] or "",
            "text": text,
            "source": row["source_name"],
            "url": row["source_url"],
        }
        if models:
            fields["models"] = models
        if vec:
            fields["embedding"] = vec
        try:
            g.upsert_node("Document", fields)
        except GravelError as e:
            print(f"  warn: doc upsert failed for {key}: {e}")
            continue

        for m in models:
            try:
                g.upsert_edge(
                    "applies_to",
                    ("Document", key),
                    ("Model", m),
                )
                applies += 1
            except GravelError:
                pass

        for ck in chip_keys:
            try:
                g.upsert_edge(
                    "mentions_chip",
                    ("Document", key),
                    ("Chip", ck),
                )
                mentions += 1
            except GravelError:
                pass

        if i % 25 == 0:
            print(f"  {i}/{len(rows)} ({(time.time()-t0)/i:.2f} s/each)")

    s = g.stats()["nodes"]
    print(
        f"documents: done. Document={s['Document']} "
        f"applies_to+={applies} mentions_chip+={mentions}"
    )


if __name__ == "__main__":
    n = int(os.environ.get("LIMIT", "0")) or None
    run(wait_for(), limit=n)
