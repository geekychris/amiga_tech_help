#!/usr/bin/env bash
# Deploy the BoingTrace + Gravel stack to a remote host (default mp2.local).
#
# Designed to be run from the workstation that holds the source repos.
# It rsyncs both `amiga_knowledge` and `gravel` to the remote, builds both
# images there with docker, pushes them to the microk8s registry addon
# (localhost:32000) and applies k8s/overlays/mp2 into namespace `boingtrace`.
# docker-compose.yml is kept for local development only.
#
# Idempotent — re-running pushes deltas and rolls the Deployments.
# No data is wiped; the hostPath PVs over $DATA_DIR/* on the remote are
# untouched.
#
# Usage:
#   scripts/deploy_mp2.sh                            # defaults
#   REMOTE=chris@mp2.local scripts/deploy_mp2.sh     # explicit host
#   SKIP_BUILD=1 scripts/deploy_mp2.sh               # rsync + re-apply manifests only
#   PUSH_GRAVEL_STORE=1 scripts/deploy_mp2.sh        # also ship the local store
#   MIGRATE_FROM_COMPOSE=1 scripts/deploy_mp2.sh     # one-time: retire compose stack
#   OVERLAY=hitorro scripts/deploy_mp2.sh            # apply a different overlay
#                                                    # (default mp2; see k8s/README.md)
#
set -euo pipefail

REMOTE="${REMOTE:-chris@mp2.local}"
OVERLAY="${OVERLAY:-mp2}"                      # k8s/overlays/<name>
REMOTE_BASE="${REMOTE_BASE:-\$HOME/code}"      # expanded server-side
# Must match the hostPath PVs in k8s/overlays/mp2/volumes.yaml.
DATA_DIR="${DATA_DIR:-\$HOME/amiga-data}"      # expanded server-side
BIND_PORT="${BIND_PORT:-8765}"                 # hostPort in k8s/base/web.yaml
KUBECTL="${KUBECTL:-microk8s kubectl}"
REGISTRY="${REGISTRY:-localhost:32000/boingtrace}"
SKIP_BUILD="${SKIP_BUILD:-0}"
PUSH_GRAVEL_STORE="${PUSH_GRAVEL_STORE:-0}"
MIGRATE_FROM_COMPOSE="${MIGRATE_FROM_COMPOSE:-0}"   # one-time cutover, see k8s/README.md
# Some remotes (mp2.local) have a stale Rancher Desktop *current* context
# even though the system-docker socket is the one that's actually
# listening. Pin to the system socket explicitly via DOCKER_HOST.
REMOTE_DOCKER_HOST="${REMOTE_DOCKER_HOST:-unix:///var/run/docker.sock}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AK_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
GR_DIR="$(cd "$AK_DIR/../gravel" && pwd)"

# Image tag: short shas of both repos (+ -dirty) and a timestamp, so every
# rollout pulls what was just built even though the rsynced tree on the
# remote isn't a git checkout.
_rev() {
  local r; r=$(git -C "$1" rev-parse --short HEAD 2>/dev/null || echo nogit)
  [[ -n "$(git -C "$1" status --porcelain --untracked-files=no 2>/dev/null)" ]] && r="$r-dirty"
  echo "$r"
}
TAG="${TAG:-$(_rev "$AK_DIR")-g$(_rev "$GR_DIR")-$(date +%Y%m%d%H%M%S)}"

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
# 5. Build both images with the host docker, push to the microk8s registry.
# --------------------------------------------------------------------------
if [[ "$SKIP_BUILD" == "1" ]]; then
  TAG=$(ssh "$REMOTE" "$KUBECTL -n boingtrace get deploy amiga-knowledge \
          -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null" | sed 's/.*://')
  TAG="${TAG:-latest}"
  echo "==> SKIP_BUILD=1 → re-applying manifests with current tag $TAG"
else
  echo "==> docker build + push ($REGISTRY, tag $TAG)"
  ssh "$REMOTE" "
    set -euo pipefail
    export DOCKER_HOST=$REMOTE_DOCKER_HOST
    docker build -t $REGISTRY/amiga-knowledge:$TAG -t $REGISTRY/amiga-knowledge:latest $REMOTE_BASE/amiga_knowledge
    docker build -t $REGISTRY/gravel:$TAG          -t $REGISTRY/gravel:latest          $REMOTE_BASE/gravel
    for img in amiga-knowledge gravel; do
      docker push -q $REGISTRY/\${img}:$TAG
      docker push -q $REGISTRY/\${img}:latest
    done
  "
fi

# --------------------------------------------------------------------------
# 6. Apply the mp2 overlay pinned to this build's tag; wait for rollout.
#    The old docker compose containers must be gone first: they hold :8765,
#    and two gravel processes must never open the same store.
# --------------------------------------------------------------------------
ssh "$REMOTE" "
  set -euo pipefail
  export DOCKER_HOST=$REMOTE_DOCKER_HOST
  if [[ -n \"\$(docker ps -aq -f name='^(amiga-knowledge|gravel-server)\$')\" ]]; then
    if [[ '$MIGRATE_FROM_COMPOSE' != 1 ]]; then
      echo '!! docker compose containers amiga-knowledge/gravel-server still exist.'
      echo '!! Re-run with MIGRATE_FROM_COMPOSE=1 to take them down and cut over.'
      exit 3
    fi
    echo '==> MIGRATE_FROM_COMPOSE=1 → docker compose down + drop cron watchdog'
    cd $REMOTE_BASE/amiga_knowledge && docker compose down
    crontab -l 2>/dev/null | grep -v 'amiga_knowledge/scripts/watchdog.sh' | crontab - || true
  fi
"

echo "==> apply k8s/overlays/$OVERLAY (tag $TAG)"
ssh "$REMOTE" "
  set -euo pipefail
  cd $REMOTE_BASE/amiga_knowledge
  $KUBECTL kustomize k8s/overlays/$OVERLAY \
    | sed -E 's#($REGISTRY/[a-z-]+):latest#\\1:$TAG#' \
    | $KUBECTL apply -f -
  $KUBECTL -n boingtrace rollout status deploy/gravel          --timeout=180s
  $KUBECTL -n boingtrace rollout status deploy/amiga-knowledge --timeout=300s
"

# --------------------------------------------------------------------------
# 7. Verify.
# --------------------------------------------------------------------------
echo "==> verifying"
ssh "$REMOTE" "
  set -e
  echo '--- pods ---'
  $KUBECTL -n boingtrace get pods -o wide
  echo
  echo '--- gravel /v1/stats (from the web pod) ---'
  $KUBECTL -n boingtrace exec deploy/amiga-knowledge -- curl -fsS http://gravel:8766/v1/stats || echo 'gravel not reachable'
  echo
  echo
  echo '--- boingtrace /api/health?deep=1 ---'
  curl -fsS 'http://127.0.0.1:$BIND_PORT/api/health?deep=1' || echo 'boingtrace not reachable'
"

cat <<EOF

==> done.  http://${REMOTE#*@}:$BIND_PORT/

If the gravel store is empty (Chip: 0 etc.), run the ingest in the web pod:
  ssh $REMOTE $KUBECTL -n boingtrace exec deploy/amiga-knowledge -- python3 -m ingest.all

Or re-run this script with PUSH_GRAVEL_STORE=1 to ship the local store,
then: scripts/stack.sh restart gravel
EOF
