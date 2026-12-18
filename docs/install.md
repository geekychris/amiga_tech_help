# Install

Two paths:

- **Local dev** — Python venv, your own `ollama` running. Good for poking
  at the code.
- **Kubernetes (microk8s)** — how production runs on `mp2.local`. See
  [Kubernetes on mp2](#kubernetes-on-mp2-production) and `k8s/README.md`.
- **Docker compose on Linux**: a single-host setup. mp2 ran this way
  until 2026-11 and it still works anywhere.

## Prerequisites

| | Local dev | Docker |
|---|-----------|--------|
| Python 3.11+ | required | bundled in image |
| KiCad 9 CLI (`kicad-cli`) | for the SVG fallback cache | bundled in image |
| Docker + compose plugin | — | required |
| `wget`, `git`, `curl` | required | bundled in image |
| Ollama | required (anywhere reachable) | required (anywhere reachable) |
| Playwright + Chromium | only if you crawl EAB | bundled in image |
| `yt-dlp` | only if you crawl YouTube | bundled in image |

The app talks to Ollama over HTTP. It does **not** care where Ollama
runs. The default URL is `http://spark.local:11434` (resolved via mDNS on
the same LAN); override with `OLLAMA_URL` in `.env`.

## Local dev

```bash
git clone https://github.com/<you>/amiga_knowledge && cd amiga_knowledge

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt          # see requirements section below

# vendored runtimes (KiCanvas + pdf.js)
bash scripts/setup_vendor.sh

# clone KiCad board repos + build the inventory
bash scripts/setup_kicad.sh

# (optional) mirror the AmigaWiki schematic PDFs
bash crawl/mirror_amigawiki_schematics.sh

# (optional) mirror the Hertell wordpress (~2.5 GB, slow)
bash crawl/mirror_hertell.sh
python3 -m extract.run_hertell

# extract refdes from PDFs (mechanical)
python3 -m extract.pdf_refdes
python3 -m extract.pdf_refdes_pages
python3 -m extract.pdf_refdes_xy
python3 -m extract.chip_refdes_map

# build the SQLite knowledge DB + per-board indexes
python3 -m api.db
python3 -m extract.board_positions
python3 -m extract.kicad_sheets

# embed sections (needs Ollama; skip if you only want FTS search)
OLLAMA_URL=http://127.0.0.1:11434 python3 -m extract.embed

# start the server
BOINGTRACE_SECRET_KEY=$(head -c 32 /dev/urandom | base64) \
  OLLAMA_URL=http://127.0.0.1:11434 \
  uvicorn api.server:app --host 127.0.0.1 --port 8765 --reload
```

Visit `http://127.0.0.1:8765/viewer/`. Set `BOINGTRACE_ADMIN_PASSWORD`
(min 8 chars) before the first start: it becomes the password of the
bootstrap user `admin` (changed at first login). No password is generated
or printed; without the variable, and with no existing admin, no admin is
created and an error is logged. To use single sign-on instead, see
"Sign-in" in the README.

### Local env vars

| Var | Default | Purpose |
|-----|---------|---------|
| `BOINGTRACE_ADMIN_PASSWORD` | unset | first-run `admin` password (min 8 chars); never logged |
| `OIDC_ISSUER`, `OIDC_CLIENT_ID`, … | unset | optional OIDC sign-in, see README "Sign-in" |
| `BOINGTRACE_SECRET_KEY` | generated → `processed/.secret_key` | HMAC secret for the session cookie |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama base URL |
| `CHAT_MODEL` | `llama3.2:latest` | model for `/api/advise` |
| `EMBED_MODEL` | `nomic-embed-text` | embedding model |
| `LOG_LEVEL` | `INFO` | python logging level |
| `KICAD_CLI` | `/usr/bin/kicad-cli` | SVG cache builder |
| `SKIP_EAB`, `SKIP_YOUTUBE` | `1` | crawler opt-ins |

`BOINGTRACE_SECRET_KEY` is preferred over the file. If you set it, the
session cookies in any DB you copy across machines will still validate
against the same key.

### Requirements file

The repo's exact `requirements.txt` is the source of truth; what's
listed here is the conceptual set:

```
fastapi
uvicorn[standard]
pydantic >= 2
bcrypt
beautifulsoup4
pdfplumber
playwright            # for EAB
yt-dlp                # for YouTube
```

`playwright install chromium` is a separate step the first time.

## Kubernetes on mp2 (production)

mp2 runs the stack on single-node microk8s, namespace `boingtrace`.
Manifests, the compose→k8s mapping and rollback live in
[`k8s/README.md`](../k8s/README.md). From the dev machine:

```bash
scripts/deploy_mp2.sh        # rsync, docker build, push to localhost:32000, apply k8s/overlays/mp2
scripts/stack.sh status      # health of spark + mp2
scripts/stack.sh setup       # first-run scripts/install.sh as a Job (see "First-run setup" below)
scripts/stack.sh logs web    # first boot prints the bootstrap admin password
```

Host prerequisites: microk8s with the `dns`, `registry` and
`hostpath-storage` addons, Docker for building images, and CoreDNS
forwarding the `local` zone to an mDNS bridge so pods resolve
`spark.local`. Data stays in `/home/chris/amiga-data`, mounted through
the static PVs in `k8s/overlays/mp2/volumes.yaml`. The pods read config
from the `boingtrace-config` ConfigMap in `k8s/base/kustomization.yaml`,
not from `.env`. The auth key comes from `processed/.secret_key`, so
sessions survive restarts.

For a one-off command in the running app, use
`microk8s kubectl -n boingtrace exec deploy/amiga-knowledge -- <cmd>`
wherever the compose instructions below say `docker compose exec web <cmd>`.

## Docker compose on Linux

A typical single-host shape (this is how mp2 ran before Kubernetes):

- Host Ubuntu 22.04 with Docker.
- Repo cloned to `~/amiga_knowledge`.
- Data dir on the host at `/home/chris/amiga-data`. Bind-mounted into
  `/app/raw`, `/app/processed`, `/app/kicad`, `/app/logs`,
  `/app/viewer/vendor`.
- `network_mode: host` so the container can reach Ollama on
  `spark.local` (via the host's avahi).
- `.env` carries `DATA_DIR`, `BIND_ADDR`, `BIND_PORT`, `OLLAMA_URL`,
  `CHAT_MODEL`.

### One-time host prep

```bash
# Docker
sudo apt install docker.io docker-compose-plugin
sudo usermod -aG docker $USER

# avahi for mDNS so the container can resolve spark.local
sudo apt install avahi-utils libnss-mdns
sudo systemctl enable --now avahi-daemon

# data dir
mkdir -p /home/chris/amiga-data/{raw,processed,kicad,logs,vendor}
```

If you're on a Rancher-Desktop-flavoured machine like mp2, the docker
config can have a `credsStore` that breaks compose. Work around it:

```bash
mkdir -p ~/.docker-amiga
echo '{}' > ~/.docker-amiga/config.json
# then every docker invocation:
export DOCKER_HOST=unix:///var/run/docker.sock
export DOCKER_CONFIG=$HOME/.docker-amiga
```

### Repo + env

```bash
git clone <repo> ~/amiga_knowledge
cd ~/amiga_knowledge

cat > .env <<'EOF'
DATA_DIR=/home/chris/amiga-data
BIND_ADDR=0.0.0.0
BIND_PORT=8765
OLLAMA_URL=http://spark.local:11434
CHAT_MODEL=nemotron:latest
BOINGTRACE_SECRET_KEY=  # set to a base64 of 32 random bytes
EOF

# generate a secret if you didn't have one
head -c 32 /dev/urandom | base64
# paste the result after BOINGTRACE_SECRET_KEY=
```

`BOINGTRACE_SECRET_KEY` is what makes deploys survive container
restarts. If you leave it blank, the server generates one in
`processed/.secret_key` (mode 0600). Either works; the env var is
cleaner.

### First-run setup

```bash
docker compose build
docker compose run --rm setup
```

`scripts/install.sh` (which is what `setup` runs) is the canonical
re-runnable installer. It:

1. Seeds `/app/kicad/_inventory.py` from the image stash if the bind
   mount is empty.
2. Populates `viewer/vendor/` from `scripts/setup_vendor.sh`.
3. Runs `scripts/setup_kicad.sh` — clones every upstream KiCad board
   repo + builds `kicad/_inventory.json` + the SVG cache.
4. Pulls the NetScope amigapcb mirror (~212 MB).
5. Pulls AmigaWiki schematic PDFs (~30 MB, opt out with
   `SKIP_SCHEMATICS=1`).
6. Optionally mirrors Hertell (skip with `SKIP_CORPUS=1`).
7. Optionally crawls EAB (opt in with `SKIP_EAB=0`).
8. Optionally crawls YouTube channels (opt in with `SKIP_YOUTUBE=0`,
   override channels via `YT_CHANNELS`).
9. Runs every `extract.*` step.
10. Builds the SQLite DB via `python3 -m api.db`.
11. Embeds sections (skip with `SKIP_EMBED=1`).

Each step is idempotent — safe to re-run. Setup time on a clean install:
~15 min without EAB/YouTube, much longer with.

### Boot

```bash
docker compose up -d web
docker compose logs -f web
# look for: "bootstrapped admin user 'admin' with password '<token>'"
```

Note the password — `must_change_password=1` forces a change on first
login.

### Visit

- `http://mp2.local:8765/viewer/` (or whatever `BIND_PORT` you set)
- Login as `admin` with the bootstrap password.
- `/viewer/admin.html` — users, feature flags, audit log, LLM log.

## Subsequent ops

### Re-deploy after code changes

On mp2 (Kubernetes), from the dev machine:

```bash
scripts/deploy_mp2.sh      # builds a new tagged image and rolls the Deployments
```

On a compose host:

```bash
docker compose build web
docker compose up -d web   # recreates the container with the new image
```

The web container always picks up source changes via image rebuild. The
bind-mounted `processed/` SQLite + data survives.

### Rebuild only the corpus DB

```bash
docker compose exec web python3 -m api.db
```

The auxiliary tables (users, flags, audit, llm_log, annotations,
embeddings) survive — `api.db.build` drops only corpus tables.

### Add a new admin

```bash
docker compose exec -e ALICE_TEMP_PW web python3 -c "
import os
from api import auth
u = auth.create_user('alice', os.environ['ALICE_TEMP_PW'], 'Alice', is_admin=True)
print(u)
"
```

(They'll be prompted to change `alice-temp-pw` on first login.)

### Add a new feature flag

Edit `api/auth.py` → `KNOWN_FLAGS`, redeploy. The DB row gets created on
next boot via `INSERT OR IGNORE` in `auth.ensure_schema`.

## Troubleshooting

**`/api/advise` returns 404 model not pulled.** Ollama is up but the
model isn't pulled on it. Either pull on the Ollama host (`ollama pull
nemotron:latest`), pick a model that is pulled, or change `CHAT_MODEL`
in `.env`.

**`spark.local` doesn't resolve.** mDNS isn't reaching the container.
Make sure the host has `avahi-daemon` running and `libnss-mdns`
installed; the container needs `/run/avahi-daemon/socket` bind-mounted
(this is already in `docker-compose.yml`). Test from the container:

```bash
docker compose exec web getent hosts spark.local
```

On Kubernetes, pods resolve `.local` through cluster DNS rather than
avahi. Check that CoreDNS still has the `local:53` block forwarding to the
`mdns-dns` service in namespace `local-dns`:

```bash
microk8s kubectl -n kube-system get cm coredns -o jsonpath='{.data.Corefile}'
microk8s kubectl -n boingtrace exec deploy/amiga-knowledge -- getent hosts spark.local
```

**"Login required" loop on every page.** The cookie isn't getting set.
Common causes: clock skew between client and server (cookie expires
immediately), missing `BOINGTRACE_SECRET_KEY` after a container recreate
(if you didn't set it via env, regenerated `.secret_key` invalidates old
cookies). Either set the env var or clear cookies and re-login.

**Embeddings fail with dim mismatch.** You changed `EMBED_MODEL` without
re-embedding. Drop `section_embeddings`, run `extract.embed` again.

**Schematic PDF returns 404.** The viewer requests `/pdfs/<file>` which
maps to `raw/amigawiki/<latest-date>/pdfs/<file>`. If the mirror dir
doesn't exist yet, run `crawl/mirror_amigawiki_schematics.sh`.

**EAB Playwright hangs.** The Anubis challenge took longer than 30 s.
Re-run; usually transient. If persistent, EAB may have updated its
challenge — check `crawl/eab_playwright.py:_wait_for_real_page`.

**KiCad board renders empty.** KiCanvas requires KiCad 6+ sexpr. The
inventory tags each board with `kicanvas: true|false` based on the file
version. Boards stuck at KiCad 5 either need the
`scripts/upgrade_kicad_pcbs.sh` upgrade pass or fall back to the SVG
viewer. See [extending.md](extending.md) for the upgrade procedure.
