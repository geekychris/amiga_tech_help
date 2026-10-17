#!/usr/bin/env bash
# Self-heal for the docker compose stack on mp2. Installed as a cron job
# (every 5 min) by `scripts/stack.sh install-watchdog`.
#
# `restart: unless-stopped` covers crashes, but docker never restarts a
# container that is merely *unhealthy* (hung uvicorn, wedged gravel), and
# nothing brings back a container that was removed. This does both.
# Silent unless it acts.
set -uo pipefail
export PATH=/usr/local/bin:/usr/bin:/bin:/snap/bin

cd "$(dirname "$0")/.." || exit 1
PORT=$(grep -E '^BIND_PORT=' .env 2>/dev/null | cut -d= -f2); PORT=${PORT:-8765}
log() { echo "$(date '+%F %T') $*"; }

for svc in gravel:gravel-server web:amiga-knowledge; do
  name=${svc#*:}; service=${svc%%:*}
  st=$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$name" 2>/dev/null)
  case "$st" in
    "running healthy"|"running starting"|"running ") ;;
    "running unhealthy")
      log "$name unhealthy → restart"; docker restart "$name" >/dev/null ;;
    *)
      log "$name '${st:-missing}' → compose up"; docker compose up -d "$service" >/dev/null 2>&1 ;;
  esac
done

# Belt and braces: healthcheck can lag; an HTTP probe that times out twice
# in a row means the server is wedged.
if ! curl -fsS -m10 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
  sleep 20
  if ! curl -fsS -m10 "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
    log "web /api/health not answering → restart amiga-knowledge"
    docker restart amiga-knowledge >/dev/null
  fi
fi
