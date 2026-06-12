#!/usr/bin/env bash
# Mirror the public corpus + build the indexes.
# Polite by default (2s/req for Hertell, ~2s for AmigaWiki). Re-runnable:
# already-downloaded files are skipped via wget timestamping or curl
# existence checks.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "==> 1/5 mirror wordpress.hertell.nu  (≈2.5 GB if first run; resumable)"
bash crawl/mirror_hertell.sh

echo "==> 2/5 mirror AmigaWiki schematic PDFs"
bash crawl/mirror_amigawiki_schematics.sh

echo "==> 3/5 extract Hertell posts → processed/hertell/posts.jsonl"
python3 -m extract.run_hertell

echo "==> 4/5 extract refdes & per-page index from PDFs"
python3 -m extract.pdf_refdes
python3 -m extract.pdf_refdes_pages

echo "==> 5/5 build SQLite knowledge index + embeddings"
python3 -m api.db
python3 -m extract.embed
python3 -m extract.board_positions
python3 -m extract.kicad_sheets

echo
echo "Done. Start the API with:"
echo "    uvicorn api.server:app --host 127.0.0.1 --port 8765"
echo "Then open http://127.0.0.1:8765/viewer/"
