#!/usr/bin/env bash
# Mirror AmigaWiki schematics: the index page + every PDF it links to.
#
# AmigaWiki is DokuWiki; the schematics index lives at
#   /doku.php?id=en:service:schematics
# and PDFs are flat files under
#   /dnl/schematics/*.pdf
#
# Strategy: fetch the index page, regex out the PDF hrefs, fetch each PDF
# politely with a delay. Much more predictable than wget recursion against
# DokuWiki's query-string URLs.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATE="$(date -u +%Y-%m-%d)"
DEST="$ROOT/raw/amigawiki/$DATE"
mkdir -p "$DEST/pdfs"

UA="amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"
BASE="https://www.amigawiki.org"

cd "$DEST"

# Step 1: fetch the index page (overwrites prior run within same day).
curl -sS \
  --user-agent "$UA" \
  --max-time 30 \
  -o schematics_index.html \
  "$BASE/doku.php?id=en:service:schematics"

echo "Index fetched ($(wc -c < schematics_index.html) bytes)."

# Step 2: extract relative PDF paths from the index.
grep -oE 'href="/dnl/schematics/[^"]+\.pdf"' schematics_index.html \
  | sed -E 's/^href="(.*)"$/\1/' \
  | sort -u > pdf_paths.txt

PDF_COUNT=$(wc -l < pdf_paths.txt | tr -d ' ')
echo "Found $PDF_COUNT PDF paths."

# Step 3: download each PDF politely (2s between).
while IFS= read -r path; do
  [[ -z "$path" ]] && continue
  fname=$(basename "$path")
  if [[ -f "pdfs/$fname" ]]; then
    echo "skip (exists): $fname"
    continue
  fi
  echo "fetch: $fname"
  curl -sS \
    --user-agent "$UA" \
    --max-time 120 \
    -o "pdfs/$fname" \
    "$BASE$path" \
    || echo "  FAILED: $path" >> failed_pdfs.txt
  sleep 2
done < pdf_paths.txt

echo "--- done ---"
du -sh pdfs
ls -1 pdfs | wc -l | xargs -I{} echo "PDFs on disk: {}"
if [[ -f failed_pdfs.txt ]]; then
  echo "Failures:"
  cat failed_pdfs.txt
fi
exit 0
