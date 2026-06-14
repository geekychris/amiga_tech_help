# Sources, rendering, hyperlinking

There are six source classes feeding BoingTrace today, each with its own
ingest path, on-disk shape, viewer rendering, and citation/hyperlink
strategy.

| Source | Format | Ingest | Renders in | Citation hyperlink |
|--------|--------|--------|------------|--------------------|
| Hertell wordpress | HTML | `wp_parse` | external (raw post link) | `wordpress.hertell.nu/?p=618` |
| EAB forum | HTML | `eab_playwright` parse | external (eab.abime.net thread URL) | `eab.abime.net/showthread.php?t=...` |
| YouTube transcripts | VTT subtitles | `youtube_channel` → `run_youtube` | external (youtube.com with `&t=Ns` anchor) | `youtube.com/watch?v=ABC&t=240s` |
| AmigaWiki schematics | PDF | `mirror_amigawiki_schematics` | `pdf-jump.html` (pdf.js) | `/pdfs/A4000_Rb.pdf#page=9&refdes=U175` |
| KiCad sources | `.kicad_pcb` / `.kicad_sch` sexpr | `board_positions`, `kicad_sheets` | `board.html` (KiCanvas) / `board-svg.html` | `board.html?board=…&pcb=…&refdes=…` |
| NetScope amigapcb | raster + parts.json | `mirror_netscope.sh` | `board-netscope.html` | `board-netscope.html?board=…&refdes=…` |

The rest of this doc walks through each. The unifying idea is:

> every refdes / chip / model token, whether it came from a forum post or
> a schematic PDF, is rendered as a clickable chip that opens a
> jump-menu listing every place that token lives — across all sources.
> The menu is constructed by the `/api/refdes/{value}` lookup, which is
> the cross-source index.

## 1. Hertell wordpress

### Format

Hertell's `wordpress.hertell.nu` is mirrored via `wget --mirror` into
`raw/hertell/<DATE>/wordpress.hertell.nu/`. Each mirrored HTML file is
literally a `<title>...<div class="post-<id>">...<div class="post-title">...`
DOM tree, save for one wget quirk: query-string URLs like
`https://wordpress.hertell.nu/?p=618` are saved with a `.html` suffix
appended to the query, producing `index.html?p=618.html`.

### Ingest

`extract.wp_parse.parse_file(path, mirror_root)` does the work:

1. Parses the HTML with BeautifulSoup.
2. Reconstructs `source_url = https://wordpress.hertell.nu/?p=618` from
   the filename via `_wp_file_to_url` (reversing wget's mangling).
3. Finds the `<div id="post-{id}">` block; `post_id` and `page_type`
   (post vs page) come from the URL query and the div id.
4. Walks the post body, splitting on `<p><strong>...</strong></p>`
   boundaries that end in `:` (the `SYMPTOM_HEADING_RE` rule). Each
   resulting block becomes a `Section` with its `heading`.
5. For each section, runs the refdes / chip / model regexes from
   `extract.refdes` and bundles the counters.

Output: `processed/hertell/posts.jsonl`, one `Page` per line. `api.db`
ingests it into `sections` plus the edge tables.

### Rendering & hyperlinks

Hertell sections render as **external links** in the viewer — clicking
the section title opens `wordpress.hertell.nu/?p=618` in a new tab. The
section's `heading` (the symptom title) is shown as a `§ Green Screen,
Powerled flashes` chip in search cards and the advise() citation list.

When advise() cites a Hertell section, the citation block in
`viewer/ask-tab.js` shows:

- a "source: hertell" pill (colour-coded purple via `srch-source-hertell`)
- a clickable section title that opens `source_url` externally
- the heading
- when refdes pills are present, each refdes is a clickable chip that
  opens the jump-menu

The jump-menu for a refdes coming from a Hertell section is identical to
any other source — it offers all the cross-source actions (pan in the
current board, open KiCanvas, open NetScope, open schematic PDF).

## 2. EAB (English Amiga Board)

### Format

EAB is a vBulletin forum fronted by Anubis, a JavaScript proof-of-work
challenge. Plain HTTP clients can't get past it. We use a Scrapy
project (`crawl/eab/`) where scrapy-playwright solves Anubis on the
first request, the `techaro.lol-anubis-auth` cookie is captured in the
Scrapy cookie jar, and the bulk fetches run through the much-faster
vanilla Scrapy HTTP downloader. When the cookie expires (~30 min),
`AnubisRecoveryMiddleware` detects the interstitial in any response
body and re-routes that request through Playwright to re-solve.

Output layout (unchanged from the previous Playwright-only script, so
`extract/run_eab.py` doesn't care which crawler ran):

- `raw/eab/<DATE>/threads/<thread_id>/page-<N>.html` — raw vBulletin HTML
- `raw/eab/<DATE>/index.jsonl` — one row per thread with id, subforum,
  title, url, captured_at

### Ingest

`extract.run_eab` reads `index.jsonl` + the per-thread HTML pages, parses
the vBulletin post markup with BeautifulSoup, and writes
`processed/eab/posts.jsonl` in the same `Page`/`Section` shape as
Hertell. The "section" granularity here is one section per post — EAB
threads aren't structured the way Hertell long-form posts are.

### Hyperlinks

Same external-link strategy as Hertell. Citation `source_url` is
`https://eab.abime.net/showthread.php?t=<thread>`, optionally with a
`#post<post_id>` anchor when we captured one. The source pill is
colour-coded blue (`srch-source-eab`).

EAB is gated behind `feature.eab_corpus` — the flag can be turned off
from `/admin` to hide EAB from search and advise() entirely.

## 3. YouTube transcripts

### Format

Each crawled video produces:

- `raw/youtube/<channel-slug>/<DATE>/index.jsonl` — one row per video:
  `video_id, title, upload_date, duration, view_count, description`.
- `raw/youtube/<channel-slug>/<DATE>/subs/<video_id>.en.vtt` — the
  YouTube auto-generated WebVTT captions.

VTT has rolling-text duplication: each cue repeats a few words from the
previous cue while adding new ones, so naive concatenation triples the
text. `extract.run_youtube` collapses this via a prefix-extend dedup:
each cue is compared to the running buffer, and only the new suffix is
kept.

### Ingest

`extract.run_youtube`:

1. For each video, parses the VTT with the rolling-dedup logic.
2. Splits the deduped transcript into ~60-second windows by timestamp.
3. Drops videos whose metadata + first lines of caption don't match
   `AMIGA_KEYWORDS_RE` (filters out non-Amiga content from a generalist
   channel).
4. For each window, builds a `Section` with:
   - `heading` = the human-readable time offset (`"04:00"`).
   - `text` = the deduped caption text.
   - `source_url` = `https://www.youtube.com/watch?v=<id>&t=<sec>s`.
   - `post_id` = a deterministic 8-byte hash of the video id (so the
     same video gets stable section ids across re-ingests).
5. Runs the refdes / chip / model extraction over the caption text.

Output: `processed/youtube/posts.jsonl`.

### Hyperlinks

YouTube citations link directly to the `&t=<sec>s` anchor — clicking a
search result for "Paula audio fix" at minute 4 opens the YouTube
player at minute 4. The source pill is red (`srch-source-youtube`).

YouTube is gated behind `feature.youtube_corpus`.

## 4. AmigaWiki schematic PDFs

### Format

`crawl/mirror_amigawiki_schematics.sh` wgets the schematic index page,
then each linked PDF, into `raw/amigawiki/<DATE>/pdfs/`. PDF filenames
encode the model + revision (`A4000_Rb.pdf`, `A4000T_R4.pdf`,
`CD32_R3.pdf`, ...). They all have embedded text layers — no OCR
required.

### Ingest

Three extractors share the PDFs:

1. **`extract.pdf_refdes`** — walks every page, finds refdes tokens via
   the same regex used on forum text, and emits
   `(model, refdes, pdf_file)` rows into the `schematic_refdes` table.
   `model` is derived from the filename via `extract.pdf_refdes.model_for_filename`.
   This is the **ground truth** that the advise() prompt uses to validate
   LLM-suggested refdes.
2. **`extract.pdf_refdes_pages`** — also records the page number a
   refdes appears on, so `/api/refdes/{value}` can return
   `{pdf: "A4000_Rb.pdf", page: 9}`.
3. **`extract.pdf_refdes_xy`** — uses pdfplumber's word-level bbox API
   to record the `(x, y, width, height)` of each refdes word on each
   page, scaled to PDF points. Output: `processed/pdf_refdes_xy.json`.
   This is what powers the highlight box in `pdf-jump.html`.

A fourth extractor, **`extract.chip_refdes_map`**, uses the same PDFs to
build the chip-name → refdes map: it scans for chip-name words
(`Paula`, `Agnus`, …), and for each, picks the nearest `U…` refdes
within ~80 PDF points. Output:
`processed/chip_to_refdes_by_model.json`. This is how "click `Paula`
on a NetScope board" knows to pan to `U400`.

### Rendering & hyperlinks

PDFs render in `viewer/pdf-jump.html`, a pdf.js viewer that:

- Loads the PDF via `/pdfs/<file>` (`api/server.py` resolves to the
  latest dated mirror dir).
- On load, reads `?refdes=U175` from the URL.
- Fetches `/api/refdes-pdf-xy/{refdes}` to get the XY box on the right
  page.
- Calls pdf.js's page renderer at the right zoom, then overlays a
  highlight rectangle on the refdes.

Citation hyperlink shape:

- `/pdfs/A4000_Rb.pdf#page=9` — bare PDF deep link (works in any pdf
  reader).
- `/viewer/pdf-jump.html?pdf=A4000_Rb.pdf&page=9&refdes=U175` —
  interactive viewer with highlight.

The jump-menu offers both: "open PDF (page 9)" and "open interactive
viewer (highlights U175)".

## 5. KiCad sources

### Format

Every subdir of `kicad/` is a git clone of an upstream open-source KiCad
Amiga project (see `scripts/setup_kicad.sh`'s `REPOS` list). KiCad files
are S-expressions — `.kicad_pcb` for boards, `.kicad_sch` for
schematics. The format version is stamped near the top of each file as
`(version YYYYMMDD)`.

`kicad/_inventory.py` walks every board dir, records each PCB and SCH
file's version, and tags it with one of:

| Renderer | Range | What it means |
|----------|-------|--------------|
| `kicanvas-webgl` | `20211014 ≤ v < 20250000` | KiCanvas WebGL parser handles it |
| `kicad-cli-svg` | anything else with a version | falls back to a pre-rendered SVG |
| `none` | unparseable | inventory tags but viewer says "unrenderable" |

KiCad 9 nightly (`v >= 20250000`) and KiCad 5 legacy `.sch` go through
`kicad-cli-svg`. KiCad 5 layout `.kicad_pcb` can optionally be upgraded
in-place via `scripts/upgrade_kicad_pcbs.sh`, which drives KiCad-bundled
pcbnew to load + save as KiCad 8 sexpr — that bumps the version to
`20241229` and unlocks KiCanvas rendering.

### Ingest

Two indexes get built per board:

1. **`extract.board_positions`** scans every `.kicad_pcb` for
   `(footprint ...)` blocks with `(at X Y rot)` + `(property "Reference"
   "U175" ...)`. Output:

   ```
   processed/board_positions.json
   { <board_dir>: {
       pcb_file: "kicad/<board>/.../board.kicad_pcb",
       viewbox:  { x, y, w, h },                 // in mm, from Edge.Cuts
       refdes:   { U175: {x: 12.34, y: 56.78}, ... }
   } }
   ```

   For a board dir with multiple PCBs (main board + daughterboards), the
   PCB with the most refdes is kept as the "main board". Daughterboards
   render fine in KiCanvas but lose the cross-source refdes jump.

2. **`extract.kicad_sheets`** scans every `.kicad_sch` for
   `(symbol …)` blocks with `(property "Reference" "U100" …)` and
   `(property "Value" "Paula" …)`. Output:

   ```
   processed/kicad_sheets.json
   { <board_dir>: {
       by_refdes: { U200: [ {sheet_name, sheet_path, svg_path, model, value} ] },
       by_chip:   { Paula: [{refdes: U200, sheet_name, ...}] }
   } }
   ```

   When the user clicks `Paula` in the chip column of a search card,
   the jump-menu uses `by_chip.Paula` to route them to the right sheet.

### Rendering & hyperlinks

Three viewers handle KiCad files:

| Viewer | Renders | When |
|--------|---------|------|
| `viewer/board.html` | `.kicad_pcb` or `.kicad_sch` via KiCanvas WebGL | KiCad 6/7/8 sexpr |
| `viewer/board-svg.html` | pre-rendered SVG (kicad-cli) | KiCad 5 legacy + KiCad 9 nightly |
| `viewer/sch.html` | a single sheet SVG with refdes highlight | jump-menu's "open sheet" action |

Citation hyperlink shape:

- `/viewer/board.html?board=a4091-a4092&pcb=Kicad/A4092/A4092.kicad_pcb&refdes=U175`
- `/viewer/board-svg.html?board=ramixx500&view=top&refdes=U175`
- `/viewer/sch.html?svg=kicad/_svg_cache/reamiga-3000/sheet-foo.svg&refdes=U200`

All three honour the `?refdes=...` query: `board.html` calls KiCanvas's
"select by ref" API + a pan-to-position helper using
`/api/board-positions`; `board-svg.html` uses the same positions blob to
draw an SVG highlight rectangle; `sch.html` reads `kicad_sheets.json`
to find which sheet to open.

## 6. NetScope amigapcb

### Format

`crawl/mirror_netscope.sh` wgets the amigapcb.org mirror — a raster +
parts.json bundle per board:

```
raw/netscope/<DATE>/<board_id>/
  index.json          # board metadata: id, name, group (a500/a4000/cd32/...)
  parts.json          # array of { refdes, x, y, w, h, layer, pin: [...] }
  raster_top.png
  raster_bot.png
  raster_silk.png
  ...
```

`parts.json` is the key — each `pin` carries `{ pin_no, netname, x, y }`
so the viewer can do net-tracing without parsing a KiCad file.

### Rendering & hyperlinks

`viewer/board-netscope.html` is a custom canvas viewer:

- Composites raster layers (top, bottom, silk, mask, planes) with per-
  layer opacity.
- Reads `parts.json` and overlays clickable refdes hit-boxes.
- Click a refdes → pan + select + show a side panel with its pins.
- Click a pin → traces the net (highlights all other refdes/pins
  carrying the same `netname`).

The board catalogue card uses
`/viewer/board-netscope.html?board=a4k`. The jump-menu adds
`&refdes=U175` for cross-source navigation.

There's no separate "schematic" view for NetScope boards — the
amigapcb mirror is layout-only. The jump-menu therefore routes
schematic links to the AmigaWiki PDF for the same model when the user
asks for "open schematic".

## Cross-source hyperlinking — `/api/refdes/{value}`

This is the central index that lets a click on any refdes (whether in a
forum post, search card, advise() citation, or a board pin) open a menu
of "every place this refdes lives":

```
GET /api/refdes/U175[?model=A4000]
{
  "kicad_boards": [
    { dir, pcb, model, sheet_name, sheet_path, svg_path, value },
    ...
  ],
  "netscope_boards": [
    { dir, model, x, y },
    ...
  ],
  "schematic_pages": [
    { pdf: "A4000_Rb.pdf", page: 9, model: "A4000" },
    ...
  ],
  "sections": [
    { id, title, heading, source_url, score },
    ...
  ]
}
```

`viewer/jump-menu.js` consumes this and renders a popup with one button
per category. The "Pan in current view" button is always offered when
the active viewer can hit the refdes.

## Source labels

Both the citation pill on each card and the `source:` filter facet in
the unified Search tab use friendly labels rather than raw hostnames:

| Label | URL substring |
|-------|---------------|
| `youtube` | `youtube.com` |
| `hertell` | `hertell` |
| `eab` | `eab.abime` |
| `amigawiki` | `amigawiki` |
| `other` | anything else |

Mapping lives in `api/server.py` → `SOURCE_LABELS` and is applied via a
SQL `CASE` expression (for filter + facet queries) and a Python helper
(for projecting individual rows). When a new crawler comes online, add
one row and the facet picks it up immediately. See [retrieval.md](retrieval.md)
for how `source` participates in `/api/filter`.

## Annotations as a "seventh source"

User notes added via `viewer/annotations.js` (per `(board, refdes)`)
aren't ingested into the corpus — they live in their own `annotations`
table and surface in the jump-menu (alongside the cross-source links)
and on each per-refdes panel in board.html. See `roadmap.md` for the
plan to promote them to a first-class corpus citation.
