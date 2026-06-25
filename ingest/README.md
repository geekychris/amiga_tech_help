# BoingTrace ingest pipeline

Populates the Gravel knowledge graph from the existing structured
artefacts in `processed/`.

## Prerequisites

- `gravel-server` running on `http://127.0.0.1:8766` against the
  BoingTrace schema:

  ```bash
  cd ../gravel
  ./target/debug/gravel-server \
    --schema schemas/boingtrace.toml \
    --store  ../amiga_knowledge/processed/gravel_store \
    --bind   127.0.0.1:8766 &
  ```

- Ollama on `http://127.0.0.1:11434` with `nomic-embed-text` pulled
  (used for `Chip`, `Symptom`, and `Document` embeddings).

- Python `requests` (already in requirements.txt).

## Run

```bash
python3 -m ingest.all          # full pipeline
python3 -m ingest.sanity_query # worked example query
```

Or individual stages:

```bash
python3 -m ingest.models       # 9 Model nodes
python3 -m ingest.chips        # 22 Chip nodes (embedded descriptions)
python3 -m ingest.kicad        # RefdesSlot, Net, located_at, connected_via
python3 -m ingest.documents    # 352 Document nodes (embedded sections)
python3 -m ingest.symptoms     # 29 Symptom nodes + mentions_symptom regex tagging
python3 -m ingest.causal       # 23 hand-curated cause chains
```

Every module is idempotent — re-running upserts on the unique-key
fields, so it's safe to re-run as the corpus grows.

## Final shape (expected)

| Type        | Count | Source |
| ----------- | -----:| --------------------------------- |
| Model       |     9 | hardcoded                         |
| Chip        |    22 | hardcoded                         |
| RefdesSlot  | ~2900 | KiCad board_positions.json        |
| Net         | ~2900 | KiCad nets.json                   |
| Document    |   352 | knowledge.sqlite/sections         |
| Symptom     |    29 | hardcoded taxonomy                |
| Event       |     7 | hardcoded                         |
| Test        |    12 | hardcoded                         |
| Replacement |    11 | hardcoded                         |

Edges: located_at, connected_via, applies_to, mentions_chip,
mentions_symptom, manifests, caused_by, caused_by_event,
diagnosed_by, replaces.

## Embedding cache

All Ollama embeddings are cached at `processed/embeddings_cache/`
(sha1 of `model:text` → JSON). Override the location with
`GRAVEL_EMBED_CACHE=/some/path` if disk space is tight.

## What the sanity query asserts

`ingest.sanity_query` runs the worked example:

> *Why does an Amiga 2000 show a green screen after replacing the
> battery?*

It expects:

- top `Symptom` hit = `green-screen`
- traversal nodes include `8372A` (Fat Agnus), `battery-leak`
  (Event), `test-visual-corrosion` / `test-diagrom`
  (Test), `replace-battery` / `replace-fat-agnus` (Replacement).

If those don't appear, something has drifted in the schema or the
hand-curated chains — fix the ingester, don't paper over with
`limit` knobs.
