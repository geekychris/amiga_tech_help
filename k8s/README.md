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
