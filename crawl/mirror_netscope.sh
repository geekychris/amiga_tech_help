#!/usr/bin/env bash
# Mirror NetScope Amiga's amigapcb.org JSON dataset locally.
#
# NetScope (pcb.amiga.technology) is the only public source we know for
# *interactive* A500 / A1200 / A4000 / A4000T / CD32 PCB data — the upstream
# amigapcb.org keeps it behind an AES-obfuscated JS client. NetScope serves
# the same data as plain JSON. We mirror it so the viewer doesn't depend on
# their site at runtime.
#
# Layout written:
#   raw/netscope/<YYYY-MM-DD>/index.json                 board manifest
#   raw/netscope/<YYYY-MM-DD>/boards/<id>/board.json
#   raw/netscope/<YYYY-MM-DD>/boards/<id>/pcb-info.json
#   raw/netscope/<YYYY-MM-DD>/boards/<id>/parts.json
#   raw/netscope/<YYYY-MM-DD>/boards/<id>/layers/{TOP,BOT,SST,SMT,SMB,DRL}.json
#
# Polite: serial requests, ~200 ms inter-request sleep.
# Idempotent: skips any file that already exists at the same size.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATE="${1:-$(date +%Y-%m-%d)}"
DEST="$ROOT/raw/netscope/$DATE"
BASE="https://pcb.amiga.technology/mirror/amigapcb"
SLEEP="${SLEEP:-0.2}"

mkdir -p "$DEST"

# Fetch one URL into the local mirror tree. Skips if the local file exists
# AND matches Content-Length (cheap freshness check).
fetch() {
  local rel="$1"   # e.g. "index.json" or "boards/a4k/layers/TOP.json"
  local out="$DEST/$rel"
  mkdir -p "$(dirname "$out")"
  if [[ -s "$out" ]]; then
    local have remote
    have=$(stat -f '%z' "$out" 2>/dev/null || stat -c '%s' "$out")
    remote=$(curl -sS -A "amiga_knowledge/0.1" -I "$BASE/$rel" \
              | awk 'tolower($1)=="content-length:"{gsub("\r","",$2); print $2}' | tail -1)
    if [[ -n "$remote" ]] && [[ "$have" == "$remote" ]]; then
      printf "  skip %s (%s B)\n" "$rel" "$have"
      return 0
    fi
  fi
  printf "  fetch %s\n" "$rel"
  curl -fsS -A "amiga_knowledge/0.1" -o "$out" "$BASE/$rel"
  sleep "$SLEEP"
}

echo "Mirroring NetScope dataset → $DEST"
fetch "index.json"

# Read the board ids out of the manifest.
boards=$(python3 -c "
import json
d = json.load(open('$DEST/index.json'))
for b in d['data']['boards']: print(b['id'])
")

# pcb-info.json enumerates the layers per board. A500 ships 6 (TOP/SMT/SST/
# BOT/SMB/DRL); A4000 adds inner power planes (VCC/GND/OVV) and SSB. We must
# fetch every layer pcb-info lists or the viewer renders nothing for the
# missing ones.
for b in $boards; do
  echo "Board: $b"
  fetch "boards/$b/board.json"
  fetch "boards/$b/pcb-info.json"
  fetch "boards/$b/parts.json"
  layers=$(python3 -c "
import json
d = json.load(open('$DEST/boards/$b/pcb-info.json'))
for L in d['data']['layers']: print(L['layer'])
")
  for L in $layers; do
    fetch "boards/$b/layers/$L.json" || echo "    (no $L layer for $b)"
  done
done

# Convenience symlink so `extract/netscope_*` can find the latest snapshot
# without hardcoding a date.
ln -sfn "$DATE" "$ROOT/raw/netscope/latest"

echo
echo "Done. Mirror at $DEST (≈$(du -sh "$DEST" | awk '{print $1}'))."
