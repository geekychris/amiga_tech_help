# Architecture

This document covers the system's components, data flow, and design
rationale. For getting the thing running, see [README.md](README.md).

## High-level diagram

```
┌────────────────────────────────────────────────────────────────────────┐
│  CRAWL  (re-runnable; per-date directories)                            │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────┐                   │
│  │ wget mirror │  │ curl PDFs    │  │ Scrapy/      │                   │
│  │ Hertell WP  │  │ AmigaWiki    │  │ Playwright   │                   │
│  └──────┬──────┘  └──────┬───────┘  └──────┬───────┘                   │
│         │                │                  │                          │
│  raw/hertell/      raw/amigawiki/     raw/<source>/                    │
└─────────┼────────────────┼──────────────────┼──────────────────────────┘
          │                │                  │
          ▼                ▼                  ▼
┌────────────────────────────────────────────────────────────────────────┐
│  EXTRACT  (mechanical first, LLM only where ambiguous)                 │
│                                                                        │
│  extract/                                                              │
│   ├── wp_parse.py            BS4 → per-symptom sections                │
│   ├── refdes.py              regex library (U175, Paula, A4000)        │
│   ├── pdf_refdes.py          per-PDF schematic refdes set              │
│   ├── pdf_refdes_pages.py    per-page schematic refdes index           │
│   ├── board_positions.py     .kicad_pcb → footprint (refdes, x, y)     │
│   ├── kicad_sheets.py        .kicad_sch → (refdes, sheet, chip value)  │
│   └── embed.py               nomic-embed-text via Ollama → BLOBs       │
│                                                                        │
└────────┬───────────────────────────────────────────────────────────────┘
         │
         ▼
┌────────────────────────────────────────────────────────────────────────┐
│  STORE                                                                 │
│                                                                        │
│  processed/hertell/posts.jsonl   one JSON object per (page, section)   │
│  processed/knowledge.sqlite      FTS5 + edge tables + embeddings BLOB  │
│  processed/schematic_refdes.json refdes ground truth, per model        │
│  processed/schematic_pages.json  PDF refdes → (file, page)             │
│  processed/board_positions.json  PCB footprint (x, y) per refdes       │
│  processed/kicad_sheets.json     sheet → refdes + chip → refdes        │
│  kicad/_svg_cache/               kicad-cli rendered SVGs                │
│                                                                        │
└────────┬───────────────────────────────────────────────────────────────┘
         │
         ▼
┌────────────────────────────────────────────────────────────────────────┐
│  SERVE  (FastAPI single process)                                       │
│                                                                        │
│  api/server.py                                                         │
│   ├── /api/stats /search /issues /section/{id} /refdes/{rd}            │
│   ├── /api/advise           ↘                                          │
│   ├── /api/schematic-pages  ↘ api/advise.py                            │
│   ├── /api/board-positions  ↘   hybrid retrieve                        │
│   ├── /api/board-sheets     ↘   prompt + Ollama call                   │
│   ├── /api/llm/health       ↘   validator                              │
│   └── static mounts: /viewer /kicad /raw                               │
│                                                                        │
└────────┬───────────────────────────────────────────────────────────────┘
         │
         ▼
┌────────────────────────────────────────────────────────────────────────┐
│  RENDER  (browser; single origin = same host as the API)               │
│                                                                        │
│  viewer/                                                               │
│   ├── index.html             board landing                             │
│   ├── board.html             KiCanvas + Ask / Lookup / Search tabs     │
│   ├── board-svg.html         SVG fallback + same sidebar               │
│   ├── sch.html               KiCad-sheet SVG with refdes pan & box     │
│   ├── ask-tab.js             advisor UI (model picker, jump buttons)   │
│   └── kicanvas-relay.js      bridges KiCanvas events to the host       │
│                                                                        │
└────────────────────────────────────────────────────────────────────────┘
```

## Data flow for a single user query

Concrete trace for *"my Amiga 4000 shows a yellow screen on boot"* from
the Ask tab on the A2000 board page:

1. Browser POSTs `/api/advise?q=...` (the Ask tab sends GET for browser
   testability, but the POST variant is also wired).

2. `api.server.get_advise` → `api.advise.advise(query, …)`:
   - `infer_model(q)` matches `Amiga 4000` → `A4000`.
   - `hybrid_retrieve(conn, q, model="A4000", k=6)`:
     - `embed(q)` via `nomic-embed-text` → 768-D vector.
     - Cosine over every row of `section_embeddings` (78 rows → 78 dot
       products in Python; ~1 ms; no vector store needed at this scale).
     - FTS5 keyword query (rank → normalized score).
     - Merge with `0.6·cos + 0.4·kw`, then `+0.10` for any section
       tagged with `model='A4000'`.
   - Load the model's schematic-refdes ground truth (`A4000 → {U101, U102,
     U175, …}`).
   - Build user prompt: query + ground-truth list + 6 retrieved excerpts.
   - `chat_json(SYSTEM_PROMPT, user_prompt, model="llama3.2:latest")` →
     Ollama `format=json` chat. Response is a JSON object.
   - **Validator**:
     - For each `check.refdes`, if the model emitted a single string,
       check membership in `valid_set`; if a list, partition into valid /
       unvalidated.
     - For each `jump_targets[kind=="refdes"]`, drop the entry if the
       value isn't in `valid_set`.
   - Return `{model, summary, checks, jump_targets, sources, …}`.

3. Browser renders:
   - `summary` in a green card.
   - Each `check` becomes a row with `[U975 on PCB] [Sch] schematic:
     A4000_Rb.pdf`.
   - `jump_targets` become Quick Jump buttons.
   - If the inferred model differs from the currently-open board, a
     prominent "Open A4000 Rev B Replica (interactive)" card appears
     above the summary.

4. User clicks `Sch` next to `U975`. The viewer:
   - GETs `/api/schematic-pages?refdes=U975&model=A4000&board=amiga2000-rev6.2`.
   - Prefers `kicad_matches` for the current board; falls back to
     `pdf_matches` if none.
   - Opens `viewer/sch.html?svg=...&refdes=U975` in a new tab.

5. `sch.html` loads the SVG inline, walks `<text>` elements to build a
   refdes → bbox map, pans/zooms to `U975`, and draws a pulsing orange
   highlight box.

The system log (`logs/api.log`) records each step with timing — useful
both for debugging and for sanity-checking what the LLM was actually fed.

## Database schema

`processed/knowledge.sqlite` (SQLite + FTS5):

```sql
sources           (id, name, base_url)                              -- 'hertell', etc.
sections          (id, source_id, source_url, post_id, page_type,
                   title, heading, section_idx, text, char_count)
sections_fts      FTS5 mirror of (title, heading, text)
                  (external content; rowid = sections.id)
section_refdes    (section_id, refdes, cnt)                         -- edge
section_chips     (section_id, chip,   cnt)                         -- edge
section_models    (section_id, model)                               -- edge
section_pdfs      (section_id, pdf_url)                             -- edge
section_embeddings (section_id, model, vec BLOB)                    -- 768 floats LE
schematic_refdes  (model, refdes, pdf_file)                         -- ground truth
```

Two derived JSON files on disk feed the viewer directly (not in SQLite to
keep their refresh cheap):

- `processed/board_positions.json` — `{board: {viewbox, refdes:{x,y}}}`
- `processed/kicad_sheets.json` — `{board: {by_refdes, by_chip}}`

## Why the validator matters

The 70B model gives much better-sounding diagnoses than the 3B one, but
both fail in the same way when stressed: they confidently emit refdes
that don't exist on the inferred model. For example, both `llama3.2` and
`nemotron` will pull `R62` (an A4000 audio resistor) into an A1200
"no audio" plan because the retrieval surfaced an A4000 section that
mentions R62. Without the validator, the UI would render a `📍 R62`
button that does nothing — and the user would (rightly) conclude the
whole pipeline is broken.

The validator's contract is: **if the UI offers a refdes for navigation,
it exists in the model's schematic.** Failed candidates land in
`refdes_unvalidated` and the UI tags them as "⚠ not in schematic" without
rendering jump buttons.

## Why we don't clone amigapcb.org

`amigapcb.org` is a PCB layer explorer (not a schematic viewer), built as
a closed-source PHP/MySQL backend + AES-obfuscated client-side bundle.
Reverse-engineering it would be a months-long project that delivers a
single proprietary asset. Instead we use:

- KiCanvas (MIT-licensed open viewer) for KiCad-6+ boards.
- `kicad-cli` SVG export for KiCad-5 boards, viewed in our own
  pan/zoom wrapper.

This stack gives us the same layer-toggle / click-to-inspect / refdes
search affordances against board sources we control, and lets us wire
our knowledge base into the same view.

See [`docs/01-amigapcb-and-kicanvas.md`](docs/01-amigapcb-and-kicanvas.md)
for the forensics and the embedding-API walkthrough.

## Why "mechanical first, LLM only where ambiguous"

The extraction pipeline does most of its work without an LLM:

- BS4 splits Hertell pages by `<strong>…:</strong>` symptom headings.
- A small refdes regex finds every `U\d+`, `C\d+`, `J\d+`, etc.
- A model regex finds every `A1200`, `Amiga 4000`, `A4000CR`, …
- pdfplumber + the same refdes regex produces the ground-truth set.
- KiCad sexpr parsing produces both footprint positions and chip-name
  values per refdes.

The LLM only enters at advice-generation time, where the input is
inherently free-form ("my Amiga shows a yellow screen") and the output
benefits from natural-language synthesis ("Check the chipmem SIMM seat,
then verify U175 isn't damaged by battery leakage").

This keeps the pipeline cheap to re-run (no API spend on re-indexing),
keeps the extracted data auditable (every refdes can be traced back to a
matching span in the source), and means a model upgrade only affects the
advice quality — not whether the rest of the system works.

## Why local-only LLM by default

`OLLAMA_URL=http://127.0.0.1:11434 CHAT_MODEL=llama3.2:latest` is the
default. Two reasons:

1. **Cost.** This corpus has ~80 sections today; if EAB lands it'll be
   tens of thousands. We don't want every "search Paula" to make a paid
   API call.
2. **Iteration speed.** Local round-trip is 3–15 s for `llama3.2:3b`,
   30–90 s for `nemotron:70b`. Either is fine for an interactive UI.
   `nemotron` gives noticeably better diagnoses, so the model picker in
   the Ask tab lets the user trade speed for quality.

The transport is plain HTTP, so a remote Ollama (LAN box, or a hosted
endpoint that speaks Ollama's API) works the same way — just set
`OLLAMA_URL`.

## Why per-page schematic indexes

The schematic deep-link should land the user on the page that mentions
the part, not just "the PDF for this model." For a 12-page A4000
schematic, the difference between opening at page 1 vs. page 16 is the
difference between "see, the LLM was right" and "now I have to scan the
whole thing."

`extract/pdf_refdes_pages.py` walks every page of every PDF and records
the first occurrence of each refdes. The viewer appends `#page=N` to the
PDF URL — a fragment that PDF.js and Chrome's built-in viewer both
honor.

For KiCad sheets we don't need a page index because each refdes lives on
exactly one sheet (verified by the indexer); the URL just points at the
right sheet's SVG and `sch.html` does the rest of the navigation
client-side.
