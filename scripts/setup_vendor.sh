#!/usr/bin/env bash
# Download the vendored KiCanvas bundle so we don't depend on kicanvas.org
# at runtime. Re-run to update.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/viewer/vendor"
mkdir -p "$DEST"

echo "Fetching KiCanvas bundle…"
curl -sS -o "$DEST/kicanvas.js" https://kicanvas.org/kicanvas/kicanvas.js
echo "Wrote $DEST/kicanvas.js ($(wc -c < "$DEST/kicanvas.js") bytes)"
