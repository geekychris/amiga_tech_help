#!/usr/bin/env bash
# Deploy the BoingTrace + Gravel stack to a remote host (default mp2.hitorro.com).
#
# Designed to be run from the workstation that holds the source repos.
# It rsyncs both `amiga_knowledge` and `gravel` to the remote, then
# `ssh`es over to build and bring everything up via docker compose.
#
# Idempotent — re-running pushes deltas and brings the stack back up.
# No data is wiped; the bind-mounted /srv/amiga/* trees on the remote are
# untouched.
#
# Usage:
#   scripts/deploy_mp2.sh                            # defaults
#   REMOTE=chris@mp2.local scripts/deploy_mp2.sh     # explicit host
#   SKIP_BUILD=1 scripts/deploy_mp2.sh               # rsync + restart only
#   PUSH_GRAVEL_STORE=1 scripts/deploy_mp2.sh        # also ship the local store
#
set -euo pipefail

REMOTE="${REMOTE:-chris@mp2.hitorro.com}"
REMOTE_BASE="${REMOTE_BASE:-\$HOME/code}"      # expanded server-side
# Default to a user-writable path so the deploy needs no sudo. Override
# with DATA_DIR=/srv/amiga (and pre-create + chown that dir once) if you
# prefer the system-wide location.
DATA_DIR="${DATA_DIR:-\$HOME/amiga-data}"      # expanded server-side
BIND_ADDR="${BIND_ADDR:-127.0.0.1}"
BIND_PORT="${BIND_PORT:-8765}"
OLLAMA_URL="${OLLAMA_URL:-http://spark.local:11434}"
SKIP_BUILD="${SKIP_BUILD:-0}"
PUSH_GRAVEL_STORE="${PUSH_GRAVEL_STORE:-0}"
# Some remotes (mp2.local) have a stale Rancher Desktop *current* context
# even though the system-docker socket is the one that's actually
# listening. Pin to the system socket explicitly via DOCKER_HOST.
REMOTE_DOCKER_HOST="${REMOTE_DOCKER_HOST:-unix:///var/run/docker.sock}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AK_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
GR_DIR="$(cd "$AK_DIR/../gravel" && pwd)"

echo "==> source: $AK_DIR  +  $GR_DIR"
echo "==> remote: $REMOTE  base=$REMOTE_BASE  data=$DATA_DIR"
echo

# --------------------------------------------------------------------------
# 1. Make sure remote dirs exist + data dirs are present.
# --------------------------------------------------------------------------
ssh "$REMOTE" "
  set -euo pipefail
  mkdir -p \"$REMOTE_BASE/amiga_knowledge\" \"$REMOTE_BASE/gravel\"
  # Try without sudo first (user-writable path).
  if mkdir -p $DATA_DIR/raw $DATA_DIR/processed $DATA_DIR/kicad \
              $DATA_DIR/logs $DATA_DIR/vendor $DATA_DIR/gravel_store 2>/dev/null; then
    echo \">> data dirs ready under $DATA_DIR (no sudo)\"
  else
    echo \">> $DATA_DIR not writable; trying sudo (you may be prompted on the remote)\"
    sudo -n mkdir -p $DATA_DIR/raw $DATA_DIR/processed $DATA_DIR/kicad \
                     $DATA_DIR/logs $DATA_DIR/vendor $DATA_DIR/gravel_store \
      || { echo 'sudo without -n needs a tty; run this once manually:'; \
           echo \"  sudo mkdir -p $DATA_DIR/{raw,processed,kicad,logs,vendor,gravel_store} && sudo chown -R \\\$USER:\\\$USER $DATA_DIR\"; \
           exit 2; }
    sudo -n chown -R \"\$USER:\$USER\" $DATA_DIR
  fi
"

# --------------------------------------------------------------------------
# 2. Push amiga_knowledge (exclude large/local-only dirs).
#    .env is host-specific config — never delete or overwrite it.
# --------------------------------------------------------------------------
echo "==> rsync amiga_knowledge"
rsync -azh --delete --stats \
  --exclude '.git/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '.venv/' \
  --exclude '.pytest_cache/' \
  --exclude '.env' \
  --exclude '.env.*' \
  --include '.env.example' \
  --exclude 'raw/' \
  --exclude 'processed/' \
  --exclude 'logs/' \
  --exclude 'kicad/*' \
  --include 'kicad/_inventory.py' \
  --include 'kicad/_build_svg_cache.py' \
  --include 'kicad/.gitkeep' \
  --exclude 'viewer/vendor/' \
  --exclude '.DS_Store' \
  --exclude 'node_modules/' \
  "$AK_DIR/" "$REMOTE:$REMOTE_BASE/amiga_knowledge/"

# --------------------------------------------------------------------------
# 3. Push gravel (exclude build artefacts).
# --------------------------------------------------------------------------
echo "==> rsync gravel"
rsync -azh --delete --stats \
  --exclude '.git/' \
  --exclude 'target/' \
  --exclude '.DS_Store' \
  --exclude 'scratch/' \
  --exclude 'example-store/' \
  "$GR_DIR/" "$REMOTE:$REMOTE_BASE/gravel/"

# --------------------------------------------------------------------------
# 4. Optionally ship the pre-populated gravel store so the remote doesn't
#    have to re-embed every document over Ollama.
# --------------------------------------------------------------------------
if [[ "$PUSH_GRAVEL_STORE" == "1" ]]; then
  echo "==> shipping pre-populated gravel_store + embeddings_cache"
  rsync -azh --stats \
    "$AK_DIR/processed/gravel_store/" "$REMOTE:$DATA_DIR/gravel_store/"
  if [[ -d "$AK_DIR/processed/embeddings_cache" ]]; then
    ssh "$REMOTE" "mkdir -p $DATA_DIR/processed/embeddings_cache"
    rsync -azh --stats \
      "$AK_DIR/processed/embeddings_cache/" "$REMOTE:$DATA_DIR/processed/embeddings_cache/"
  fi
fi

# --------------------------------------------------------------------------
# 5. Seed .env on the remote (don't clobber existing).
# --------------------------------------------------------------------------
ssh "$REMOTE" "
  set -euo pipefail
  cd $REMOTE_BASE/amiga_knowledge
  if [[ ! -f .env ]]; then
    echo '>> seeding .env from .env.example'
    cp .env.example .env
    sed -i.bak \"s|^DATA_DIR=.*|DATA_DIR=$DATA_DIR|\"      .env && rm -f .env.bak
    sed -i.bak \"s|^BIND_ADDR=.*|BIND_ADDR=$BIND_ADDR|\"   .env && rm -f .env.bak
    sed -i.bak \"s|^BIND_PORT=.*|BIND_PORT=$BIND_PORT|\"   .env && rm -f .env.bak
    sed -i.bak \"s|^OLLAMA_URL=.*|OLLAMA_URL=$OLLAMA_URL|\" .env && rm -f .env.bak
  fi
  echo '>> .env (filtered):'
  grep -vE '^#|^\$' .env
"

# --------------------------------------------------------------------------
# 6. Build + start (unless SKIP_BUILD=1).
# --------------------------------------------------------------------------
if [[ "$SKIP_BUILD" == "1" ]]; then
  echo "==> SKIP_BUILD=1 → docker compose up -d (no build)"
  ssh "$REMOTE" "cd $REMOTE_BASE/amiga_knowledge && DOCKER_HOST=$REMOTE_DOCKER_HOST docker compose up -d gravel web"
else
  echo "==> docker compose build (gravel + web)"
  ssh "$REMOTE" "cd $REMOTE_BASE/amiga_knowledge && DOCKER_HOST=$REMOTE_DOCKER_HOST docker compose build gravel web"
  echo "==> docker compose up -d gravel web"
  ssh "$REMOTE" "cd $REMOTE_BASE/amiga_knowledge && DOCKER_HOST=$REMOTE_DOCKER_HOST docker compose up -d gravel web"
fi

# --------------------------------------------------------------------------
# 7. Verify.
# --------------------------------------------------------------------------
echo "==> verifying"
sleep 5
ssh "$REMOTE" "
  set -e
  echo '--- containers ---'
  DOCKER_HOST=$REMOTE_DOCKER_HOST docker compose -f $REMOTE_BASE/amiga_knowledge/docker-compose.yml ps
  echo
  echo '--- gravel /v1/stats ---'
  curl -fsS http://127.0.0.1:8766/v1/stats || echo 'gravel not reachable'
  echo
  echo
  echo '--- boingtrace /api/health?deep=1 ---'
  curl -fsS 'http://127.0.0.1:$BIND_PORT/api/health?deep=1' || echo 'boingtrace not reachable'
"

cat <<EOF

==> done.

If the gravel store is empty (Chip: 0 etc.), run the ingest on the remote:
  ssh $REMOTE
  cd $REMOTE_BASE/amiga_knowledge
  GRAVEL_URL=http://127.0.0.1:8766 python3 -m ingest.all

Or, re-run this script with PUSH_GRAVEL_STORE=1 to ship the local store.

The graph UI:
  http://$BIND_ADDR:$BIND_PORT/viewer/admin-graph.html  (admin only)
The user-facing Graph tab:
  http://$BIND_ADDR:$BIND_PORT/viewer/board.html?board=...  → Graph tab
EOF
