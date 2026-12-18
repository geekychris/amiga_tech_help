# A tour of BoingTrace

Screenshots from the running instance, captured 2026-12-17. The numbers
quoted here (sections, nodes, boards) come from that instance. They grow
as the crawlers and extractors are re-run.

- [Board explorer](#board-explorer)
- [Ask AI: the LLM repair advisor](#ask-ai-the-llm-repair-advisor)
- [Search: keyword with facets, and semantic](#search-keyword-with-facets-and-semantic)
- [The crawled knowledge base](#the-crawled-knowledge-base)
- [Converted schematics and boards](#converted-schematics-and-boards)

---

## Board explorer

![Board landing page](screenshots/01-boards.jpg)

The landing page lists every board we can show, grouped by how it is
rendered:

- **Interactive boards (KiCanvas WebGL).** KiCad sources: the A2000
  Rev 6.2 recreation, the A4092 SCSI card, and four boards that were
  converted from KiCad 5 (see [below](#converted-schematics-and-boards)).
- **NetScope boards.** Hand-traced PCB data mirrored from amigapcb.org
  for boards with no KiCad source: A500, A600, A1200, A4000D, A4000T,
  CD32 and the A2386sx bridgeboard.
- **Schematic only.** AmigaWiki service-manual PDFs (A1200, A4000,
  CD32), the A1000 PNG scans, and sources we track but cannot render yet
  (A4000 KiCad 9 nightly, an EAGLE A4000, gerber-only daughterboard).

Every board page has the same sidebar: **Ask AI**, **Lookup**,
**Search** and **Graph**.

---

## Ask AI: the LLM repair advisor

![Ask AI answering "no audio on one channel" on the A2000](screenshots/02-ask-ai.jpg)

Type a symptom in plain English. The question above is *"no audio on one
channel"*, asked on the Amiga 2000 board page, so the answer is scoped to
the A2000.

What happens behind the button (details in [retrieval.md](retrieval.md)):

1. The model is inferred from the board page or the question.
2. Hybrid retrieval: the question is embedded with `nomic-embed-text`
   and ranked by cosine similarity, ranked again with SQLite FTS5, and
   the two are merged 60/40. Sections that mention the inferred model get
   a boost.
3. The top sections, plus the list of refdes that really exist on that
   model's schematic, go to a local Ollama model with a JSON schema.
   The model is chosen in the **Model** dropdown: `llama3.2` is the fast
   default, `nemotron` 70B the slow, highest-quality option. The line
   under the dropdown shows which Ollama host answered.
4. Every refdes in the reply is checked against the schematic. Parts
   that don't exist on the board are shown as "not in schematic" instead
   of becoming a broken jump link.

The answer panel shows:

| Part | What it is |
|---|---|
| **Most likely cause** | One-line diagnosis, marked *AI generated* and scoped to the model |
| **Reasoning** | Why, citing the retrieved excerpts as `[n]` |
| **Suggested checks** | Ordered steps, each with a *Why*, its citation, a refdes pill (`C104 ▾`) and the schematic PDF. The pill's menu jumps to the part on the PCB, the KiCad sheet, or the PDF page. 👍 / 👎 / *fixed it* record feedback. |
| **Quick jumps** | Every validated part and schematic in one row |
| **Sources the model read** | The corpus sections behind the answer, as `[sNNNN]` links: here YouTube repair-video transcripts with timestamps |

Every call is logged (prompts, retrieved sections, model, timings and
the full response) to the LLM call log on the admin page.

The same advisor is available as `GET/POST /api/advise`.

---

## Search: keyword with facets, and semantic

**Keyword mode (FTS5)**: `battery leak model:A4000`

![Keyword search with refdes, chip, model and source facets](screenshots/04-search-keyword-facets.jpg)

Plain text plus optional fields: `refdes:`, `chip:`, `model:`, `min:`,
`max:`, `sort:`, and `mode:semantic`. A comma list inside a field means
OR (`refdes:U175,U176`).

Above the results are facets for the matching set: the **refdes**,
**chips**, **models** and **sources** they mention, with counts. Click
one to narrow the search. Each hit shows its source (`hertell`,
`youtube`, `eab`), its score, the models it is about, and every refdes
and chip it mentions as jump pills. Results page, and export to **CSV**.

**Semantic mode**: `battery leak damage`

![Semantic search ranked by embedding similarity](screenshots/03-search-semantic.jpg)

Semantic mode embeds the query and ranks every section by cosine
similarity (`sim 0.711`), so it finds passages that use different words,
such as video transcripts that talk about a "leaking GP battery".
Facets are only available in keyword mode.

---

## The crawled knowledge base

The corpus is built by crawlers that each write to a dated directory
under `raw/`. Extractors then turn the raw pages into sections in
`processed/knowledge.sqlite`. Per-crawler details:
[crawlers.md](crawlers.md). Formats and how each one links back:
[sources.md](sources.md).

| Source | Crawler | What we keep | Sections |
|---|---|---|---|
| YouTube repair channels | `crawl/youtube_channel.py` (yt-dlp) | English transcripts, cut into timestamped chunks | 10,309 |
| English Amiga Board (EAB) | `crawl/eab/` (Scrapy + Playwright, which solves the Anubis proof-of-work page) | hardware-forum threads, per post | 2,713 |
| Hertell's WordPress | `crawl/mirror_hertell.sh` (wget mirror) | repair and build guides, split on Symptom / Fix | 78 |
| AmigaWiki | `crawl/mirror_amigawiki_schematics.sh` | Commodore service-manual schematic PDFs | ground truth |
| amigapcb.org / NetScope | `crawl/mirror_netscope.sh` | traced layouts: parts, pins, nets, layer rasters | ground truth |

That is **13,100 sections**, mentioning 660 distinct refdes, 13 custom
chips and 16 models. Every section is embedded for semantic search.
Every refdes found in prose is checked against the schematics, so the
UI only offers jumps to parts that exist.

On top of the sections, `ingest/` builds a knowledge graph in
Gravel, a separate Rust graph engine (not yet published), that links chips, refdes
slots, nets, symptoms, tests, replacements and the documents that
mention them:

![Knowledge graph of models, symptoms and documents](screenshots/08-knowledge-graph.jpg)

The graph above is the A2000 model node expanded one hop. It links
symptoms (purple: *Paula audio/IO fault*, *Chip RAM failure*,
*Capacitor leakage*, …) and documents (blue) to the models (teal) they
apply to. The current graph holds 22 chips, 352 documents, 2,922 nets,
2,902 refdes slots, 29 symptoms, 12 tests and 11 replacements. The
**Graph** tab on each board page searches it. The visual explorer at
`/viewer/admin-graph.html` is for admins.

---

## Converted schematics and boards

Most open Amiga board recreations were drawn in KiCad 5, and KiCanvas
(the in-browser renderer) only reads KiCad 6 and later. Several formats
are converted so they can all be shown and cross-linked.

**KiCad 5 → KiCad 8.** `scripts/upgrade_kicad_pcbs.sh` runs KiCad's own
`pcbnew` Python module to load each legacy board and save it as KiCad 8
(format `20241229`). Four boards were converted this way:

- Rämixx 500 (A500+ Rev 8A.1), SukkoPera
- A600 Reborn, istedman
- ReAmiga 3000TH, Hertell and iansbremner
- CD32 controller from BleuLlama's peripherals set

**KiCad → SVG.** `kicad/_build_svg_cache.py` runs `kicad-cli` to render
every board (top, silk and bottom views) and every schematic sheet to
SVG, about 130 files. This works without WebGL, makes layers easy to
compare, and covers sources KiCanvas can't open:

![ReAmiga 3000 converted from KiCad 5, rendered as SVG](screenshots/05-converted-reamiga3000.jpg)

**Schematic sheets → chip index.** `extract.kicad_sheets` reads each
placed symbol's `Value` field, so a chip name resolves to the right part
on the right sheet for each board: **Paula** is U200 on the A2000 and
U400 on the ReAmiga 3000. The schematic viewer opens the sheet, finds
the refdes in the SVG text, and outlines it:

![A2000 Paula sheet with U200 highlighted](screenshots/07-schematic-paula.jpg)

**NetScope → interactive raster + parts.** For the boards with no KiCad
source (A500, A600, A1200, A4000D, A4000T, CD32, A2386sx), the
amigapcb.org NetScope data (layer images, `parts.json`, nets) is
mirrored and drawn by `board-netscope.html`, which has layer toggles, a
net tracer and refdes jumps. Below, the A4000D Rev B is opened at
`refdes=U975`, the area that battery leaks most often damage:

![A4000D NetScope board with U975 highlighted](screenshots/06-netscope-a4000.jpg)

**AmigaWiki PDFs → refdes coordinates.** The service-manual PDFs have a
text layer, so `extract.pdf_refdes_xy` uses pdfplumber to record each
refdes as (page, x, y). A PDF jump opens the right page with the part
highlighted, which gives A1200, A4000 and CD32 part-level schematic
links without any KiCad source.
