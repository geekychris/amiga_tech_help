# Architecture

BoingTrace is two products glued together by a shared SQLite + a single
FastAPI server:

1. **Repair knowledge base** — crawled forum posts, blogs, video
   transcripts, and PDF schematics, extracted into structured sections
   indexed by refdes / chip / model, served via keyword + semantic +
   hybrid search, and used to ground answers from a local LLM advisor.
2. **Interactive PCB / schematic explorer** — KiCad boards rendered via
   KiCanvas (WebGL) or kicad-cli SVG fallback; amigapcb.org NetScope
   boards rendered via a custom raster + parts viewer; AmigaWiki PDFs
   rendered via pdf.js with refdes-XY highlight.

The two halves cross-link: every refdes in the knowledge base is a click
into the matching board / schematic, and every refdes on the board has a
"sections that mention this" lookup back into the corpus.

## Three-layer split

```
   ┌──────────────────────────────────────────────────────────┐
   │  CRAWL   raw/                                            │
   │          ├── hertell/<DATE>/wordpress.hertell.nu/...     │
   │          ├── eab/<DATE>/threads/<id>/page-<n>.html       │
   │          ├── youtube/<channel>/<DATE>/subs/<vid>.en.vtt  │
   │          ├── amigawiki/<DATE>/pdfs/A4000_Rb.pdf          │
   │          └── netscope/<DATE>/<board>/{index.json,svgs}   │
   └────────────────────────┬─────────────────────────────────┘
                            │
                            ▼  extract.* modules
   ┌──────────────────────────────────────────────────────────┐
   │  EXTRACT processed/                                      │
   │          ├── hertell/posts.jsonl                         │
   │          ├── eab/posts.jsonl                             │
   │          ├── youtube/posts.jsonl                         │
   │          ├── knowledge.sqlite       ← built by api.db    │
   │          │     sections, sections_fts, section_refdes,   │
   │          │     section_chips, section_models,            │
   │          │     section_embeddings, schematic_refdes,     │
   │          │     users, audit_log, llm_log, annotations,   │
   │          │     feature_flags                             │
   │          ├── board_positions.json   ← extract.board_*    │
   │          ├── kicad_sheets.json      ← extract.kicad_*    │
   │          ├── chip_to_refdes_by_model.json                │
   │          └── bom.json (planned)                          │
   └────────────────────────┬─────────────────────────────────┘
                            │
                            ▼  api/server.py + viewer/
   ┌──────────────────────────────────────────────────────────┐
   │  SERVE   FastAPI :8765                                   │
   │          ├── /api/advise        Ask AI advisor           │
   │          ├── /api/search        FTS5                     │
   │          ├── /api/semantic      cosine over embeddings   │
   │          ├── /api/filter        hybrid + facets          │
   │          ├── /api/boards        board manifest           │
   │          ├── /api/board-*       per-board indexes        │
   │          ├── /api/section/*     section detail           │
   │          ├── /api/annotations   user notes               │
   │          ├── /api/admin/*       users/flags/audit/llm    │
   │          └── /viewer/*.html     static SPA pages         │
   └──────────────────────────────────────────────────────────┘
```

Each layer is rebuildable in isolation. `raw/` is gitignored and produced
by `crawl/*` scripts. `processed/` is gitignored and produced by
`extract/*` + `api.db`. The server is stateless modulo the SQLite file
and the secret-key blob.

## Components

### `crawl/` — fetch raw

One file per source. Each writes into `raw/<source>/<date>/...` with the
date being `today` by default (override via `*_OUTPUT_DATE`). Re-runs are
idempotent — existing files are skipped. The current crawlers are
documented in detail in [crawlers.md](crawlers.md):

- `mirror_hertell.sh` — wget mirror of `wordpress.hertell.nu`.
- `eab_playwright.py` — Playwright-driven Chromium against `eab.abime.net`
  (clears the Anubis JS-PoW challenge, persists the cookie).
- `youtube_channel.py` — yt-dlp wrapper that pulls metadata + VTT
  auto-captions per video.
- `mirror_amigawiki_schematics.sh` — wget of the AmigaWiki schematic PDF
  index plus each linked PDF.
- `mirror_netscope.sh` — pulls amigapcb.org's NetScope raster + parts
  JSON into a dated mirror.

### `extract/` — turn raw into structured

| Module | Reads | Writes |
|--------|-------|--------|
| `wp_parse` | one mirrored WordPress HTML file | `Page` dataclass |
| `run_hertell` | `raw/hertell/<date>/` | `processed/hertell/posts.jsonl` |
| `run_eab` | `raw/eab/<date>/` | `processed/eab/posts.jsonl` |
| `run_youtube` | `raw/youtube/<channel>/<date>/` | `processed/youtube/posts.jsonl` |
| `refdes` | text | `Counter[str]` of refdes / chips / models |
| `pdf_refdes` | `raw/amigawiki/<date>/pdfs/*.pdf` | `schematic_refdes` rows |
| `pdf_refdes_xy` | same | `processed/pdf_refdes_xy.json` |
| `chip_refdes_map` | same | `processed/chip_to_refdes_by_model.json` |
| `board_positions` | `kicad/<board>/*.kicad_pcb` | `processed/board_positions.json` |
| `kicad_sheets` | `kicad/<board>/*.kicad_sch` | `processed/kicad_sheets.json` |
| `embed` | `sections` table | `section_embeddings` table |

Details in [data-pipeline.md](data-pipeline.md).

### `api/` — FastAPI server

- `server.py` — every HTTP endpoint, the auth + audit middleware, the
  static mounts (`/viewer/`, `/kicad/`, `/raw/`, `/pdfs/`).
- `db.py` — schema + JSONL → SQLite loader. The schema drops + rebuilds
  the corpus tables on each run; auxiliary tables (users, flags, audit,
  llm_log, annotations) are `CREATE TABLE IF NOT EXISTS` and survive
  rebuilds.
- `advise.py` — the symptom-to-checks advisor. Hybrid retrieval, refdes
  validation, structured JSON output via Ollama. See [retrieval.md](retrieval.md).
- `llm.py` — Ollama HTTP client. `chat_json()` returns the parsed model
  output plus telemetry (token counts, per-stage durations).
- `llm_log.py` — per-LLM-call telemetry table + admin endpoints.
- `auth.py` — bcrypt + HMAC-signed cookies, user/flag/audit CRUD, the
  bootstrap admin.
- `annotations.py` — `(board, refdes)`-scoped user notes with a
  client-token edit/delete model.
- `logging_config.py` — single `get_logger("...")` entry point.

### `viewer/` — frontend

Static HTML + vanilla JS. No build step. Each page mounts at
`/viewer/<page>.html` via FastAPI's `StaticFiles`. Key pages:

- `index.html` — landing / board catalog.
- `board.html` — KiCanvas-rendered KiCad PCB or schematic, refdes click
  pans + opens the jump-menu.
- `board-svg.html` — kicad-cli SVG fallback for older KiCad sources.
- `board-netscope.html` — canvas-based amigapcb mirror with layer toggle,
  refdes click, net tracer.
- `pdf-jump.html` — pdf.js viewer with refdes XY highlight.
- `sch.html` — KiCad sheet SVG with refdes highlight (lighter than
  board.html).
- `admin.html` — users, feature flags, audit log, LLM log.
- `login.html` — username/password + "Request access" mailto.

Shared JS:

- `jump-menu.js` — popup that appears when you click a chip / refdes; the
  central click-target resolver. Knows about `/api/boards`,
  `/api/refdes`, `/api/chip-locate`, the PDF page index, and the
  NetScope board index.
- `annotations.js` — note CRUD against `/api/annotations`.
- `auth-bar.js` — header login state, present on every page.
- `filter-tab.js` — the unified Search tab embedded in board.html.
- `ask-tab.js` — the Ask AI tab embedded in board.html.
- `kicanvas-relay.js` — small wrapper around the KiCanvas custom
  element; exposes `pan to refdes` + `highlight refdes` callbacks.

### `kicad/` — board sources

Each subdirectory is a git clone of an upstream open-source Amiga KiCad
project. Manually curated via `scripts/setup_kicad.sh` (the list of
upstream repos) and `kicad/_inventory.py` (per-board metadata: model,
label, origin). Re-running `_inventory.py` rebuilds
`kicad/_inventory.json`, which the API and viewer consume.

### `raw/` and `processed/`

- `raw/` is gitignored. The Docker image stashes nothing here; everything
  is crawled at first-run via `scripts/install.sh`.
- `processed/` is gitignored. `api.db` drops + rebuilds the corpus tables
  on each run; the auxiliary tables (users, flags, audit, llm_log,
  annotations, embeddings) are `IF NOT EXISTS` and survive rebuilds.

## Data flow

### Knowledge ingest

```
   raw/hertell/<DATE>/wordpress.hertell.nu/index.html?p=618.html
        │
        │  extract.wp_parse.parse_file
        ▼
   Page { source_url, title, post_id, sections: [Section, ...], ... }
        │
        │  extract.run_hertell
        ▼
   processed/hertell/posts.jsonl     (one Page per line as JSON)
        │
        │  api.db.build({"hertell": .../posts.jsonl, ...})
        ▼
   sections table       (one row per Section, char_count, source_url, ...)
   section_refdes       (foreach refdes in Section, cnt)
   section_chips        (foreach chip in Section, cnt)
   section_models       (foreach model in Section)
   sections_fts         (FTS5 mirror of title + heading + text)
        │
        │  extract.embed
        ▼
   section_embeddings   (768-float blob per section)
```

Same shape for EAB and YouTube — `run_eab` and `run_youtube` write their
own `posts.jsonl` and `api.db.build` ingests all three under different
`source_id`s. See [data-pipeline.md](data-pipeline.md) for the
section-splitting rules used by each parser.

### Schematic ground truth

```
   raw/amigawiki/<DATE>/pdfs/A4000_Rb.pdf
        │
        │  extract.pdf_refdes (pdfplumber, mechanical)
        ▼
   schematic_refdes rows
       (model='A4000', refdes='U175', pdf_file='A4000_Rb.pdf')
        │
        │  used at advise() time:
        ▼
   advise._build_user_prompt sends valid_refdes list to the LLM
   advise() drops any refdes the LLM returned that's not in that set
```

Same source feeds `extract.pdf_refdes_xy` (XY coordinates per refdes on
each PDF page → fuels pdf-jump.html highlight) and
`extract.chip_refdes_map` (nearest-`U…` heuristic on each PDF page →
fuels "click `Paula` → pan to U400").

### KiCad ground truth

```
   kicad/<board>/<...>.kicad_pcb
        │
        │  extract.board_positions (sexpr scan)
        ▼
   processed/board_positions.json
       { <board_dir>: { pcb_file, viewbox, refdes: { U175: {x,y}, ... } } }

   kicad/<board>/<...>.kicad_sch
        │
        │  extract.kicad_sheets (sexpr scan)
        ▼
   processed/kicad_sheets.json
       { <board_dir>: { by_refdes: { U200: [ {sheet_name, sheet_path, ...} ] },
                         by_chip:   { Paula: [...] }, ... } }
```

The position file drives `board-svg.html`'s pan-to-refdes; the sheet file
drives the "open this refdes's schematic sheet" action in the jump-menu.

### Request lifecycle — `/api/advise`

```
   client POSTs {query, model?, chat_model?, k_retrieve?}
        │
        ▼
   auth+audit middleware
       │  reads bt_session cookie → user dict
       │  redirects HTML to /login if absent
       │  for JSON paths, returns 401
        │
        ▼
   _telemetry_for(request)  → {user_id, username, ip, page}
        │
        ▼
   advise.advise(query, ..., **telemetry)
       1. infer_model(query)        — "A4000 yellow screen" → 'A4000'
       2. hybrid_retrieve(conn, ...) — 60% cosine + 40% FTS5 + 0.1 model boost
                                       top k_retrieve=6 sections, deduped
       3. valid_refdes = schematic_refdes WHERE model=...
          valid_pdfs   = same
       4. _build_user_prompt — packs sections + ground truth
       5. llm.chat_json(SYSTEM_PROMPT, user_prompt, model=chat_model)
       6. validate jump_targets + check refdes against valid_refdes
       7. write a row into llm_log
        │
        ▼
   {model, summary, reasoning, checks:[...], jump_targets:[...], sources:[...]}
        │
        ▼
   middleware writes audit_log row with status/path/duration
```

### Request lifecycle — viewer load (`/viewer/board.html?board=...`)

```
   GET /viewer/board.html?board=a4091-a4092&pcb=Kicad/A4092/A4092.kicad_pcb
        │
        ▼ (auth middleware passes if cookie is valid)
   FastAPI serves the static HTML
        │
        ▼ in-browser
   parallel fetches:
       /api/board-source/a4091-a4092      → renderer + format label
       /api/board-positions/a4091-a4092   → viewbox + refdes XY
       /api/board-sheets/a4091-a4092      → schematic sheets index
       /kicad/a4091-a4092/Kicad/A4092/A4092.kicad_pcb  → raw KiCad file
        │
        ▼
   KiCanvas renders the .kicad_pcb in WebGL
   jump-menu.js binds click handlers on the canvas (via kicanvas-relay)
        │
        ▼ user clicks refdes U901
   jump-menu fetches /api/refdes/U901  →  cross-source result
       { kicad_boards:[...], netscope_boards:[...], schematic_pages:[...] }
   menu offers: "pan here", "open KiCanvas", "open NetScope", "open
                  schematic", "see sections that mention U901"
```

## Persistence layout

### `processed/knowledge.sqlite`

Two groups of tables:

**Corpus tables** (dropped + rebuilt by `api.db.build`):

| Table | Purpose |
|-------|---------|
| `sources` | one row per crawl source (`hertell`, `eab`, ...) |
| `sections` | one row per `(page, section_idx)` — title, heading, text, char_count, source_url, post_id |
| `sections_fts` | FTS5 virtual table mirroring title + heading + text, porter+unicode61 tokenizer |
| `section_refdes` | edge table: `(section_id, refdes, cnt)` |
| `section_chips` | same shape for custom chips |
| `section_models` | edge table: `(section_id, model)` |
| `section_pdfs` | edge table: `(section_id, pdf_url)` |
| `section_embeddings` | `(section_id, model, vec)` — 768-float little-endian blob |
| `schematic_refdes` | ground truth: `(model, refdes, pdf_file)` from AmigaWiki PDFs |

**Auxiliary tables** (`CREATE TABLE IF NOT EXISTS`, never dropped):

| Table | Purpose |
|-------|---------|
| `users` | bcrypt password hashes, is_admin, is_active, must_change_password |
| `feature_flags` | name + enabled bool + description |
| `audit_log` | per-request: ts, user_id, username, ip, method, path, status, duration_ms |
| `llm_log` | per-LLM-call: full system + user prompt, response, token counts, timings, retrieved section ids |
| `annotations` | `(board, refdes, body, author_name, client_token, created_at, updated_at)` |

### `processed/*.json`

| File | Built by | Consumed by |
|------|----------|-------------|
| `board_positions.json` | `extract.board_positions` | `/api/board-positions/{board}` → `board-svg.html` |
| `kicad_sheets.json` | `extract.kicad_sheets` | `/api/board-sheets/{board}` → jump-menu |
| `chip_to_refdes_by_model.json` | `extract.chip_refdes_map` | `/api/chip-locate` → jump-menu when user types "Paula" |
| `pdf_refdes_xy.json` | `extract.pdf_refdes_xy` | `pdf-jump.html` highlight box |

### `kicad/_inventory.json`

Built by `kicad/_inventory.py`. One entry per board with KiCad version,
KiCanvas/SVG renderability, model code, label, origin. Served at
`/api/boards`.

## Auth + audit

Auth is intentionally minimal. There's no JWT, no session store, no
OAuth. The model is:

- A signed cookie `bt_session = <user_id>.<expires_at>.<hmac_sha256_b64>`,
  signed with a 32-byte secret from `BOINGTRACE_SECRET_KEY` (env) or
  `processed/.secret_key` (mode 0600).
- A FastAPI middleware that runs on every request:
  1. Parses the cookie; if valid + unexpired, attaches `user` to the
     request state.
  2. If the request path needs auth (everything except `/login`, the
     static viewer assets, and a small set of public endpoints) and there
     is no user, returns either a 302 to `/login` (HTML) or 401 (JSON).
  3. If the path starts with `/api/admin/`, additionally checks
     `user.is_admin`.
  4. After `call_next()`, writes an `audit_log` row with `(ts, user_id,
     username, ip, method, path, status, duration_ms)`.

The bootstrap flow on a fresh install:
- `auth.bootstrap_admin()` runs at server startup. If no users exist, it
  creates `admin` with `must_change_password=1` and a `secrets.token_urlsafe(16)`
  password printed once to the boot log. The admin is forced through the
  password-change form on first login.

`feature_flags` is admin-controlled (`/api/admin/flags/{name}`). The
viewer queries `/api/flags` and hides UI for any flag that's disabled.
Flag names live in `auth.KNOWN_FLAGS`; the DB row gets created on first
boot via `INSERT OR IGNORE`.

`llm_log` is similar to `audit_log` but specifically for LLM calls — full
prompts, full responses, token counts, three timing buckets (retrieval,
LLM, total), and the section IDs that were fed in. See [retrieval.md](retrieval.md).

## Design rationale

Why these specific choices:

- **SQLite + per-row cosine, not a vector DB.** The corpus is ~10k
  sections today; a Python loop over `section_embeddings` is ~50ms. A
  vector DB adds an operational dependency for a problem we don't have
  yet. The sqlite-vec migration in `roadmap.md` keeps SQLite but adds an
  ANN index when the corpus warrants it.
- **Mechanical extraction first, LLM second.** Refdes regex, chip
  aliases, PDF pdfplumber, KiCad sexpr scans. The LLM is reserved for
  natural-language symptom reasoning — never for pulling structured
  values out of text. Token spend is bounded to the advise() call.
- **Local LLM via Ollama.** The advisor calls `OLLAMA_URL`
  (`spark.local:11434` in prod). No third-party API spend, no rate
  limits, no data egress.
- **Drop + rebuild the corpus on every ingest, never the auxiliary
  tables.** Keeps the ingest idempotent and prevents stale rows. Users +
  audit + LLM log + annotations + embeddings live across rebuilds.
- **Static HTML + vanilla JS for the viewer.** No build step, no
  bundler, no framework lock-in. Each page is self-contained and
  inspectable in the browser. KiCanvas and pdf.js are vendored under
  `viewer/vendor/`.
- **Bind-mount the data dirs in Docker.** `raw/`, `processed/`, `kicad/`,
  `logs/`, `vendor/` are bind-mounted from `${DATA_DIR}` so an image
  rebuild doesn't wipe a 30-GB corpus.

The boundaries between layers (raw → processed → SQLite → API) exist so
each is independently rebuildable. If a crawler changes you only re-run
the crawler + its extractor. If the LLM prompt changes you only rerun
the API. The DB rebuild is a single command and takes seconds.
