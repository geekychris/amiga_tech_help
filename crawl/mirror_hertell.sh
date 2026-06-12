#!/usr/bin/env bash
# Mirror John "Chucky" Hertell's WordPress site (wordpress.hertell.nu).
# Polite: 2s delay between requests, single-connection, identifies us by email.
# Outputs to raw/hertell/<YYYY-MM-DD>/.
#
# Re-run safe: each run goes into its own dated dir. Compare across runs to track changes.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATE="$(date -u +%Y-%m-%d)"
DEST="$ROOT/raw/hertell/$DATE"
mkdir -p "$DEST"

UA="amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"

cd "$DEST"

wget \
  --mirror \
  --convert-links \
  --adjust-extension \
  --page-requisites \
  --no-parent \
  --wait=0.5 \
  --random-wait \
  --user-agent="$UA" \
  --no-check-certificate \
  --tries=3 \
  --timeout=30 \
  --reject-regex='(/wp-login|/wp-admin|\?replytocom=|\?share=)' \
  --execute robots=off \
  "https://wordpress.hertell.nu/" 2>&1 | tee wget.log

echo "Done. Output in: $DEST"
du -sh "$DEST"
