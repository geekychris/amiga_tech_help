"""BoingTrace ingest harness.

Reads existing structured artefacts (knowledge.sqlite, kicad_*.json,
schematic_refdes.json, …) and pushes them into the Gravel graph
engine via its HTTP API. Each `ingest_*.py` module is independently
runnable and idempotent (upsert semantics on unique keys).

Run `python -m ingest.all` to populate the whole graph.
"""
