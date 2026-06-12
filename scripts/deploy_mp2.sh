#!/usr/bin/env bash
# Run this ON the target host (mp2.hitorro.com) to install the service.
#
# Idempotent: re-running pulls fresh code, re-builds the image, and runs
# `docker compose run --rm setup` to pick up any new extractors.
#
# Assumes Docker (with the compose v2 plugin) and git are already installed.
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/geekychris/amiga_tech_help.git}"
APP_DIR="${APP_DIR:-$HOME/amiga_knowledge}"
DATA_DIR="${DATA_DIR:-/srv/amiga}"
BIND_ADDR="${BIND_ADDR:-127.0.0.1}"
BIND_PORT="${BIND_PORT:-8765}"
OLLAMA_URL="${OLLAMA_URL:-http://spark.local:11434}"

# ---- host directories -----------------------------------------------------
echo ">> ensuring host data directories under $DATA_DIR (sudo may prompt)"
sudo mkdir -p \
    "$DATA_DIR"/raw \
    "$DATA_DIR"/processed \
    "$DATA_DIR"/kicad \
    "$DATA_DIR"/logs \
    "$DATA_DIR"/vendor
sudo chown -R "$USER":"$USER" "$DATA_DIR"

# ---- code -----------------------------------------------------------------
if [[ ! -d "$APP_DIR/.git" ]]; then
    echo ">> cloning $REPO_URL into $APP_DIR"
    git clone "$REPO_URL" "$APP_DIR"
else
    echo ">> updating $APP_DIR"
    git -C "$APP_DIR" pull --ff-only
fi
cd "$APP_DIR"

# ---- env ------------------------------------------------------------------
if [[ ! -f .env ]]; then
    echo ">> seeding .env from .env.example"
    cp .env.example .env
    # Patch the defaults with the host-specific values supplied above.
    sed -i.bak "s|^DATA_DIR=.*|DATA_DIR=$DATA_DIR|"   .env && rm -f .env.bak
    sed -i.bak "s|^BIND_ADDR=.*|BIND_ADDR=$BIND_ADDR|" .env && rm -f .env.bak
    sed -i.bak "s|^BIND_PORT=.*|BIND_PORT=$BIND_PORT|" .env && rm -f .env.bak
    sed -i.bak "s|^OLLAMA_URL=.*|OLLAMA_URL=$OLLAMA_URL|" .env && rm -f .env.bak
fi
cat .env | grep -vE '^#|^$'

# ---- build + setup --------------------------------------------------------
echo ">> docker compose build"
docker compose build

echo ">> docker compose run --rm setup (this is the long step on first run)"
docker compose run --rm setup

echo ">> docker compose up -d web"
docker compose up -d web

# ---- verify ---------------------------------------------------------------
sleep 3
for i in 1 2 3 4 5; do
    if curl -fsS "http://$BIND_ADDR:$BIND_PORT/api/stats" > /dev/null 2>&1; then
        echo
        echo ">> service is up at http://$BIND_ADDR:$BIND_PORT/viewer/"
        curl -fsS "http://$BIND_ADDR:$BIND_PORT/api/stats" | head -c 400; echo
        exit 0
    fi
    echo "  ...waiting for server ($i/5)"
    sleep 2
done
echo ">> WARNING: server didn't respond on $BIND_ADDR:$BIND_PORT within 10s"
docker compose logs --tail=40 web
exit 1
