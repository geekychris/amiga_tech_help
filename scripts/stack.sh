#!/usr/bin/env bash
# Check / restart the deployed BoingTrace stack from any machine with ssh
# access to both hosts:
#
#   spark  — LLM host. systemd units: ollama (:11434, what the app uses)
#            and nemotron (llama.cpp server, :30000).
#   mp2    — app host. microk8s, namespace `boingtrace`: Deployments
#            amiga-knowledge (web, hostPort :8765) and gravel (:8766,
#            cluster-internal). Liveness probes do the self-healing the old
#            cron watchdog did. Manifests: k8s/; deploy: scripts/deploy_mp2.sh.
#
# Usage:
#   scripts/stack.sh status            # one-screen health report (default)
#   scripts/stack.sh restart web       # kubectl rollout restart
#   scripts/stack.sh restart gravel
#   scripts/stack.sh restart llm       # sudo systemctl restart ollama on spark (prompts)
#   scripts/stack.sh restart nemotron
#   scripts/stack.sh up                # scale both Deployments back to 1
#   scripts/stack.sh down              # scale both to 0 (data untouched)
#   scripts/stack.sh logs [web|gravel|ollama|nemotron]
#   scripts/stack.sh embed             # Job: rebuild embeddings + vec index
#   scripts/stack.sh setup             # Job: first-run scripts/install.sh
#
# Exit status of `status` is non-zero if anything the app needs is down,
# so it can be used from cron / monitoring too.
set -uo pipefail

SPARK="${SPARK:-chris@spark.local}"
MP2="${MP2:-chris@mp2.local}"
MP2_DIR="${MP2_DIR:-code/amiga_knowledge}"   # relative to remote $HOME
KUBECTL="${KUBECTL:-microk8s kubectl}"
NS="${NS:-boingtrace}"
WEB_PORT="${WEB_PORT:-8765}"
LLM_URL="${LLM_URL:-http://spark.local:11434}"
NEMOTRON_URL="${NEMOTRON_URL:-http://spark.local:30000}"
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
  seen=0
  while read -r name ready want image; do
    [[ -z "$name" ]] && continue
    seen=$((seen + 1))
    if [[ "$want" != 0 && "$ready" == "$want" ]]; then
      ok "deploy/$name: $ready/$want ready (${image##*/})"
    else
      bad "deploy/$name: $ready/$want ready (${image##*/})"
    fi
  done < <(ssh "${SSH_OPTS[@]}" "$MP2" \
    "$KUBECTL -n $NS get deploy amiga-knowledge gravel --no-headers -o 'custom-columns=N:.metadata.name,R:.status.readyReplicas,W:.spec.replicas,I:.spec.template.spec.containers[0].image'" 2>/dev/null)
  [[ $seen == 2 ]] || bad "expected 2 Deployments in namespace $NS, found $seen"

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
  [[ $FAIL == 0 ]] && echo "${G}ALL OK${N}  →  http://mp2.local:$WEB_PORT/" || echo "${R}PROBLEMS FOUND${N}"
  return $FAIL
}

kc() { ssh "${SSH_OPTS[@]}" "$MP2" "$KUBECTL -n $NS $*"; }

# Launch a Job from k8s/jobs/<name>.yaml on the image the web Deployment runs.
job() {
  local img
  img=$(kc get deploy amiga-knowledge -o "jsonpath='{.spec.template.spec.containers[0].image}'") || exit 1
  ssh "${SSH_OPTS[@]}" "$MP2" "sed 's#__IMAGE__#$img#' $MP2_DIR/k8s/jobs/$1.yaml | $KUBECTL create -f -"
  echo "follow with: ssh $MP2 $KUBECTL -n $NS logs -f -l app.kubernetes.io/name=$1"
}

cmd="${1:-status}"; shift || true
case "$cmd" in
  status) status; exit $? ;;
  up)     kc scale deploy/gravel deploy/amiga-knowledge --replicas=1 ;;
  down)   kc scale deploy/gravel deploy/amiga-knowledge --replicas=0 ;;
  restart)
    case "${1:-}" in
      web)      kc rollout restart deploy/amiga-knowledge && kc rollout status deploy/amiga-knowledge ;;
      gravel)   kc rollout restart deploy/gravel && kc rollout status deploy/gravel ;;
      llm|ollama) ssh -t "$SPARK" "sudo systemctl restart ollama" ;;
      nemotron) ssh -t "$SPARK" "sudo systemctl restart nemotron" ;;
      *) echo "restart what? web | gravel | llm | nemotron" >&2; exit 2 ;;
    esac ;;
  logs)
    case "${1:-web}" in
      web)      ssh "$MP2" "$KUBECTL -n $NS logs --tail 100 -f deploy/amiga-knowledge" ;;
      gravel)   ssh "$MP2" "$KUBECTL -n $NS logs --tail 100 -f deploy/gravel" ;;
      ollama)   ssh "$SPARK" "journalctl -u ollama -n 100 -f" ;;
      nemotron) ssh "$SPARK" "journalctl -u nemotron -n 100 -f" ;;
    esac ;;
  # Jobs run in their own pod, so a web restart doesn't kill them.
  embed)  job embed ;;   # resumable: already-embedded sections are skipped
  setup)  job setup ;;
  *) sed -n '2,26p' "$0"; exit 2 ;;
esac
