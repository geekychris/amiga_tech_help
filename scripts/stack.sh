#!/usr/bin/env bash
# Check / restart the deployed BoingTrace stack from any machine with ssh
# access to both hosts:
#
#   spark  — LLM host. systemd units: ollama (:11434, what the app uses)
#            and nemotron (llama.cpp server, :30000).
#   mp2    — app host. docker compose: amiga-knowledge (web, :8765) and
#            gravel-server (:8766, loopback only).
#
# Usage:
#   scripts/stack.sh status            # one-screen health report (default)
#   scripts/stack.sh restart web       # docker compose up -d --force-recreate web
#   scripts/stack.sh restart gravel
#   scripts/stack.sh restart llm       # sudo systemctl restart ollama on spark (prompts)
#   scripts/stack.sh restart nemotron
#   scripts/stack.sh up                # docker compose up -d on mp2 (no rebuild)
#   scripts/stack.sh logs [web|gravel|ollama|nemotron|watchdog]
#   scripts/stack.sh install-watchdog  # cron job on mp2 that self-heals the containers
#
# Exit status of `status` is non-zero if anything the app needs is down,
# so it can be used from cron / monitoring too.
set -uo pipefail

SPARK="${SPARK:-chris@spark.hitorro.com}"
MP2="${MP2:-chris@mp2.hitorro.com}"
MP2_DIR="${MP2_DIR:-code/amiga_knowledge}"   # relative to remote $HOME
WEB_PORT="${WEB_PORT:-8765}"
LLM_URL="${LLM_URL:-http://spark.hitorro.com:11434}"
NEMOTRON_URL="${NEMOTRON_URL:-http://spark.hitorro.com:30000}"
SSH_OPTS=(-o ConnectTimeout=8 -o BatchMode=yes)

if [[ -t 1 ]]; then G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; N=$'\e[0m'; else G= R= Y= N=; fi
FAIL=0
ok()   { printf '  %s✔%s %s\n' "$G" "$N" "$*"; }
bad()  { printf '  %s✘%s %s\n' "$R" "$N" "$*"; FAIL=1; }
warn() { printf '  %s!%s %s\n' "$Y" "$N" "$*"; }

status() {
  echo "spark (LLM host: $SPARK)"
  if ssh "${SSH_OPTS[@]}" "$SPARK" true 2>/dev/null; then
    for u in ollama nemotron; do
      s=$(ssh "${SSH_OPTS[@]}" "$SPARK" "systemctl is-active $u" 2>/dev/null)
      [[ "$s" == active ]] && ok "systemd $u: active" || bad "systemd $u: ${s:-unknown}"
    done
  else
    bad "ssh to $SPARK failed"
  fi

  echo "mp2 → spark (as the app sees it)"
  models=$(ssh "${SSH_OPTS[@]}" "$MP2" \
    "curl -fsS -m5 $LLM_URL/api/tags" 2>/dev/null |
    python3 -c 'import json,sys; print(" ".join(m["name"] for m in json.load(sys.stdin)["models"]))' 2>/dev/null)
  if [[ -n "$models" ]]; then ok "ollama reachable: $models"
  else bad "ollama at $LLM_URL unreachable from mp2"; fi
  if ssh "${SSH_OPTS[@]}" "$MP2" "curl -fsS -m5 $NEMOTRON_URL/health" >/dev/null 2>&1; then
    ok "nemotron llama-server reachable ($NEMOTRON_URL)"
  else warn "nemotron llama-server unreachable ($NEMOTRON_URL) — not used by the app"; fi

  echo "mp2 (app host: $MP2)"
  if ! ssh "${SSH_OPTS[@]}" "$MP2" true 2>/dev/null; then bad "ssh to $MP2 failed"; return; fi
  while read -r name state health; do
    [[ -z "$name" ]] && continue
    if [[ "$state" == running && ( "$health" == healthy || "$health" == none ) ]]; then
      ok "container $name: $state ($health)"
    else
      bad "container $name: $state ($health)"
    fi
  done < <(ssh "${SSH_OPTS[@]}" "$MP2" \
    'for c in amiga-knowledge gravel-server; do docker inspect -f "{{.Name}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}" $c 2>/dev/null | sed "s#^/##" || echo "$c missing -"; done')

  h=$(ssh "${SSH_OPTS[@]}" "$MP2" "curl -fsS -m10 'http://127.0.0.1:$WEB_PORT/api/health?deep=1'" 2>/dev/null)
  if [[ -z "$h" ]]; then
    bad "web /api/health not responding on :$WEB_PORT"
  else
    echo "$h" | G="$G" R="$R" Y="$Y" N="$N" python3 -c '
import json, os, sys
h = json.load(sys.stdin)
G, R, Y, N = (os.environ[k] for k in "GRYN")
def line(good, msg, hard=True):
    mark = f"{G}✔{N}" if good else (f"{R}✘{N}" if hard else f"{Y}!{N}")
    print(f"  {mark} {msg}")
    return good or not hard
okall = True
st = h.get("status")
okall &= line(st == "ok", f"web /api/health: {st}")
okall &= line(h.get("gravel", False), "web → gravel")
okall &= line(h.get("ollama", False), "web → ollama")
emb, sec = h.get("embeddings", 0), h.get("sections", 0)
okall &= line(emb > 0, f"embeddings: {emb}/{sec} sections" + ("" if emb else "  (Ask AI has no retrieval context — run: scripts/stack.sh embed)"))
line(h.get("vec_index", False), "sqlite-vec index built" if h.get("vec_index") else "sqlite-vec index missing (semantic search uses slow path)", hard=False)
sys.exit(0 if okall else 1)
' || FAIL=1
  fi
  echo
  [[ $FAIL == 0 ]] && echo "${G}ALL OK${N}  →  http://mp2.hitorro.com:$WEB_PORT/" || echo "${R}PROBLEMS FOUND${N}"
  return $FAIL
}

compose() { ssh "${SSH_OPTS[@]}" "$MP2" "cd $MP2_DIR && docker compose $*"; }

cmd="${1:-status}"; shift || true
case "$cmd" in
  status) status; exit $? ;;
  up)     compose up -d gravel web ;;
  restart)
    case "${1:-}" in
      web)      compose up -d --force-recreate --no-deps web ;;
      gravel)   compose up -d --force-recreate gravel ;;
      llm|ollama) ssh -t "$SPARK" "sudo systemctl restart ollama" ;;
      nemotron) ssh -t "$SPARK" "sudo systemctl restart nemotron" ;;
      *) echo "restart what? web | gravel | llm | nemotron" >&2; exit 2 ;;
    esac ;;
  logs)
    case "${1:-web}" in
      web)      ssh "$MP2" "docker logs --tail 100 -f amiga-knowledge" ;;
      gravel)   ssh "$MP2" "docker logs --tail 100 -f gravel-server" ;;
      ollama)   ssh "$SPARK" "journalctl -u ollama -n 100 -f" ;;
      nemotron) ssh "$SPARK" "journalctl -u nemotron -n 100 -f" ;;
      watchdog) ssh "$MP2" "tail -n 100 -f $MP2_DIR/../amiga-watchdog.log" ;;
    esac ;;
  embed)
    # (Re)build section embeddings + sqlite-vec index. Resumable: already
    # embedded sections are skipped. Runs in its own container so a web
    # restart doesn't kill it.
    compose run -d --rm --no-deps --name ak-embed web \
      sh -c "'python3 -u -m extract.embed && python3 -m api.vec'"
    echo "started; follow with: ssh $MP2 docker logs -f ak-embed" ;;
  install-watchdog)
    ssh "$MP2" "chmod +x $MP2_DIR/scripts/watchdog.sh && \
      ( crontab -l 2>/dev/null | grep -v 'amiga_knowledge/scripts/watchdog.sh'; \
        echo '*/5 * * * * \$HOME/$MP2_DIR/scripts/watchdog.sh >> \$HOME/code/amiga-watchdog.log 2>&1' ) | crontab - && crontab -l" ;;
  *) sed -n '2,24p' "$0"; exit 2 ;;
esac
