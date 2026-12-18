#!/usr/bin/env bash
# Register Boing Schema as an OIDC client with the site's cloud-stack Access
# console, the same way cloud-stack's own app deploys do
# (cloud-stack deploy/lib/oidc.sh, docs/ACCESS.md):
#
#   1. make the client secret as a Kubernetes Secret in the app's namespace,
#      on the app's host, if it doesn't exist yet (never printed or copied);
#   2. read its SHA-256 there;
#   3. PUT /v1/access/apps/<client id> with the app's name, roles, redirect
#      URIs and that hash, through the cloud-stack api pod (which holds the
#      API token), so no secret or token leaves either host.
#
#   scripts/register-access-app.sh [--dry-run]
#
# Settings (environment; defaults are the Belmont site):
#   APP_SSH          ssh target of the app's host         (default chris@mp2.local)
#   APP_KUBECTL      kubectl there                       (default "microk8s kubectl")
#   NAMESPACE        the app's namespace                 (default boingtrace)
#   SECRET_NAME      Secret holding key client-secret    (default boingschema-oidc)
#   CS_SSH           ssh target of the site's cloud-stack (default chris@192.168.1.177)
#   CS_KUBECTL       kubectl there                       (default kubectl)
#   CS_NAMESPACE     cloud-stack's namespace             (default cloudstack)
#   CLIENT_ID        default boingschema
#   APP_URL          default https://boingschema.hitorro.com
#
# Idempotent: an existing Secret is kept, and the PUT updates the client.
# Rotating: delete the Secret and rerun, then restart the web pod.
set -euo pipefail

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

APP_SSH="${APP_SSH:-chris@mp2.local}"
APP_KUBECTL="${APP_KUBECTL:-microk8s kubectl}"
NAMESPACE="${NAMESPACE:-boingtrace}"
SECRET_NAME="${SECRET_NAME:-boingschema-oidc}"
CS_SSH="${CS_SSH:-chris@192.168.1.177}"
CS_KUBECTL="${CS_KUBECTL:-kubectl}"
CS_NAMESPACE="${CS_NAMESPACE:-cloudstack}"
CLIENT_ID="${CLIENT_ID:-boingschema}"
APP_URL="${APP_URL:-https://boingschema.hitorro.com}"
APP_URL="${APP_URL%/}"

[[ "$CLIENT_ID" =~ ^[a-z0-9-]+$ ]] || { echo "CLIENT_ID must be a DNS label: $CLIENT_ID" >&2; exit 2; }
[[ "$APP_URL" =~ ^https://[a-z0-9.-]+(:[0-9]+)?$ ]] || { echo "APP_URL must be https://host[:port]: $APP_URL" >&2; exit 2; }

# routes is empty: the proxy route stays exposure: public and the app does
# its own sign-in. Moving the route to exposure: login later means adding
# "routes":["boingschema"] here (docs/ACCESS.md, "Exposure: login plus OIDC").
CLIENT_JSON="$(printf '{"name":"Boing Schema","roles":["viewer","editor","admin"],"routes":[],"redirectUris":["%s/auth/oidc/callback"],"postLogoutRedirectUris":["%s/"],"public":false}' "$APP_URL" "$APP_URL")"

if [[ $DRY_RUN == 1 ]]; then
  echo "[dry-run] on $APP_SSH: make Secret $NAMESPACE/$SECRET_NAME (key client-secret) if absent"
  echo "[dry-run] on $CS_SSH: PUT /v1/access/apps/$CLIENT_ID via deploy/cloudstack-api with"
  echo "          $CLIENT_JSON + secretSha256"
  exit 0
fi

echo "==> client secret $NAMESPACE/$SECRET_NAME on $APP_SSH"
ssh -o ConnectTimeout=15 "$APP_SSH" "bash -c $(printf '%q' "set -e; K='$APP_KUBECTL'; NS='$NAMESPACE'; N='$SECRET_NAME'
  \$K create namespace \"\$NS\" --dry-run=client -o yaml | \$K apply -f - >/dev/null
  if ! \$K -n \"\$NS\" get secret \"\$N\" >/dev/null 2>&1; then
    \$K -n \"\$NS\" create secret generic \"\$N\" --from-literal=client-secret=\"\$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=\n')\" >/dev/null
    echo '  made the client secret (not shown)'
  else
    echo '  kept the existing client secret (not shown)'
  fi")"

HASH="$(ssh -o ConnectTimeout=15 "$APP_SSH" "$APP_KUBECTL -n '$NAMESPACE' get secret '$SECRET_NAME' -o jsonpath='{.data.client-secret}' | base64 -d | sha256sum | cut -d' ' -f1")"
[[ "$HASH" =~ ^[0-9a-f]{64}$ ]] || { echo "couldn't read the client secret's hash on $APP_SSH" >&2; exit 1; }

BODY="$(printf '%s' "$CLIENT_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); d["secretSha256"]=sys.argv[1]; print(json.dumps(d))' "$HASH")"

echo "==> registering OIDC client $CLIENT_ID with cloud-stack on $CS_SSH"
OUT="$(printf '%s' "$BODY" | ssh -o ConnectTimeout=15 "$CS_SSH" "bash -c $(printf '%q' "$CS_KUBECTL -n '$CS_NAMESPACE' exec -i deploy/cloudstack-api -c api -- sh -c 'curl -sS -o /tmp/oidc-app.json -w \"%{http_code}\" -X PUT -H \"Authorization: Bearer \$API_BEARER_TOKEN\" -H \"Content-Type: application/json\" --data-binary @- http://127.0.0.1:8080/v1/access/apps/$CLIENT_ID; echo; head -c 400 /tmp/oidc-app.json; rm -f /tmp/oidc-app.json'")")"
case "$(printf '%s' "$OUT" | head -1)" in
  200) ;;
  *) echo "registering $CLIENT_ID failed: $OUT" >&2; exit 1 ;;
esac

cat <<DONE

Done. Client:   $CLIENT_ID  (roles viewer, editor, admin)
Redirect URI:   $APP_URL/auth/oidc/callback
Secret:         $NAMESPACE/$SECRET_NAME on $APP_SSH (key client-secret, not shown)
Next: grant people a role for Boing Schema in Access, then
      OVERLAY=hitorro scripts/deploy_mp2.sh
DONE
