#!/usr/bin/env bash
# First-run setup, invoked inside the docker container via:
#
#   docker compose run --rm setup
#
# Re-runnable: each step skips work that's already been done. Step order
# matches the README's "Setup in detail" section, but tweaked to be
# friendly to bind-mounted host volumes.
#
# Env knobs:
#   SKIP_SCHEMATICS=1  skip the AmigaWiki PDF schematic mirror (~20 PDFs, ~30 MB)
#   SKIP_CORPUS=1      skip the long wordpress mirror + extract.run_hertell
#                      (just gives you PCB + schematics, no Wordpress knowledge base)
#   SKIP_EAB=1         skip the EAB Playwright crawl (DEFAULT — opt in deliberately)
#   SKIP_YOUTUBE=1     skip the YouTube channel crawl (DEFAULT — opt in)
#   YT_CHANNELS        space-separated YouTube channels to crawl when
#                      SKIP_YOUTUBE=0 (default: @ChrisEdwardsRestoration)
#   SKIP_EMBED=1       skip the embedding step (still works without it; advise
#                      degrades to FTS-only)
#   OLLAMA_URL         where to find the Ollama daemon (default http://spark.local:11434)
#   EMBED_MODEL        embed model name (default nomic-embed-text)
set -euo pipefail

cd /app

step() { printf "\n========== %s ==========\n" "$*"; }
done_if_empty() {
    # echo "skipping <step>"  if directory has content; "doing" otherwise.
    local d="$1"
    [[ -d "$d" && -n "$(ls -A "$d" 2>/dev/null || true)" ]]
}

# --------------------------------------------------------------------------
step "Seed the kicad helpers if /app/kicad is a fresh bind mount"
# The image stashes the helpers at /opt/amiga-stash/kicad. If the host's
# /srv/amiga/kicad is empty (first run), copy them in. Otherwise leave the
# existing volume alone — the host owns it from now on.
if [[ ! -f kicad/_inventory.py ]]; then
    echo "seeding kicad helpers from /opt/amiga-stash/kicad"
    mkdir -p kicad
    cp -a /opt/amiga-stash/kicad/. kicad/
fi
ls -la kicad/_inventory.py kicad/_build_svg_cache.py 2>/dev/null | head -2

# --------------------------------------------------------------------------
step "Vendored runtimes (KiCanvas + pdf.js)"
if done_if_empty viewer/vendor/pdfjs; then
    echo "viewer/vendor already populated — skipping setup_vendor.sh"
else
    bash scripts/setup_vendor.sh
fi

# --------------------------------------------------------------------------
step "KiCad board sources + SVG cache"
# This script clones the upstream KiCad recreation repos into kicad/<board>/
# and builds the SVG fallback cache. Idempotent: clone-if-missing.
bash scripts/setup_kicad.sh

# --------------------------------------------------------------------------
step "NetScope amigapcb mirror (~212 MB)"
if done_if_empty raw/netscope; then
    echo "raw/netscope already populated — skipping"
else
    bash crawl/mirror_netscope.sh
fi

# --------------------------------------------------------------------------
step "AmigaWiki schematic PDFs (~30 MB)"
if [[ "${SKIP_SCHEMATICS:-0}" == "1" ]]; then
    echo "SKIP_SCHEMATICS=1 — skipping. The PDF-jump viewer will have no targets."
elif done_if_empty raw/amigawiki; then
    echo "raw/amigawiki already populated"
else
    bash crawl/mirror_amigawiki_schematics.sh
fi

# --------------------------------------------------------------------------
step "Hertell wordpress corpus (the long one, ~2.5 GB at 0.5 s/req)"
if [[ "${SKIP_CORPUS:-0}" == "1" ]]; then
    echo "SKIP_CORPUS=1 — skipping. /api/advise will fall back to PDF + KiCad data only."
else
    if done_if_empty raw/hertell; then
        echo "raw/hertell already populated"
    else
        bash crawl/mirror_hertell.sh
    fi
    python3 -m extract.run_hertell || echo "(run_hertell skipped — no fresh mirror)"
fi

# --------------------------------------------------------------------------
step "amiga.org hardware forum"
if [[ "${SKIP_AMIGAORG:-1}" == "1" ]]; then
    echo "SKIP_AMIGAORG=1 (default) — skipping. Set SKIP_AMIGAORG=0 to crawl."
else
    if done_if_empty raw/amiga_org; then
        echo "raw/amiga_org already populated"
    else
        python3 -m crawl.amiga_org || echo "(amiga_org crawl failed — keeping going)"
    fi
    python3 -m extract.run_amiga_org || echo "(extract.run_amiga_org skipped — no mirror)"
fi

# --------------------------------------------------------------------------
step "EAB hardware subforums (Playwright + Anubis)"
if [[ "${SKIP_EAB:-1}" == "1" ]]; then
    echo "SKIP_EAB=1 (default) — skipping. Set SKIP_EAB=0 to crawl, but be polite."
else
    if done_if_empty raw/eab; then
        echo "raw/eab already populated — re-running run_eab to refresh the index"
    else
        # scrapy-playwright crawler at crawl/eab/ — solves Anubis on the
        # first request, reuses the techaro.lol-anubis-auth cookie for the
        # bulk fetches, autothrottle + JOBDIR for resume. See
        # docs/crawlers.md for the deeper EAB crawl knobs.
        scrapy crawl eab || echo "(eab scrapy crawl failed — keeping going)"
    fi
    python3 -m extract.run_eab || echo "(run_eab skipped — no EAB mirror)"
fi

# --------------------------------------------------------------------------
step "YouTube repair channels (Chris Edwards et al)"
if [[ "${SKIP_YOUTUBE:-1}" == "1" ]]; then
    echo "SKIP_YOUTUBE=1 (default) — skipping. Set SKIP_YOUTUBE=0 to crawl."
    echo "Channels: \$YT_CHANNELS (default: @ChrisEdwardsRestoration)."
else
    CHANNELS="${YT_CHANNELS:-@ChrisEdwardsRestoration}"
    for chan in $CHANNELS; do
        echo "  channel: $chan"
        python3 -m crawl.youtube_channel "$chan" || echo "(yt crawl failed for $chan)"
    done
    python3 -m extract.run_youtube || echo "(run_youtube skipped — no YouTube mirror)"
fi

# --------------------------------------------------------------------------
step "Extract refdes / XY indexes from PDFs"
python3 -m extract.pdf_refdes        || true
python3 -m extract.pdf_refdes_pages  || true
python3 -m extract.pdf_refdes_xy     || true
python3 -m extract.chip_refdes_map   || true

# --------------------------------------------------------------------------
step "Build the SQLite knowledge DB + indexes"
python3 -m api.db                    || true
python3 -m extract.board_positions   || true
python3 -m extract.kicad_sheets      || true
python3 -m extract.bom               || true
python3 -m extract.kicad_nets        || true

# --------------------------------------------------------------------------
step "Section embeddings (talks to Ollama)"
if [[ "${SKIP_EMBED:-0}" == "1" ]]; then
    echo "SKIP_EMBED=1 — skipping"
elif curl -fsS --max-time 5 "${OLLAMA_URL:-http://spark.local:11434}/api/tags" > /dev/null 2>&1; then
    python3 -m extract.embed || echo "(embeddings failed; advise will degrade to FTS)"
else
    echo "Ollama not reachable at ${OLLAMA_URL:-http://spark.local:11434} — skipping embeddings."
    echo "  (Set OLLAMA_URL in .env and re-run \`docker compose run --rm setup\` later.)"
fi

# --------------------------------------------------------------------------
step "sqlite-vec ANN index (optional fast path for /api/semantic)"
python3 -m api.vec || echo "(sqlite-vec not installed; falling back to Python loop)"

# --------------------------------------------------------------------------
step "Done"
echo "Indexes live under /app/processed (host: \$DATA_DIR/processed)"
echo "Start the web server with:  docker compose up -d web"
