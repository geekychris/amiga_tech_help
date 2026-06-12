# TODO

Known gaps and future work, grouped by user-visible impact.

## High impact

- **EAB crawler (Playwright)** — English Amiga Board is the largest
  hardware repair forum on the internet. It's behind Anubis JS
  proof-of-work, so plain Scrapy fails. Next step: `scrapy-playwright`
  integration or a stand-alone Playwright crawler. See
  [`docs/02-crawl-sources.md`](docs/02-crawl-sources.md). Estimated value:
  10–100× corpus growth.

- **A1200 mainboard KiCad source** — no open-source KiCad recreation
  exists. ReAmiga 1200 is Sprint Layout; would require manual conversion.
  Currently A1200 → PDF only.

- **CD32 mainboard KiCad source** — same situation. Only CD32 *controller*
  is in BleuLlama's KiCad library.

- **A4000 KiCad nightly support** — `Acill/A4000RevB` is the most current
  A4000 KiCad source, but it's in KiCad 9 *nightly* format (`version
  20260206`), which the stable kicad-cli 9.0.2 can't read. Either install
  KiCad nightly on the build machine or wait for the next stable release.

- **A4000T schematic SVGs from PDF** — we have the AmigaWiki PDFs but no
  KiCad source. Investigate rendering selected pages as SVG so the chip
  highlight overlay works.

## UX

- **Schematic viewer back-navigation** — `sch.html` has a "← board" link;
  add a per-sheet link to other sheets on the same board ("← agnus, →
  denise") so the user can browse the schematic hierarchy.

- **Multi-chip jump targets** — A2000 has two CIAs (U300, U301), Rämixx
  has two (U7, U8). The Open Paula card currently picks the first. Offer
  both when multiple exist.

- **PCB / sch sync** — when the user clicks a part in the KiCanvas board
  view, also offer to open the schematic for that part.

- **Schematic sheet thumbnails on the Boards page** — small previews of
  each sheet for orientation.

- **Inline section reader** — clicking a result's "section JSON" link
  opens raw JSON. A friendlier rendered view that highlights the matched
  text would be nicer.

## Pipeline

- **Image OCR for repair photos** — Hertell's photos include scribbled
  refdes labels we currently can't read. Tesseract or a vision LLM pass
  could pull them.

- **YouTube transcripts** — `yt-dlp --skip-download --write-auto-subs`
  for a curated channel list (Adrian's Digital Basement etc.). Scripted
  but not yet integrated.

- **Incremental embedding** — `extract.embed` currently skips already-
  embedded sections by `(section_id, model)`. When the sections table is
  rebuilt the section_ids shift and we re-embed everything. Stabilize the
  IDs (hash by source_url + section_idx) so re-embedding is truly
  incremental.

- **Sentence-level retrieval** — currently we embed at section
  granularity. For long pages like the A4000 Hardware index (~1800 chars),
  per-paragraph embedding may surface tighter excerpts.

## Validation / quality

- **Cross-chip-version handling** — A500's U7 (CIA) is a different chip
  from A1200's U7. Right now `/api/refdes/{refdes}` correctly lists all
  models containing U7, but the UI presents them as one set. Per-model
  separation in the result UI.

- **A4000 audio refdes F12** — F12 is the most-mentioned "refdes" in the
  Hertell corpus, but it's actually the WinUAE keyboard shortcut.
  Validated (it's in 0 schematics) so the UI flags it. Better fix: stop
  the regex from matching F-prefixed digits when surrounded by WinUAE
  contextual cues.

- **R1200 ReAmiga shorthand** — same family. Hertell uses "R1200"
  informally to mean "ReAmiga 1200" project. Currently flagged. Same fix
  as above.

## Operations

- **Service supervisor** — uvicorn currently runs as a foreground process.
  A launchd plist (macOS) or systemd unit (Linux) for autostart.

- **Log rotation** — `logs/api.log` grows unbounded. Add `RotatingFileHandler`.

- **Backup script** — `processed/knowledge.sqlite` is reproducible from
  the raw mirrors but the rebuild takes several minutes. Periodic backup
  of just that file would shave restore time.

- **Containerization** — a Dockerfile and `docker-compose.yml` so
  someone can `docker compose up` and have everything (uvicorn + Ollama
  + the indexes) running. Defer until the corpus is stable.

## Tests

- **More advisor scenarios** — current four tests cover the happy path
  and the validator. Add tests for known-failure modes (out-of-corpus
  symptom, Ollama unreachable, malformed JSON from the model).

- **UI smoke tests** — Playwright-based: load `/viewer/`, click Paula,
  expect the schematic tab to open with U200 highlighted.

- **Mirror invariant tests** — a tiny fixture HTML page + golden JSONL
  output to catch parser regressions without needing the full 2.5 GB
  mirror on CI.

## Long-term

- **Web UI for adding new boards** — drag a `.kicad_sch` / `.kicad_pcb`
  into the viewer, run the indexers, get a permanent URL.

- **Per-board chat history** — sticky Ask conversations scoped to a
  board, persisted client-side.

- **Schematic netlist navigation** — given a refdes, list every other
  refdes connected via the same net. Possible from KiCad sources;
  PDF-only models need OCR.

- **MCP server** — expose the same `/api/*` surface as a Model Context
  Protocol server so Claude / Cursor / Claude Code can query the
  knowledge base from any LLM context.
