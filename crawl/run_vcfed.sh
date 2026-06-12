#!/usr/bin/env bash
# Wrapper to launch the VCFED Amiga subforum spider.
# Resumable via JOBDIR.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DATE="$(date -u +%Y-%m-%d)"
JOBDIR="$ROOT/raw/vcfed/_jobdir"
mkdir -p "$JOBDIR" "$ROOT/raw/vcfed/$DATE"

UA="amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"

cd "$ROOT"

scrapy runspider crawl/vcfed_spider.py \
  -s JOBDIR="$JOBDIR" \
  -s DOWNLOAD_DELAY=2 \
  -s CONCURRENT_REQUESTS=2 \
  -s USER_AGENT="$UA" \
  -s LOG_FILE="$ROOT/raw/vcfed/$DATE/scrapy.log" \
  "$@"

echo "Done. Output under raw/vcfed/$DATE/"
