#!/usr/bin/env bash
# Register Boing Schema as an OIDC client in the site's Access console and
# store the client secret as a Kubernetes Secret.
#
#   ACCESS_URL=https://<access-console> ACCESS_ADMIN_TOKEN=... \
#     scripts/register-access-app.sh [--dry-run]
#
# Inputs (environment):
#   ACCESS_URL             base URL of the Access console            (required)
#   ACCESS_ADMIN_TOKEN     admin API token                           (required unless --dry-run)
#   ACCESS_ADMIN_TOKEN_FILE  file holding the token (alternative)
#   CLIENT_ID              default boingschema
#   REDIRECT_URI           default https://boingschema.hitorro.com/auth/oidc/callback
#   NAMESPACE              default boingtrace
#   SECRET_NAME            default boingschema-oidc  (key: client-secret)
#   KUBECTL                default "kubectl"  (e.g. "microk8s kubectl")
#
# Idempotent: an existing client is updated, not duplicated. The secret is
# never printed.
set -euo pipefail

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

ACCESS_URL="${ACCESS_URL:-https://access.example.invalid}"
CLIENT_ID="${CLIENT_ID:-boingschema}"
REDIRECT_URI="${REDIRECT_URI:-https://boingschema.hitorro.com/auth/oidc/callback}"
ROLES=(viewer editor admin)
NAMESPACE="${NAMESPACE:-boingtrace}"
SECRET_NAME="${SECRET_NAME:-boingschema-oidc}"
KUBECTL="${KUBECTL:-kubectl}"

if [[ -n "${ACCESS_ADMIN_TOKEN_FILE:-}" ]]; then
  ACCESS_ADMIN_TOKEN="$(<"$ACCESS_ADMIN_TOKEN_FILE")"
fi
ACCESS_ADMIN_TOKEN="${ACCESS_ADMIN_TOKEN:-}"
if [[ $DRY_RUN == 0 ]]; then
  [[ -n "${ACCESS_URL:-}" && "$ACCESS_URL" != *example.invalid ]] || { echo "ACCESS_URL is required" >&2; exit 2; }
  [[ -n "$ACCESS_ADMIN_TOKEN" ]] || { echo "ACCESS_ADMIN_TOKEN (or _FILE) is required" >&2; exit 2; }
fi

roles_json() { printf '"%s",' "${ROLES[@]}" | sed 's/,$//'; }
CLIENT_JSON="{\"client_id\":\"$CLIENT_ID\",\"name\":\"Boing Schema\",\"redirect_uris\":[\"$REDIRECT_URI\"],\"roles\":[$(roles_json)],\"grant_types\":[\"authorization_code\"],\"pkce\":\"S256\"}"

# ===========================================================================
# ACCESS CONSOLE API  -- ASSUMED, NOT VERIFIED.
# The endpoint paths and payloads below are assumptions: Procure's
# register-access-app.sh (the reference) was not available when this was
# written. Before the live run, diff this block against Procure's script and
# correct the paths / JSON field names. Everything else in this file is
# independent of the Access API.
# ===========================================================================
access_api() {  # method path [json-body]
  local method="$1" path="$2" body="${3:-}"
  local args=(-sS --fail-with-body -X "$method" -H "Authorization: Bearer $ACCESS_ADMIN_TOKEN"
              -H "Content-Type: application/json")
  [[ -n "$body" ]] && args+=(-d "$body")
  curl "${args[@]}" "${ACCESS_URL%/}$path"
}
access_client_exists() { access_api GET "/api/admin/clients/$CLIENT_ID" >/dev/null 2>&1; }
access_upsert_client() {
  if access_client_exists; then access_api PUT "/api/admin/clients/$CLIENT_ID" "$CLIENT_JSON" >/dev/null
  else access_api POST "/api/admin/clients" "$CLIENT_JSON" >/dev/null; fi
}
access_client_secret() {   # prints the secret (rotating it only if none exists)
  access_api POST "/api/admin/clients/$CLIENT_ID/secret" | sed -n 's/.*"client_secret" *: *"\([^"]*\)".*/\1/p'
}
access_issuer() { access_api GET "/.well-known/openid-configuration" | sed -n 's/.*"issuer" *: *"\([^"]*\)".*/\1/p'; }
# ===========================================================================

if [[ $DRY_RUN == 1 ]]; then
  echo "[dry-run] would call Access at $ACCESS_URL"
  echo "[dry-run]   upsert client: $CLIENT_JSON"
  echo "[dry-run]   fetch client secret for $CLIENT_ID"
  echo "[dry-run] would apply Secret $NAMESPACE/$SECRET_NAME:"
  cat <<YAML
apiVersion: v1
kind: Secret
metadata: { name: $SECRET_NAME, namespace: $NAMESPACE }
type: Opaque
data:
  client-secret: <redacted>
YAML
  exit 0
fi

echo "==> registering client $CLIENT_ID at $ACCESS_URL"
access_upsert_client
SECRET="$(access_client_secret)"
[[ -n "$SECRET" ]] || { echo "could not obtain a client secret from Access" >&2; exit 1; }

echo "==> applying Secret $NAMESPACE/$SECRET_NAME"
$KUBECTL -n "$NAMESPACE" create secret generic "$SECRET_NAME" \
  --from-literal=client-secret="$SECRET" --dry-run=client -o yaml | $KUBECTL apply -f - >/dev/null
unset SECRET

ISSUER="$(access_issuer || true)"
cat <<EOF

Done. Client:   $CLIENT_ID  (roles: ${ROLES[*]})
Redirect URI:   $REDIRECT_URI
Secret:         $NAMESPACE/$SECRET_NAME (key client-secret)
Issuer:         ${ISSUER:-<unknown; see the Access console>}
Next: put the issuer in k8s/overlays/hitorro/web-oidc-patch.yaml (OIDC_ISSUER),
grant users a role in Access, then:  OVERLAY=hitorro scripts/deploy_mp2.sh
EOF
