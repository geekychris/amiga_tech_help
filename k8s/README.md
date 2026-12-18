# BoingTrace on Kubernetes

Production (mp2.local) runs on single-node microk8s in namespace
`boingtrace`. `docker-compose.yml` at the repo root is kept for local
development.

```
k8s/
  base/                 host-neutral: Deployments, Services, PVCs, ConfigMap
    web.yaml            amiga-knowledge (uvicorn), hostPort 8765
    gravel.yaml         gravel-server, ClusterIP gravel:8766
    pvcs.yaml           raw, processed, kicad, logs, vendor, gravel-store
  overlays/mp2/         registry image names + hostPath PVs over ~/amiga-data
  overlays/hitorro/     mp2 + OIDC sign-in against the site's shared login
  jobs/                 on-demand Jobs (embed, setup) — not in the kustomization
```

| compose                         | kubernetes                                        |
|---------------------------------|---------------------------------------------------|
| `network_mode: host`, :8765     | `hostPort: 8765` → same URL, http://mp2.local:8765/ |
| gravel on 127.0.0.1:8766        | Service `gravel:8766`, cluster-internal only      |
| avahi socket for `*.local`      | CoreDNS forwards `local` to the mDNS bridge (`local-dns` ns) |
| healthcheck + cron watchdog     | startup/readiness/liveness probes                 |
| `.env`                          | ConfigMap `boingtrace-config` (base/kustomization.yaml) |
| bind mounts `$DATA_DIR/*`       | static hostPath PVs, same directories             |
| `docker compose run setup`      | `scripts/stack.sh setup` (Job)                    |

Images: `scripts/deploy_mp2.sh` builds both with docker on mp2, tags them
`<ak-sha>-g<gravel-sha>-<timestamp>`, pushes to the microk8s registry
(`localhost:32000/boingtrace/*`) and applies the overlay with that tag.
The gravel Dockerfile lives in the gravel repo (`../gravel`).

## Day to day

```
scripts/deploy_mp2.sh            # build, push, roll out
scripts/stack.sh status          # health of spark + mp2
scripts/stack.sh restart web     # or gravel
scripts/stack.sh logs web
scripts/stack.sh embed           # rebuild embeddings as a Job
ssh mp2.local microk8s kubectl -n boingtrace get all
```

## Sign-in: local accounts or OIDC

The base is provider-neutral: local accounts, with the first `admin`
password optionally taken from Secret `boingtrace-admin` (key `password`,
min 8 chars; never generated or logged).

The `hitorro` overlay (mp2 + OIDC) signs users in through the site's
Access console. Cutover, after review:

```
ACCESS_URL=https://<access-console> ACCESS_ADMIN_TOKEN=... \
  KUBECTL="microk8s kubectl" scripts/register-access-app.sh   # client + Secret boingschema-oidc
# put the printed issuer in k8s/overlays/hitorro/web-oidc-patch.yaml (OIDC_ISSUER)
OVERLAY=hitorro scripts/deploy_mp2.sh
```

Grant users `viewer`/`editor`/`admin` in Access. The proxy route stays
`exposure: public`: the app does its own sign-in. Password login is off in
this overlay; add `LOCAL_LOGIN=true` to the patch for break-glass access.
Rollback: `OVERLAY=mp2 scripts/deploy_mp2.sh` (local accounts again; no
data changes). The Access API calls in the register script are marked
ASSUMED and must be diffed against Procure's script before the live run.

## One-time cutover from docker compose

```
MIGRATE_FROM_COMPOSE=1 scripts/deploy_mp2.sh
```

The script builds and pushes first, then runs `docker compose down` (it
removes the containers and leaves the data and images alone), removes
the watchdog cron entry, and applies the manifests. The deploy refuses to
apply while the compose containers still exist, because they hold :8765
and two gravel processes must never open the same store.

## Rollback to compose

The data was never moved, so rollback is two commands on mp2:

```
microk8s kubectl -n boingtrace scale deploy --all --replicas=0
cd ~/code/amiga_knowledge && docker compose up -d gravel web
```

(`docker compose up` needs the `amiga-knowledge:latest` / `gravel:latest`
images, which the cutover leaves in place.)
