#!/usr/bin/env bash
# Clone the open-source KiCad Amiga board sources and build the SVG cache.
# Idempotent — safe to re-run; existing clones are left alone.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KICAD_DIR="$ROOT/kicad"
cd "$KICAD_DIR"

# (Dir, repo URL). Pinned to default branches; we don't follow rolling commits
# because the rendered SVGs in our cache assume specific component layouts.
REPOS=(
  "amiga2000-rev6.2|https://github.com/rhaamo/kicad-amiga2000.git"
  "reamiga-3000|https://github.com/iansbremner/ReAmiga-3000---KiCAD.git"
  "ramixx500|https://github.com/SukkoPera/Raemixx500.git"
  "a600reborn|https://github.com/istedman/A600Reborn.git"
  "a4000-acill|https://github.com/Acill/A4000RevB.git"
  "a4000-revB|https://github.com/scratje/a4000.git"
  "a4000-daughterboard|https://github.com/arananet/A4000db.git"
  "bleullama-amigaschematics|https://github.com/BleuLlama/AmigaSchematics.git"
  "a4091-a4092|https://github.com/A4091/A4092.git"
)

for spec in "${REPOS[@]}"; do
  dir="${spec%%|*}"
  url="${spec##*|}"
  if [[ -d "$dir/.git" ]]; then
    echo "skip (exists): $dir"
    continue
  fi
  echo "clone: $url -> $dir"
  git clone --depth=1 "$url" "$dir"
done

echo
echo "Building inventory…"
python3 "$KICAD_DIR/_inventory.py"

echo
echo "Building SVG cache (this takes a minute or two)…"
python3 "$KICAD_DIR/_build_svg_cache.py"

echo
echo "Done. Run scripts/setup_corpus.sh next to mirror Hertell + AmigaWiki."
