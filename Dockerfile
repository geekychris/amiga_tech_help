# Amiga knowledge / PCB explorer — runtime image.
#
# Stack:
#   - Ubuntu 22.04 LTS (matches mp2.hitorro.com)
#   - Python 3.11 (FastAPI server + extractors)
#   - KiCad 9 from the official KiCad PPA (provides `kicad-cli` for SVG
#     rendering of legacy boards, plus the `pcbnew` Python module used by
#     scripts/upgrade_kicad_pcbs.py to bump KiCad 5 → 8 sexpr)
#   - git, wget, curl (cloning KiCad sources + mirroring corpora)
#
# Volumes the compose file mounts in at runtime:
#   /app/raw         crawled bytes (gitignored upstream, large; ~2.5 GB+)
#   /app/processed   built indexes (sqlite + json)
#   /app/kicad       KiCad clones + SVG cache (gitignored upstream)
#   /app/logs        api log
#   /app/viewer/vendor  KiCanvas + pdf.js vendored downloads
#
# Entrypoint: uvicorn on 0.0.0.0:8765. The compose file decides whether to
# publish that to 127.0.0.1 (the safe default) or 0.0.0.0 (LAN-exposed).

FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive \
    LC_ALL=C.UTF-8 \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# ---- system packages ------------------------------------------------------
# We pin to KiCad 9 via the official kicad-stable PPA so `kicad-cli pcb
# export svg` and the bundled `pcbnew` Python module are both available.
RUN apt-get update && apt-get install -y --no-install-recommends \
        software-properties-common gnupg ca-certificates \
        curl wget git unzip rsync \
        python3 python3-pip python3-venv \
        tzdata \
        libnss-mdns avahi-utils \
        libatomic1 \
    && add-apt-repository -y ppa:kicad/kicad-9.0-releases \
    && apt-get update \
    && apt-get install -y --no-install-recommends kicad \
    && rm -rf /var/lib/apt/lists/* \
 && if ! grep -q mdns /etc/nsswitch.conf; then \
        sed -i 's/^hosts:.*/hosts: files mdns4_minimal [NOTFOUND=return] dns/' /etc/nsswitch.conf; \
    fi

# Where the app lives. We deliberately don't use /opt/ so a bind-mount can
# overlay individual subdirs at runtime without losing the code.
WORKDIR /app

# ---- Python deps ----------------------------------------------------------
# Copy requirements first so dependency installs cache between rebuilds.
COPY requirements.txt /app/requirements.txt
RUN pip3 install --no-cache-dir -r requirements.txt

# Playwright's chromium binary + its system deps. Only the EAB crawler
# uses this; everything else still works if the binary is missing. We
# split the deps install into a single layer so apt-get's footprint
# lives in this one place.
RUN python3 -m playwright install --with-deps chromium

# ---- application code -----------------------------------------------------
# Everything else; .dockerignore keeps large/host-mounted dirs out.
COPY . /app/

# ---- runtime --------------------------------------------------------------
EXPOSE 8765

# The setup script (first-run idempotent) lives at scripts/install.sh and is
# typically called via `docker compose run --rm setup`. The default
# entrypoint just serves; setup is a separate invocation.
ENV PYTHONPATH=/app \
    OLLAMA_URL=http://spark.local:11434 \
    LOG_LEVEL=INFO \
    KICAD_CLI=/usr/bin/kicad-cli

# Stash a copy of the kicad/ helpers OUTSIDE the bind-mounted /app/kicad,
# so scripts/install.sh can seed the helpers into a fresh host volume on
# first run. Otherwise the bind mount would shadow /app/kicad/_inventory.py.
RUN mkdir -p /opt/amiga-stash \
    && cp -a /app/kicad /opt/amiga-stash/kicad

CMD ["uvicorn", "api.server:app", "--host", "0.0.0.0", "--port", "8765"]
