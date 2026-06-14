# Data pipeline

From `raw/` to `processed/` to `processed/knowledge.sqlite`. Three
stages, each idempotent:

```
   crawl   raw/<source>/<DATE>/...
     │
     ▼
   parse   processed/<source>/posts.jsonl
     │     (one Page per line, each carrying Sections + extracted tokens)
     │
     ▼
   load    processed/knowledge.sqlite
           sections, sections_fts, section_refdes, section_chips,
           section_models, section_embeddings, schematic_refdes, ...
```

The parsers are per-source; the loader is shared. Refdes / chip / model
extraction is the same regex set across all parsers, so a "Paula" in a
forum post and a "Paula" on a schematic PDF map to the same token.

## The shared types

`extract.wp_parse` defines the canonical shape; every other parser
matches it.

```python
@dataclasses.dataclass
class Section:
    heading: str | None       # symptom / topic title
    text: str                 # plain text body
    refdes: dict[str, int]    # {'U175': 3, 'C443': 1, ...}
    custom_chips: dict[str, int]
    models: list[str]
    linked_pdfs: list[str]
    linked_images: list[str]

@dataclasses.dataclass
class Page:
    source_url: str           # canonical URL of the originating doc
    source_path: str          # path relative to repo root (for debug)
    title: str
    post_id: int | None       # stable per-source id (see below)
    page_type: str            # 'post' | 'page' | 'video' | 'thread' | ...
    body_text: str
    sections: list[Section]
    refdes_total: dict[str, int]
    custom_chips_total: dict[str, int]
    models_total: list[str]
    linked_pdfs: list[str]
    linked_images: list[str]
```

When extractors emit JSONL, each line is one `Page` as JSON. `api.db`
ingests the JSONL and explodes into the SQLite edge tables.

`post_id` semantics:
- Hertell: WordPress post id from `?p=<n>` query.
- EAB: vBulletin thread id.
- YouTube: 8-byte hash of `video_id` cast to int — stable across
  re-ingests so embeddings don't have to be recomputed.

## Stage 1 — parse

### Hertell — `extract.wp_parse` + `extract.run_hertell`

1. `iter_post_files(mirror_root)` walks every `index.html?p=<n>.html` or
   `index.html?page_id=<n>.html` under the host dir.
2. `parse_file` reconstructs `source_url` from the filename, locates the
   post body (`<div id="post-<id>">`), and splits on
   `<p><strong>Heading:</strong></p>` boundaries.
3. Pass 1 collects every parsed Page.
4. Pass 2 deduplicates by post id — WordPress serves `?p=N` and
   `?page_id=N` for the same content; we keep one canonical copy.
5. Pass 3 writes JSONL.

The `<strong>Heading:</strong>` splitter is what gives Hertell its
unusually-good section granularity. Hertell writes long pages with many
symptom sub-sections; without splitting, a search for "yellow screen"
would surface a 4 000-word page rather than the one paragraph that
discusses it.

### EAB — `extract.run_eab`

Reads `raw/eab/<DATE>/index.jsonl` + each thread's per-page HTML.
Parses the vBulletin post markup with BeautifulSoup. One Section per
post (the thread itself doesn't structure into sub-sections like
Hertell does).

`source_url` per Section: `https://eab.abime.net/showthread.php?t=<tid>`
plus a `#post<post_id>` anchor when available.

### YouTube — `extract.run_youtube`

For each VTT in `raw/youtube/<channel>/<DATE>/subs/`:

1. Parse the VTT cues. Each cue has a start/end timestamp and text.
2. Roll-up dedup: VTT auto-captions repeat words across cues. The dedup
   logic compares each cue against a running buffer and keeps only the
   new suffix. Result: a continuous transcript with no triplication.
3. Split into ~60-second windows. Each window becomes a Section with
   `heading = "MM:SS"` and `source_url = "...&t=<sec>s"`.
4. Drop videos whose metadata + first lines don't match
   `AMIGA_KEYWORDS_RE` (the channel may be a generalist channel with
   non-Amiga content).

The 60-second window is a compromise: small enough that search lands
the user near the right moment in the video, big enough that one
sentence's worth of context comes along.

### AmigaWiki PDFs

PDFs don't go through the same Page/Section pipeline — they're
schematic ground truth, not corpus prose. See stage 2.

## Stage 2 — extract refdes / chip / model

This is the same regex pass applied to every text source.

### refdes — `extract.refdes.find_refdes`

```python
REFDES_RE = re.compile(
    r"\b(U|R|C|Q|D|J|L|Y|K|T|S|F|FB|TP|CN)(\d{1,4})\b(?!\d)",
    re.IGNORECASE,
)
```

Letters cover the common Commodore-schematic designators:
- `U` = IC, `R` = resistor, `C` = cap, `Q` = transistor, `D` = diode
- `J` = jumper/connector, `L` = inductor, `Y` = crystal
- `K` = relay, `T` = transformer, `S` = switch, `F` = fuse
- `FB` = ferrite bead, `TP` = test point, `CN` = connector

`(?!\d)` prevents truncation — `R12345` is rejected (5+ digit numbers
are very rarely refdes).

Normalisation: prefix uppercased, digits raw — `u175` and `U175` merge
into `U175`.

### chips — `extract.refdes.find_custom_chips`

Case-sensitive word-boundary match against:

> Agnus, Fat Agnus, Super Agnus, Alice, Lisa, Paula, Denise, Super
> Denise, Gary, Buster, Super Buster, Ramsey, Amber, Bridgette, Akiko,
> CIA, Gayle, Budgie, Fat Gary

Case-sensitive matters: "paula" the chip vs "paula" inside another word
("Paula's blog") — we'd rather skip the latter.

Adding a chip: append to `CUSTOM_CHIPS` in `extract/refdes.py`. The
regex is rebuilt at import. The chip will also need a row in
`extract.chip_refdes_map.CHIP_NAMES_BY_LEN` (see stage 3) for the chip
→ refdes mapping to find it.

### model codes — `extract.refdes.find_models`

Per-model regex list, **specific patterns first** (so A4000T matches
before A4000):

```
A4000T, A4000CR, A4000, A3000T, A3000, A2000, A1200, A1000,
A600, A500+, A500, CD32, A3640, A3630, A2630, A2620, TF1260
```

Why explicit `(?<!{_NA})...(?!{_NA})` lookarounds instead of `\b`?
Because filenames like `A4000CR_Rd_schematic.pdf` embed the model in a
token where `_` is part of `\w` — `\bA4000CR\b` would fail because `_`
acts as a word char. We treat alphanumerics as the boundary instead.

### Where these run

Each parser calls `find_refdes(section.text)` / `find_custom_chips(...)`
/ `find_models(...)` while building Sections. The counters land in the
JSONL line; `api.db.build` explodes them into the edge tables.

## Stage 3 — PDF refdes ground truth

The corpus parsers tag whatever the regex finds, false positives and
all. The PDF schematics are the **validator** — a refdes that doesn't
appear in any AmigaWiki PDF for the inferred model is almost certainly
not a real refdes (`F12` is the WinUAE keyboard shortcut, not a fuse;
`R1200` is Hertell's "ReAmiga 1200" shorthand, not a resistor).

Three extractors share the PDFs:

### `extract.pdf_refdes` — schematic_refdes

For each PDF in `raw/amigawiki/<DATE>/pdfs/`:

1. Derive model from filename via `model_for_filename`
   (`A4000_Rb.pdf` → `A4000`).
2. Extract text with pdfplumber, run `REFDES_RE` over it.
3. Insert one row per `(model, refdes, pdf_file)` into the
   `schematic_refdes` table.

The advise() prompt builder reads this table:

```python
valid_refdes = [r["refdes"] for r in conn.execute(
    "SELECT DISTINCT refdes FROM schematic_refdes WHERE model = ?", (model,))]
```

and the LLM is told "only refer to these refdes; never invent new
ones". After the response comes back, advise() drops any
`jump_targets[].value` and any `checks[].refdes` that doesn't appear in
this set. Hallucinated refdes are recorded as `refdes_unvalidated` so
admins can audit.

### `extract.pdf_refdes_pages` — page index

Same scan as `pdf_refdes`, but records the **page number** each refdes
is mentioned on. Output: a per-PDF index used by the jump-menu's "open
PDF page N" action.

### `extract.pdf_refdes_xy` — XY box index

Uses pdfplumber's word-level bbox to record the `(x0, y0, x1, y1)` of
every refdes word on every page. Output:
`processed/schematic_refdes_xy.json`. Used by `viewer/pdf-jump.html` to
draw the highlight rectangle on top of the rendered PDF page.

### `extract.chip_refdes_map` — chip → refdes per model

Walks every PDF and, for every chip-name word it finds, picks the
nearest `U…` refdes within ~80 PDF points (≈ 1.1 in) on the same page.
That's the "the chip's silkscreen label is next to its package"
convention Commodore used.

Output: `processed/chip_to_refdes_by_model.json`

```
{
  "A4000": {
    "Paula": {"refdes": "U400", "pdf": "A4000_Rb.pdf",
              "page": 9, "distance": 14.2},
    ...
  },
  ...
}
```

`distance` lets the viewer surface a confidence cue. A 5-point distance
is "directly underneath the chip"; 80 points is "on the same page but
might be a different chip in a tight cluster".

## Stage 4 — KiCad ground truth

Same purpose as the PDF ground truth (validate refdes, drive
deep-links), but built from KiCad sources rather than PDFs. See
[sources.md](sources.md) for the per-file details. The two output files
are:

- `processed/board_positions.json` — viewbox + `{refdes: (x, y)}` per
  board, in mm.
- `processed/kicad_sheets.json` — per board, the schematic sheet that
  each refdes / chip lives on.

## Stage 5 — load into SQLite

`api.db.build` is the single entry point:

```python
build({
    "hertell": ROOT / "processed/hertell/posts.jsonl",
    "eab":     ROOT / "processed/eab/posts.jsonl",
    "youtube": ROOT / "processed/youtube/posts.jsonl",
})
```

What it does, in order:

1. Drop the corpus tables (`sources`, `sections`, `section_*`,
   `sections_fts`, `schematic_refdes`).
2. Re-create them from `SCHEMA`.
3. For each `(source_name, jsonl_path)`:
   - Insert a row in `sources`.
   - For each line, insert one row in `sections` + edge rows in
     `section_refdes`, `section_chips`, `section_models`,
     `section_pdfs`.
4. Re-build `sections_fts` from `sections` (FTS5 is a virtual table
   that mirrors a source table; we `INSERT INTO sections_fts(...)
   SELECT ... FROM sections`).
5. Replay `extract.pdf_refdes` into `schematic_refdes`.

The **auxiliary tables** (`users`, `feature_flags`, `audit_log`,
`llm_log`, `annotations`, `section_embeddings`) are
`CREATE TABLE IF NOT EXISTS` and are never dropped. Embeddings survive
DB rebuilds — they're keyed on `section_id`, which is stable if the
JSONL ordering is stable, which it is because `iter_post_files` walks
in deterministic order and the dedup pass is stable.

## Stage 6 — embed

`extract.embed` walks `sections` row-by-row, calls Ollama
`/api/embeddings` with `nomic-embed-text`, packs the 768-float vector
into a little-endian blob, and writes to `section_embeddings`.

The text fed to the embedder is `title + heading + text` — including
title and heading means a query for "green screen" hits even when the
section body uses related terms.

`pack_vec` / `unpack_vec` (in `api.llm`) handle the struct.pack
serialisation. The blob is queried row-by-row at search time and cosine
similarity computed in Python — this is the slow path that
`roadmap.md`'s "sqlite-vec" feature replaces with an ANN index.

## Data cleansing & mapping rules

A summary of the normalisation rules applied through the pipeline:

| Rule | Where | What |
|------|-------|------|
| Refdes prefix uppercase | `find_refdes` | `u175` → `U175` |
| Refdes max 4 digits | `find_refdes` regex | `(?!\d)` after digit run |
| Chip name case-sensitive | `find_custom_chips` | `Paula` ≠ `paula` |
| Model `_` not a word-boundary | `MODEL_PATTERNS` lookarounds | so `A4000CR_Rd_*.pdf` matches |
| WordPress `?p=N` vs `?page_id=N` dedup | `run_hertell` pass 2 | keep one per post_id |
| VTT rolling-text dedup | `run_youtube` | strip prefix overlap between cues |
| Non-Amiga video drop | `run_youtube` | match `AMIGA_KEYWORDS_RE` |
| Source label CASE | `api/server.py:SOURCE_LABELS` | URL substring → friendly label |
| Refdes hallucination drop | `advise.advise` | drop LLM-suggested refdes not in `schematic_refdes` |
| chip → refdes nearest-`U…` | `chip_refdes_map.scan_pdf` | ≤80 PDF-point distance |
| KiCad multi-PCB collapse | `board_positions.main` | keep PCB with most refdes |

## Mechanical vs LLM-derived

The project's explicit posture (see `memory/feedback_mechanical_extraction.md`):

> Prefer mechanical/code-based extraction over LLM token spend wherever
> possible.

The pipeline applies this rigorously:

- **Mechanical** (no LLM): refdes / chip / model regex, PDF text + xy
  extraction (pdfplumber), chip → refdes nearest-neighbour, KiCad
  position + sheet scans, embedding generation (Ollama embeds are local
  + free), FTS5 indexing.
- **LLM**: only `advise()` calls the chat model — to reason from a
  symptom description to a diagnostic plan grounded in the mechanical
  ground truth.

When a feature in `roadmap.md` could be done either way, mechanical
wins. The BOM index is a mechanical KiCad scan. The net graph is a
mechanical KiCad scan. The feedback loop captures user signal but
doesn't ask an LLM to interpret it. The activity digest is SQL
aggregation, not LLM summarisation.
