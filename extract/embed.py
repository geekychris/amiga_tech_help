"""Embed all sections with Ollama's nomic-embed-text and persist to SQLite.

Adds a `section_embeddings` table (rowid → 768-float blob) to the knowledge
DB. Cosine similarity is computed in Python at query time — for our corpus
size (78 sections, growing to a few thousand with EAB) this is fine; no
need for sqlite-vec yet.

Run AFTER `python -m api.db` rebuilds the knowledge DB:
    python -m extract.embed
"""
from __future__ import annotations
import json
import os
import struct
import sys
import urllib.request
import urllib.error
from pathlib import Path

from api.db import connect, DB_PATH

ROOT = Path(__file__).resolve().parent.parent

# Same env vars as api/llm.py so the setup container embeds against the
# Ollama the server queries (spark.local in docker-compose), not whatever
# happens to be on the host's loopback.
OLLAMA_URL   = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/embeddings"
EMBED_MODEL  = os.environ.get("EMBED_MODEL", "nomic-embed-text")
EMBED_DIM    = 768


def _ollama_embed(text: str) -> list[float]:
    body = json.dumps({"model": EMBED_MODEL, "prompt": text}).encode()
    req = urllib.request.Request(
        OLLAMA_URL, data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read())
    except urllib.error.URLError as e:
        raise SystemExit(
            f"Cannot reach Ollama at {OLLAMA_URL}: {e}\n"
            "Make sure `ollama serve` is running and `ollama pull "
            f"{EMBED_MODEL}` has finished."
        )
    vec = data.get("embedding")
    if not vec or len(vec) != EMBED_DIM:
        raise SystemExit(f"unexpected embedding dim: {len(vec) if vec else 0}")
    return vec


def _pack(vec: list[float]) -> bytes:
    return struct.pack(f"{EMBED_DIM}f", *vec)


def _unpack(b: bytes) -> list[float]:
    return list(struct.unpack(f"{EMBED_DIM}f", b))


SCHEMA_ADDITION = """
CREATE TABLE IF NOT EXISTS section_embeddings (
  section_id INTEGER PRIMARY KEY REFERENCES sections(id),
  model      TEXT NOT NULL,
  vec        BLOB NOT NULL    -- 768 floats, little-endian
);
"""


def main(_argv: list[str]) -> int:
    if not DB_PATH.exists():
        raise SystemExit(f"missing {DB_PATH}; run `python -m api.db` first")

    conn = connect()
    conn.executescript(SCHEMA_ADDITION)

    # Build a text representation per section that includes title + heading,
    # not just body, so a query that mentions "green screen" hits even when
    # the section body uses related terms.
    rows = conn.execute(
        "SELECT id, title, heading, text FROM sections ORDER BY id"
    ).fetchall()
    print(f"embedding {len(rows)} sections with {EMBED_MODEL}…")

    inserted = 0
    skipped = 0
    # Commit in small batches rather than one transaction around the whole
    # loop: a single 13k-row transaction holds the write lock for the entire
    # run, so the live server gets "database is locked" on every read, and
    # an interrupted run loses everything it embedded.
    with conn:
        for r in rows:
            existing = conn.execute(
                "SELECT 1 FROM section_embeddings WHERE section_id = ? AND model = ?",
                (r["id"], EMBED_MODEL),
            ).fetchone()
            if existing:
                skipped += 1
                continue
            text = " ".join(filter(None, [r["title"], r["heading"], r["text"]]))
            # nomic-embed-text has a 2048-token context window; ~6000 chars
            # is a safe upper bound. Empirically Ollama 500s above ~8000 chars.
            vec = _ollama_embed(text[:6000])
            conn.execute(
                "INSERT INTO section_embeddings (section_id, model, vec) "
                "VALUES (?,?,?)",
                (r["id"], EMBED_MODEL, _pack(vec)),
            )
            inserted += 1
            if inserted % 50 == 0:
                conn.commit()
                print(f"  embedded {inserted}/{len(rows) - skipped}")

    print(f"done. inserted={inserted}, skipped={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
