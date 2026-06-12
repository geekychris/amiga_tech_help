#!/usr/bin/env bash
# Download vendored runtime bundles so the viewer doesn't depend on
# kicanvas.org / a CDN at runtime. Re-run to update.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/viewer/vendor"
mkdir -p "$DEST"

echo "Fetching KiCanvas bundle…"
curl -sS -o "$DEST/kicanvas.js" https://kicanvas.org/kicanvas/kicanvas.js
echo "  Wrote $DEST/kicanvas.js ($(wc -c < "$DEST/kicanvas.js") bytes)"

# PDF.js (Mozilla) — used by pdf-jump.html to render schematic PDFs with a
# refdes highlight overlay. We pin to a stable release rather than the
# rolling latest so the worker URL matches the script URL exactly.
PDFJS_VERSION=4.0.379
PDFJS_BASE="https://cdnjs.cloudflare.com/ajax/libs/pdf.js/${PDFJS_VERSION}"
echo "Fetching PDF.js ${PDFJS_VERSION}…"
mkdir -p "$DEST/pdfjs"
curl -sS -o "$DEST/pdfjs/pdf.min.mjs"          "$PDFJS_BASE/pdf.min.mjs"
curl -sS -o "$DEST/pdfjs/pdf.worker.min.mjs"   "$PDFJS_BASE/pdf.worker.min.mjs"
echo "  Wrote $DEST/pdfjs/ ($(du -sh "$DEST/pdfjs" | awk '{print $1}'))"
