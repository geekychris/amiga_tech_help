# amiga_tech_help

A repair-assistant knowledge base and interactive board explorer for
classic Commodore Amiga computers (A500, A600, A1200, A2000, A3000, A4000,
A4000T, CD32).

The application combines three things:

1. **A crawled & extracted corpus** of community hardware repair knowledge:
   YouTube repair-video transcripts, English Amiga Board threads, the
   long-running [Hertell wordpress](https://wordpress.hertell.nu), plus
   AmigaWiki schematic PDFs and amigapcb.org traced layouts as ground
   truth (13,100 sections on the live instance).
2. **A static-asset board explorer** that renders open-source KiCad
   recreations of Amiga mainboards. KiCad-6+ boards render interactively
   via [KiCanvas](https://kicanvas.org); KiCad-5 legacy files render as
   pan-and-zoom SVGs produced by `kicad-cli`.
3. **A local-LLM "ask the corpus" advisor** that retrieves relevant
   sections via hybrid keyword + embedding search and asks an Ollama-hosted
   model (default `llama3.2`, optional `nemotron`) to produce a
   diagnostic plan whose suggested refdes are validated against the
   schematic ground truth before being returned.

Every refdes pill, chip name, and check button in the UI deep-links to the
exact location on the PCB and to the right page of the schematic.

![Ask AI on the Amiga 2000 board: a diagnosis, cited checks and jump pills next to the interactive PCB](docs/screenshots/02-ask-ai.jpg)

**[Take the screenshot tour →](docs/tour.md)**: the LLM advisor, keyword
and semantic search, the crawled knowledge base and its graph, and the
schematics and boards converted from KiCad 5, NetScope and PDF.

| | |
|---|---|
| [![Boards](docs/screenshots/01-boards.jpg)](docs/tour.md#board-explorer) **Board explorer** | [![Search](docs/screenshots/04-search-keyword-facets.jpg)](docs/tour.md#search-keyword-with-facets-and-semantic) **Search with facets** |
| [![Knowledge graph](docs/screenshots/08-knowledge-graph.jpg)](docs/tour.md#the-crawled-knowledge-base) **Crawled knowledge graph** | [![Converted ReAmiga 3000](docs/screenshots/05-converted-reamiga3000.jpg)](docs/tour.md#converted-schematics-and-boards) **Converted KiCad 5 board** |
| [![Schematic](docs/screenshots/07-schematic-paula.jpg)](docs/tour.md#converted-schematics-and-boards) **Schematic jump (Paula = U200)** | [![NetScope](docs/screenshots/06-netscope-a4000.jpg)](docs/tour.md#converted-schematics-and-boards) **NetScope A4000 layout** |

---

## Table of contents

- [Quick start](#quick-start)
- [What you get](#what-you-get)
- [Setup in detail](#setup-in-detail)
- [Running the app](#running-the-app)
- [Configuration](#configuration)
- [Re-running the crawl](#re-running-the-crawl)
- [API endpoints](#api-endpoints)
- [Project layout](#project-layout)
- [Tests](#tests)
- [Troubleshooting](#troubleshooting)
- [Further reading](#further-reading)

---

## Quick start

Prerequisites:

- macOS or Linux. Tested on macOS 14 (Sonoma) and 15 (Sequoia).
- Python 3.11+.
- [KiCad 9+](https://www.kicad.org/download/) (for `kicad-cli` to render
  legacy KiCad-5 sources to SVG).
- [Ollama](https://ollama.com/) running locally (or on a network host you
  can reach) for the LLM advisor + embeddings.
- git, wget, curl, bash.

```bash
git clone git@github.com:geekychris/amiga_tech_help.git
cd amiga_tech_help

# Python deps
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Vendor KiCanvas (~470 KB, lets you run offline)
bash scripts/setup_vendor.sh

# Clone the open-source KiCad Amiga boards + render their SVG fallbacks
bash scripts/setup_kicad.sh

# Pull required Ollama models (one-time; ~140 MB embed model, ~2 GB chat model)
ollama pull nomic-embed-text
ollama pull llama3.2

# Mirror the corpus + build all indexes (this is the long step — ~2.5 GB
# of HTML+images on first run; ≈30 min at the polite 0.5 s/req throttle)
bash scripts/setup_corpus.sh

# Serve
uvicorn api.server:app --host 127.0.0.1 --port 8765
```

Open [`http://127.0.0.1:8765/viewer/`](http://127.0.0.1:8765/viewer/).

---

## What you get

### Board explorer

The Boards landing page (`/viewer/`) lists every cloned KiCad board, tagged
by how it's rendered:

| Tier | Boards | Renderer | Interaction |
|---|---|---|---|
| **Interactive** | A2000 Rev 6.2 | KiCanvas (WebGL) | layer toggle · click to select · zoom-to-selection |
| **SVG fallback** | A500+ Rämixx · A600 Reborn · A3000 (ReAmiga) · A500 keyboard · CD32 controller | `kicad-cli pcb export svg` (top / silk / bottom views) | pan · zoom · highlighted "jump to refdes" callout |
| **PDF only** | A1200 · CD32 mainboard · A4000 (Acill's KiCad-9-nightly source we can't render) | AmigaWiki PDFs | per-page anchor (`#page=N`) |

Click a board card to open it. The right-hand sidebar has three tabs:

- **Ask** — natural-language symptom advisor (calls the local LLM).
- **Lookup** — typed `refdes=U175` or `chip=Paula` queries against the
  structured index.
- **Search** — FTS5 keyword search across the whole corpus.

Every result in every tab surfaces clickable pills for jumping to the part
on the PCB *and* the matching place on the schematic.

### Schematic viewer (`/viewer/sch.html`)

When you click `Sch` next to a refdes pill, or click a chip name (e.g.
**Paula** on A2000), a new tab opens with:

- the relevant KiCad sheet (rendered via `kicad-cli sch export svg`)
- the target refdes auto-located via the SVG's `<text>` labels
- a pulsing orange highlight box drawn around it
- a sidebar listing every refdes on the sheet as clickable pills
- pan/zoom for navigating freely

For chip-name jumps we use the index built by `extract.kicad_sheets` —
which reads the actual `(property "Value" ...)` field of each placed
symbol — so **Paula** on A2000 resolves to **U200**, on ReAmiga 3000 to
**U400**, etc. The destination is the actual chip on the sheet, not just
the sheet itself.

### LLM advisor (`/api/advise` and the "Ask" tab)

Pipeline per query (e.g. *"my Amiga 4000 shows a yellow screen on boot"*):

1. **Model inference** — regex against the query picks `A4000`.
2. **Hybrid retrieval** — `nomic-embed-text` embeds the query and computes
   cosine against all section embeddings; FTS5 ranks the same query
   lexically; results are merged (60/40 weight) and boosted +0.10 if the
   section mentions the inferred model.
3. **Prompt construction** — top-k sections + the per-model
   schematic-refdes ground-truth list go into a JSON-schema prompt.
4. **LLM call** — Ollama `chat` with `format=json` and temperature 0.1.
5. **Validation** — every refdes in the response is checked against the
   model's schematic; hallucinated refdes are moved to
   `refdes_unvalidated` so the UI can show "⚠ not in schematic" rather
   than rendering a broken jump button.

The result includes:

- a one-paragraph `summary`
- a list of `checks`, each with `step`, `refdes`, `chip`, `why`,
  `schematic` (PDF filename), `section_id`
- `jump_targets` for the UI (deduped, validated)
- the source sections used so the user can read the original prose

---

## Setup in detail

### 1. Python environment

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. KiCad (for SVG rendering of legacy boards)

Install [KiCad 9](https://www.kicad.org/download/). On macOS the standard
`.app` install places `kicad-cli` at:

```
/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli
```

If your install is elsewhere, edit `kicad/_build_svg_cache.py` and update
the `KICAD_CLI` constant.

### 3. Ollama (for the LLM advisor)

Install [Ollama](https://ollama.com/) and start the daemon. Pull the
models we use:

```bash
ollama pull nomic-embed-text        # 137M F16 embeddings
ollama pull llama3.2                # fast chat model (~3.5 GB)
ollama pull nemotron                # optional — much higher quality (~42 GB Q4)
```

The Python side talks to Ollama via plain HTTP. By default we hit
`http://127.0.0.1:11434`; override via `OLLAMA_URL` if Ollama runs on
another host (e.g. `OLLAMA_URL=http://spark.local:11434`).

### 4. Vendor KiCanvas

```bash
bash scripts/setup_vendor.sh
```

This downloads `viewer/vendor/kicanvas.js` once so the viewer doesn't need
internet at runtime.

### 5. KiCad board sources + SVG cache

```bash
bash scripts/setup_kicad.sh
```

Clones (shallow):

- `rhaamo/kicad-amiga2000` → `kicad/amiga2000-rev6.2`     (KiCad 7)
- `iansbremner/ReAmiga-3000---KiCAD` → `kicad/reamiga-3000` (KiCad 5)
- `SukkoPera/Raemixx500` → `kicad/ramixx500`               (KiCad 5)
- `istedman/A600Reborn` → `kicad/a600reborn`               (KiCad 5)
- `Acill/A4000RevB` → `kicad/a4000-acill`                  (KiCad 9 nightly — partial)
- `scratje/a4000` → `kicad/a4000-revB`                     (EAGLE; not renderable)
- `arananet/A4000db` → `kicad/a4000-daughterboard`         (gerbers only)
- `BleuLlama/AmigaSchematics` → `kicad/bleullama-amigaschematics`

Then runs `kicad/_inventory.py` (writes a manifest) and
`kicad/_build_svg_cache.py` (renders ~130 SVGs, ~165 MB total, into
`kicad/_svg_cache/`).

### 6. Corpus mirror + indexes

```bash
bash scripts/setup_corpus.sh
```

Stages:

1. `crawl/mirror_hertell.sh` — wget mirror of `wordpress.hertell.nu` to
   `raw/hertell/<YYYY-MM-DD>/`. Polite 0.5 s/req. Typically ~2.5 GB.
2. `crawl/mirror_amigawiki_schematics.sh` — fetches 23 schematic PDFs to
   `raw/amigawiki/<YYYY-MM-DD>/pdfs/`.
3. `extract.run_hertell` — parses HTML to `processed/hertell/posts.jsonl`
   (per-section records).
4. `extract.pdf_refdes` + `extract.pdf_refdes_pages` — schematic ground
   truth + per-page refdes index from the PDFs.
5. `api.db` — builds `processed/knowledge.sqlite` (sections, FTS5,
   refdes/chip/model indexes, schematic ground truth).
6. `extract.embed` — embeds every section with `nomic-embed-text` and
   stores 768-D vectors as blobs.
7. `extract.board_positions` — parses every `.kicad_pcb` for footprint
   `(refdes, x, y)` and writes `processed/board_positions.json`. Used by
   the SVG viewer to pan-and-highlight.
8. `extract.kicad_sheets` — parses every `.kicad_sch` and legacy `.sch`
   for `(refdes, sheet, value)` and writes `processed/kicad_sheets.json`.
   Used by the chip-name jumps.

The whole thing is idempotent — re-running picks up where it left off and
only does what's actually new.

---

## Running the app

```bash
uvicorn api.server:app --host 127.0.0.1 --port 8765
```

Useful endpoints (all GET unless noted):

- [`/viewer/`](http://127.0.0.1:8765/viewer/) — board landing page
- [`/viewer/board.html?board=amiga2000-rev6.2&pcb=amiga2000.kicad_pcb`](http://127.0.0.1:8765/viewer/board.html?board=amiga2000-rev6.2&pcb=amiga2000.kicad_pcb) — interactive
- [`/viewer/board-svg.html?board=ramixx500&view=top`](http://127.0.0.1:8765/viewer/board-svg.html?board=ramixx500&view=top) — SVG fallback
- [`/viewer/sch.html?svg=...&refdes=U200`](http://127.0.0.1:8765/viewer/sch.html) — schematic viewer
- `/api/stats` — corpus summary
- `/api/llm/health` — verifies the configured Ollama is reachable
- `/docs` — FastAPI's interactive Swagger UI

### With Docker

```bash
cp .env.example .env          # set BOINGTRACE_ADMIN_PASSWORD, DATA_DIR, OLLAMA_URL
docker compose up --build -d  # builds and starts the web service
docker compose run --rm setup # first run only: KiCad sources, corpus, indexes
```

The compose file uses host networking (Linux; on Docker Desktop for macOS,
enable host networking in its settings or run uvicorn directly as above).

The optional **gravel** graph engine (`/api/gravel/*`, the graph explorer)
is off by default; without it those routes answer 502 and
`/api/health?deep=1` reports `gravel: false`; everything else works. Its
source is a separate repository, [geekychris/gravel](https://github.com/geekychris/gravel).
To enable it, clone it next to this repo (or point `GRAVEL_REPO_DIR` at it)
and add the profile:

```bash
git clone https://github.com/geekychris/gravel ../gravel
docker compose --profile gravel up --build
```

---

## Configuration

Everything is read from environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Base URL of the Ollama daemon |
| `EMBED_MODEL` | `nomic-embed-text` | Embedding model name |
| `CHAT_MODEL` | `llama3.2:latest` | Default chat model for `/api/advise` |
| `LOG_LEVEL` | `INFO` | Python logger level (`DEBUG`/`INFO`/`WARNING`) |

To use a remote Ollama (e.g. a workstation on the LAN):

```bash
OLLAMA_URL=http://spark.local:11434 \
CHAT_MODEL=nemotron:latest \
  uvicorn api.server:app --host 127.0.0.1 --port 8765
```

`GET /api/llm/health` will then report `reachable=true` with the model
list from that host.

---

## Sign-in

BoingTrace is self-contained: with no extra settings it uses **local
accounts** (bcrypt passwords, signed session cookie). Create the first
admin by starting the server with a password of at least 8 characters:

```bash
read -rsp 'Admin password: ' BOINGTRACE_ADMIN_PASSWORD && export BOINGTRACE_ADMIN_PASSWORD
uvicorn api.server:app --port 8765
```

This creates user `admin` (you must change the password at first login).
The password is never generated and never logged; if no admin exists and
the variable is unset, the server logs an error and creates nothing.
Further accounts are added from the admin page.

### Optional: single sign-on with any OpenID Connect provider

Set `OIDC_ISSUER` and `OIDC_CLIENT_ID` and the login page gains a
"Sign in with SSO" button (authorization code flow with PKCE S256, standard
discovery). Nothing is provider-specific: Keycloak, Google, Okta, Authentik,
etc. all work by configuration alone. Register the redirect URI
`https://<your-host>/auth/oidc/callback` with the provider.

| Variable | Default | Purpose |
|---|---|---|
| `OIDC_ISSUER` | – | Issuer URL (`<issuer>/.well-known/openid-configuration` must exist) |
| `OIDC_CLIENT_ID` | – | Client id |
| `OIDC_CLIENT_SECRET` / `OIDC_CLIENT_SECRET_FILE` | none (public client) | Client secret; the file wins |
| `OIDC_SCOPES` | `openid profile email` | Requested scopes |
| `OIDC_ROLE_CLAIM` | `roles` | Claim with the user's roles; dotted path allowed (`realm_access.roles`). Read from the id_token, then userinfo |
| `OIDC_USER_ROLES` | `viewer,editor,admin` | Roles that may sign in |
| `OIDC_ADMIN_ROLES` | `admin` | Roles that make the user an app admin |
| `OIDC_REDIRECT_URI` | derived from the request | Set it behind a proxy; `https://` also marks cookies Secure |
| `OIDC_BACKCHANNEL_URL` | the issuer | Base URL the server uses for discovery, token, JWKS and userinfo when the issuer's public address isn't reachable from the app (a LAN port, a split-horizon name). Browsers and the `iss` check still use `OIDC_ISSUER` |
| `LOCAL_LOGIN` | off when OIDC is set | `true` keeps password login alongside SSO (break-glass) |

Behaviour: first sign-in creates the local profile, matched afterwards by
(issuer, `sub`) — never by username or email, so an identity can't take over
an existing local account. The id_token must be signed with an asymmetric
algorithm by a key from the provider's JWKS; issuer, audience, nonce, `exp`,
`iat` and `nbf` are checked with 60 s of clock skew. After sign-in the app
only redirects to a same-origin relative path. Identity headers from clients
or proxies are never read. Roles are re-synced on every sign-in; a
user without a granted role gets an "Access not granted" page and no
session. The session cookie, roles and audit log are the same as for local
accounts and record subject, preferred_username and email. With OIDC set,
password login is off unless `LOCAL_LOGIN=true`, and the bootstrap admin is
not created.

```bash
# Keycloak (roles under realm_access.roles)
OIDC_ISSUER=https://kc.example.org/realms/main OIDC_CLIENT_ID=boingschema \
OIDC_CLIENT_SECRET_FILE=/run/secrets/oidc OIDC_ROLE_CLAIM=realm_access.roles \
OIDC_REDIRECT_URI=https://boing.example.org/auth/oidc/callback uvicorn api.server:app

# Google has no role claim: pick a claim your setup fills, or use another IdP.
```

### hitorro.com deployment (cloud-stack Access)

`scripts/register-access-app.sh` makes the client secret as Secret
`boingschema-oidc` on mp2 (never printed) and registers client `boingschema`
(roles `viewer`, `editor`, `admin`; redirect
`https://boingschema.hitorro.com/auth/oidc/callback`) with the site's Access
console by sending only the secret's SHA-256, as cloud-stack's own app
deploys do. The
`k8s/overlays/hitorro` overlay sets the OIDC env for that deployment; see
[k8s/README.md](k8s/README.md). The base manifests stay provider-neutral.

---

## Re-running the crawl

The crawl scripts under `crawl/` are designed to be re-run safely. They
write into a per-date directory (`raw/<source>/<YYYY-MM-DD>/`), so an old
mirror can sit alongside a fresh one for diffing.

- `crawl/mirror_hertell.sh` — wget `--mirror` (timestamping; skips
  unchanged files automatically).
- `crawl/mirror_amigawiki_schematics.sh` — curl-based, skips existing
  PDFs.
- `crawl/vcfed_spider.py` — Scrapy spider for the VCFED Amiga subforum
  (open, no robots.txt; not yet integrated into `setup_corpus.sh` — run
  manually with `scrapy runspider crawl/vcfed_spider.py …`).
- `crawl/lemon_amiga_spider.py.disabled` — Lemon Amiga is `robots: Disallow:
  /` for everyone except major search engines. Spider written but disabled
  out of respect; rename to `.py` to use it if you have permission.

EAB (`eab.abime.net`) is reachable but sits behind Anubis JS proof-of-work;
plain Scrapy gets the bot interstitial. Documented in
[`docs/02-crawl-sources.md`](docs/02-crawl-sources.md). Future work will
add a Playwright-based EAB crawler.

After a fresh crawl, re-run the extractor + index builders:

```bash
python3 -m extract.run_hertell
python3 -m api.db
python3 -m extract.embed
```

---

## API endpoints

| Path | Returns |
|---|---|
| `GET /api/stats` | corpus counters + top refdes (with schematic-validation flag) |
| `GET /api/search?q=...` | FTS5 keyword search, results carry the section's refdes/chips |
| `GET /api/issues?refdes=U175[&chip=Paula][&model=A4000]` | structured lookup, validated against schematic |
| `GET /api/section/{id}` | full text + refdes/chips/models/pdfs of one section |
| `POST /api/advise` (and `GET ?q=...`) | LLM advisor |
| `GET /api/refdes/{refdes}` | cross-source view: schematic models + forum mentions |
| `GET /api/schematic-pages?refdes=X[&model=A4000][&board=...]` | PDF page + KiCad sheet matches |
| `GET /api/board-positions/{board}` | refdes → (x_mm, y_mm) + viewbox for PCB pan-to |
| `GET /api/board-sheets/{board}` | KiCad sheet list + `chip → {refdes, sheet, svg}` map |
| `GET /api/boards` | board manifest (model, label, render kind) |
| `GET /api/llm/health` | Ollama reachability + model list at the configured URL |

Swagger UI: [`/docs`](http://127.0.0.1:8765/docs).

---

## Project layout

```
amiga_tech_help/
├── api/                  FastAPI server, SQLite DB, advisor, logging
│   ├── server.py           HTTP endpoints + static mounts
│   ├── advise.py           hybrid retrieval + LLM call + validation
│   ├── db.py               schema + JSONL loader
│   ├── llm.py              thin Ollama client (chat + embed)
│   ├── logging_config.py   stderr + file logging
│   └── search_cli.py       offline CLI for the index
├── crawl/                One mirror script or spider per source
│   ├── mirror_hertell.sh
│   ├── mirror_amigawiki_schematics.sh
│   ├── vcfed_spider.py
│   └── lemon_amiga_spider.py.disabled
├── extract/              Parsing + indexing
│   ├── wp_parse.py         WordPress HTML → sections
│   ├── refdes.py           refdes / chip / model regex library
│   ├── run_hertell.py      Stage 2 batch entry point
│   ├── pdf_refdes.py       per-PDF refdes ground truth
│   ├── pdf_refdes_pages.py per-page refdes index
│   ├── embed.py            section embeddings via Ollama
│   ├── board_positions.py  .kicad_pcb → refdes (x, y) map
│   └── kicad_sheets.py     .kicad_sch → refdes + chip-name index
├── kicad/                KiCad sources + SVG cache (gitignored except scripts)
│   ├── _inventory.py
│   └── _build_svg_cache.py
├── viewer/               Static UI
│   ├── index.html          board landing page
│   ├── board.html          interactive (KiCanvas) board viewer
│   ├── board-svg.html      SVG fallback board viewer
│   ├── sch.html            schematic viewer (KiCanvas-style pan/zoom on SVG)
│   ├── schematics.html     PDF index
│   ├── ask-tab.js          LLM advisor sidebar shared component
│   ├── ask-tab.css
│   ├── kicanvas-relay.js   bridges KiCanvas's internal Viewer events to the host element
│   └── vendor/             KiCanvas runtime (gitignored — fetched by setup_vendor.sh)
├── tests/                pytest suite
├── docs/                 Architecture and source-status notes
├── scripts/              Setup scripts (`setup_*.sh`)
├── raw/                  Crawled bytes (gitignored)
├── processed/            JSONL + SQLite + JSON indexes (gitignored)
├── logs/                 API log (gitignored)
├── requirements.txt
├── pytest.ini
└── README.md
```

For an architectural deep dive — including the data flow diagram, validator
design, and the rationale for `kicad-cli`-based SVG fallback — see
[ARCHITECTURE.md](ARCHITECTURE.md).

---

## Tests

```bash
python3 -m pytest tests/
```

Four cases (one purely unit, three end-to-end against the real LLM):

- `test_yellow_screen_a4000` — asserts model inference, response shape, and
  that every suggested refdes for A4000 actually exists in the A4000
  schematic ground truth.
- `test_no_audio_a1200` — same shape, scoped to A1200.
- `test_advise_with_unknown_model_falls_back` — model inference returns
  None; pipeline still produces a valid response.
- `test_validator_strips_hallucinated_refdes` — fast unit test with a
  monkey-patched LLM; confirms `ZZZ9999` ends up in `refdes_unvalidated`.

The three E2E tests require Ollama + `llama3.2` to be available.

---

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `/api/llm/health` returns `reachable: false` | Ollama not running, or `OLLAMA_URL` wrong. `curl $OLLAMA_URL/api/tags` to confirm. |
| Advisor returns "LLM error: HTTP 500" | The chat model isn't pulled. `ollama pull llama3.2`. |
| Interactive board page is blank | KiCanvas couldn't parse the PCB. Verify it's KiCad 6 or 7 — KiCad 5 needs the SVG fallback (`board-svg.html`), KiCad 9 nightly isn't supported. |
| `kicad-cli: Failed to load board` | The file's format version is newer than your installed KiCad. Install KiCad 9 nightly or use the SVG fallback. |
| `📐 Sch` button opens an empty viewer | The KiCad sheet exists but its file is PADS or another binary format (the `Acill/A4000RevB` `.sch` is one example). We can't index it; the PDF fallback should still work. |
| Search for `CIA` shows no clickable Paula pill | Paula and CIA pills are only clickable on boards where a dedicated sheet exists. On A2000 + ReAmiga 3000 + Rämixx 500 + A600 Reborn — yes. On A4000 — no (Acill sheet is PADS). |
| The viewer ignores my code changes | Hard-reload (Cmd-Shift-R on macOS). All static assets are served unhashed. |
| Server log says `dropped unvalidated refdes for model=A4000: ['F12']` | Expected. The validator flagged a false positive in the corpus (e.g. `F12` is a WinUAE keyboard shortcut, not a fuse) and removed it. |
| Hertell mirror takes hours | First run only. Re-runs use `wget --mirror` timestamping and skip everything that hasn't changed upstream. |

---

## Further reading

- [`docs/tour.md`](docs/tour.md) — screenshot tour of the app.
- [`docs/README.md`](docs/README.md) — index of the design and reference manual.
- [`docs/01-amigapcb-and-kicanvas.md`](docs/01-amigapcb-and-kicanvas.md) —
  forensic notes on how amigapcb.org renders, why we don't clone it, and how
  KiCanvas's embedding API works.
- [`docs/02-crawl-sources.md`](docs/02-crawl-sources.md) — status of every
  known Amiga forum/wiki source: reachable, robots-disallowed, Anubis-gated,
  authentication-required.
- [`ARCHITECTURE.md`](ARCHITECTURE.md) — component diagram, data flow, DB
  schema, design rationale.
- [`TODO.md`](TODO.md) — known gaps and where to go next.

---

## License

TBD. Code in this repository is original. Vendored or cloned third-party
assets retain their upstream licenses — see each KiCad clone's LICENSE
file under `kicad/<board>/`. KiCanvas is MIT-licensed. AmigaWiki schematic
PDFs are mirrored for personal reference only.
