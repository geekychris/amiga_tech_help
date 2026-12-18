# BoingTrace documentation

BoingTrace is a knowledge base + interactive PCB explorer for Commodore
Amiga hardware repair. It crawls community repair guides, schematics, and
YouTube transcripts; renders KiCad / NetScope boards in the browser; and
runs a local-LLM advisor that grounds answers in extracted refdes,
schematic ground truth, and corpus citations.

This directory is the design + reference manual. Read in order if you're
new; jump straight to the file you need otherwise.

| File | What's in it |
|------|--------------|
| [tour.md](tour.md) | Screenshot tour: Ask AI, search, the crawled corpus and graph, converted boards and schematics. |
| [architecture.md](architecture.md) | System overview, components, data flow, request lifecycle, persistence layout. Start here. |
| [install.md](install.md) | Local dev setup, Docker on Linux, mp2 deployment, env vars, secrets, first admin. |
| [extending.md](extending.md) | Cookbook: add a board, a chip alias, a model code, a crawler, a feature flag, an admin page. |
| [sources.md](sources.md) | Every source format end-to-end: Hertell HTML, EAB (Anubis), YouTube VTT, AmigaWiki PDFs, KiCad sexpr, NetScope JSON. How each renders and hyperlinks. |
| [crawlers.md](crawlers.md) | Per-crawler operations: rate limits, idempotency, dated mirrors, env knobs. |
| [data-pipeline.md](data-pipeline.md) | `raw/` → `processed/` → SQLite. Refdes regex, chip aliasing, schematic ground truth, model inference. |
| [retrieval.md](retrieval.md) | FTS5, embeddings, hybrid scoring, model boost, the advise() prompt + JSON schema, llm_log telemetry. |
| [roadmap.md](roadmap.md) | Design sketches for the nine planned features. |

Two older docs live alongside these:

- [01-amigapcb-and-kicanvas.md](01-amigapcb-and-kicanvas.md) — original
  notes on the two interactive renderers we use.
- [02-crawl-sources.md](02-crawl-sources.md) — early enumeration of
  candidate sources. Superseded by `crawlers.md` for current state, but
  kept for the source-discovery reasoning.

## Reading order

- **First contact:** `architecture.md` (~15 min) gives you the shape of
  everything else.
- **You want to run it:** `install.md`.
- **You want to add something to it:** `extending.md` + whichever of
  `sources.md` / `crawlers.md` / `data-pipeline.md` applies.
- **You want to improve search/AI:** `retrieval.md`, then the relevant
  section of `roadmap.md`.

Code references in the docs use `path:line` so editors can jump to them.

## Conventions used in this manual

- **refdes** — reference designator, e.g. `U175`, `C433`. Per-board unique
  string identifying a placed component.
- **chip** — colloquial Amiga chip name, e.g. `Paula`, `Lisa`, `Buster`.
  Mapped to a per-model refdes by `extract.chip_refdes_map`.
- **section** — a chunk of corpus text indexed independently. One forum
  post may produce several sections (split on `<strong>Symptom:</strong>`
  boundaries); one YouTube video produces one section per minute of
  caption.
- **model** — Amiga machine code: `A500`, `A500+`, `A600`, `A1000`,
  `A1200`, `A2000`, `A3000`, `A3000T`, `A4000`, `A4000CR`, `A4000T`,
  `CD32`. See `extract.refdes.MODEL_PATTERNS`.
- **board_dir** — directory name under `kicad/` (e.g. `a4091-a4092`) or a
  NetScope board id (e.g. `a4k`, `a1200r1d1`). The viewer URL takes this
  as `?board=<dir>`.
- **source** — corpus origin label: `hertell`, `youtube`, `eab`,
  `amigawiki`, `other`. Derived from `source_url` via
  `api.server.SOURCE_LABELS` (see `retrieval.md`).
