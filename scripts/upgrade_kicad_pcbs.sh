#!/usr/bin/env bash
# Wrapper that finds the KiCad-bundled Python (which has `pcbnew` available)
# and runs scripts/upgrade_kicad_pcbs.py. Use `--dry-run` to preview without
# writing.
#
# Why a separate wrapper: `pcbnew` ships inside KiCad.app and only loads from
# KiCad's own Python interpreter. Your system python3 will fail to import it.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

CANDIDATES=(
  "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/3.9/bin/python3.9"
  "/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
  "/usr/lib/kicad/bin/python3"
)

KICAD_PY=""
for c in "${CANDIDATES[@]}"; do
  if [[ -x "$c" ]] && "$c" -c "import pcbnew" >/dev/null 2>&1; then
    KICAD_PY="$c"
    break
  fi
done

if [[ -z "$KICAD_PY" ]]; then
  echo "ERROR: couldn't find a Python interpreter with pcbnew available." >&2
  echo "       Looked at:" >&2
  for c in "${CANDIDATES[@]}"; do echo "         $c" >&2; done
  echo "       Install KiCad 9 (https://www.kicad.org/download/), or edit this" >&2
  echo "       script to add your interpreter path." >&2
  exit 2
fi

echo "Using $KICAD_PY"
exec "$KICAD_PY" "$ROOT/scripts/upgrade_kicad_pcbs.py" "$@"
