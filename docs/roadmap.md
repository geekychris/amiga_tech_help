# Roadmap

Nine features planned. Each entry below is a design sketch — schema +
API + UI + test strategy. Detailed enough to implement without further
design decisions.

Priority order, lightest-to-heaviest:

1. [BOM index](#feature-1--bom-index)  — mechanical
2. [Refdes reverse lookup panel](#feature-2--refdes-reverse-lookup-panel) — UI only
3. [Feedback loop](#feature-3--feedback-loop-on-ask-ai) — DB + UI + LLM-log link
4. [KiCad net graph](#feature-4--kicad-net-graph-for-advise) — mechanical
5. [Re-crawl + new sources](#feature-5--re-crawl-and-new-sources)  — ops
6. [sqlite-vec semantic store](#feature-6--sqlite-vec-semantic-store) — perf
7. [Mobile-friendly viewer](#feature-7--mobile-friendly-board-viewer) — CSS
8. [Per-refdes notes promotion](#feature-8--per-refdes-notes-promotion) — schema migration
9. [Recent activity admin digest](#feature-9--recent-activity-admin-digest) — SQL

---

## Feature 1 — BOM index

**Motivation.** When a user clicks a refdes in any viewer, the jump-menu
currently knows *where* it is (board / sheet / PDF page) but not *what
it is*. Answering "what's C901?" today requires either reading the
KiCad schematic or asking the LLM. Both are wasteful for a question
where the schematic itself is the ground truth.

The BOM index extracts `(refdes, value, footprint)` from KiCad sources
and surfaces it in the jump-menu without an LLM call.

### Schema

New `extract/bom.py` walks every `.kicad_sch` (and falls back to
`.kicad_pcb` `(footprint ...)` blocks when the schematic has no value
property) and writes `processed/bom.json`:

```json
{
  "ramixx500": {
    "C901":  { "value": "100nF", "footprint": "C_0805", "sheet": "audio" },
    "U175":  { "value": "MC68000FN16", "footprint": "PLCC68", "sheet": "cpu" },
    ...
  },
  "reamiga-3000": { ... },
  ...
}
```

KiCad 6+ has `(property "Reference" "C901" ...)` + `(property "Value"
"100nF" ...)` + `(property "Footprint" "..." ...)` blocks per symbol.
KiCad 5 puts these as positional fields in the `(comp ...)` block. The
parser handles both.

### API

```
GET /api/bom/{board_dir}
GET /api/bom/{board_dir}/{refdes}
```

Both return the JSON above. The single-refdes variant is what the
jump-menu calls.

### UI

In `viewer/jump-menu.js`, the refdes popup gains a "Value" line:

```
U175  on  ramixx500
  value:   MC68000FN16
  footprint: PLCC68
  sheet:   cpu

  [pan in current view]
  [open KiCanvas]
  [open NetScope]
  ...
```

In search cards and advise() citation cards, the refdes pill grows a
hover tooltip showing `value` from the active model's BOM (when one is
in scope).

### Test strategy

`tests/test_bom.py`:

- `test_parses_kicad6_property_block` — fixture .kicad_sch with one
  symbol carrying Reference + Value + Footprint properties.
- `test_parses_kicad5_legacy_comp` — fixture .sch in v5 format.
- `test_fallback_to_pcb_footprint` — schematic missing values,
  PCB has them.
- `test_api_returns_404_for_unknown_board`.
- `test_api_returns_404_for_unknown_refdes`.

### Estimated effort

Backend + tests: ~1 day. UI: ~0.5 day.

---

## Feature 2 — Refdes reverse lookup panel

**Motivation.** Click `U175` in any board viewer → side panel lists
every section that mentions U175, ordered by relevance. Closes the
"corpus → board" loop with its "board → corpus" inverse.

The data already exists (`section_refdes`), only the UI wiring is
missing.

### API

Check if `/api/refdes/{refdes}` already returns sections — if not, add:

```
GET /api/refdes/{refdes}/sections?board=<board_dir>&model=<code>&limit=20
```

Returns:

```json
{
  "refdes": "U175",
  "model_scope": "A4000",
  "count": 47,
  "sections": [
    { "id": 12, "title": "...", "heading": "...", "source": "hertell",
      "source_url": "...", "snippet": "...U175 buffers the IDE data bus...",
      "score": 14 },
    ...
  ]
}
```

`score` is total cnt for the refdes in that section — same metric
`/api/filter` uses today.

### UI

`board.html`, `board-netscope.html`, `board-svg.html` already wire
refdes clicks to the jump-menu. Add a new action `"see N sections that
mention this"` that opens a side panel rather than navigating away.
The panel is a slim version of the search results card list.

If the panel is already open, clicking another refdes refreshes it
in-place.

### Test strategy

`tests/test_refdes_lookup.py`:

- `test_returns_sections_sorted_by_cnt`.
- `test_filters_by_board_implies_model` — board scope translates to
  model scope.
- `test_includes_source_label`.
- `test_limit_param`.
- `test_unknown_refdes_returns_empty_list_not_404`.

### Estimated effort

Backend + tests: ~0.5 day. UI: ~1 day.

---

## Feature 3 — Feedback loop on Ask AI

**Motivation.** advise() suggests N checks. The user picks one, tries
it, and either it fixed the problem or it didn't. Today that signal is
lost. We want to capture "this fixed it" so over time we can:

- show "X% of users found this check helpful" next to each suggestion;
- bubble up genuinely-good citations;
- (longer-term) train a re-ranker.

### Schema

New table:

```sql
CREATE TABLE advise_feedback (
  id          INTEGER PRIMARY KEY,
  ts          INTEGER NOT NULL,
  llm_log_id  INTEGER NOT NULL REFERENCES llm_log(id),
  check_idx   INTEGER NOT NULL,    -- 0-based index into the checks array
  vote        TEXT NOT NULL,       -- 'up' | 'down' | 'fixed'
  comment     TEXT,
  user_id     INTEGER,
  ip          TEXT
);
CREATE INDEX idx_feedback_llm  ON advise_feedback(llm_log_id);
CREATE INDEX idx_feedback_user ON advise_feedback(user_id, ts DESC);
```

`fixed` is a stronger signal than `up` — "I tried this and it
worked". The UI treats them differently.

### API

```
POST /api/advise/feedback
{
  "llm_log_id": 123,
  "check_idx":  2,
  "vote":       "fixed",
  "comment":    "yep, R203 was open"
}
```

Response: `{ "ok": true, "id": 456 }`.

```
GET /api/admin/feedback?since_hours=24
```

Aggregates: top-voted checks, top "fixed" sections, recent comments.

### UI

In `viewer/ask-tab.js`, each check card gains a footer:

```
🔧 Replace R203 (47Ω)
   why: …
   [👍 helpful]  [👎 not helpful]  [✅ this fixed it]
```

Voting fires a `POST /api/advise/feedback`. On success, the buttons
collapse into a "thanks — recorded" line.

In `viewer/admin.html`, add a "Feedback" tab. The LLM-log detail page
also surfaces the feedback rows for that call.

### Test strategy

`tests/test_feedback.py`:

- `test_schema_created`.
- `test_post_vote_increments_count`.
- `test_post_fixed_distinct_from_up`.
- `test_admin_aggregation`.
- `test_anonymous_vote_allowed_records_ip` (allow anonymous feedback —
  we want signal even from logged-out users).
- `test_duplicate_vote_per_user_check_replaces_previous` — same user
  voting twice updates rather than inserts.

### Estimated effort

Backend + tests: ~1 day. UI: ~1 day.

---

## Feature 4 — KiCad net graph for advise()

**Motivation.** advise() today knows refdes, chip, model, and corpus
sections. It doesn't know what's *connected* to what. So when the user
asks "Paula isn't outputting audio" it can suggest checking C443 (cap
on Paula's audio path) only if a corpus section mentions both. With
the net graph, advise() can answer structurally:

> Paula pins 1-2 are the LEFT_AUDIO net. That net connects to C443,
> R207, then J3 pin 5. Check those in path order.

### Schema

New `extract/kicad_nets.py` parses `.kicad_sch` `(net N "name")` blocks
and the per-symbol `(pin "name" ...)` references. Output
`processed/nets.json`:

```json
{
  "reamiga-3000": {
    "nets": {
      "LEFT_AUDIO":  [
        { "refdes": "U400", "pin": "1",  "sheet": "cpu" },
        { "refdes": "C443", "pin": "1",  "sheet": "audio" },
        { "refdes": "R207", "pin": "2",  "sheet": "audio" },
        { "refdes": "J3",   "pin": "5",  "sheet": "io" }
      ],
      ...
    },
    "by_refdes": {
      "U400": [
        { "pin": "1", "net": "LEFT_AUDIO" },
        { "pin": "2", "net": "GND" },
        ...
      ],
      ...
    }
  }
}
```

### API

```
GET /api/net/{board_dir}/{net_name}
GET /api/connected/{board_dir}/{refdes}
GET /api/connected/{board_dir}/{refdes}/pin/{pin}
```

### advise() integration

In `api/advise.py:_build_user_prompt`, when the query mentions a refdes
or chip on a known model, look up its `by_refdes` block and include
the top 3 nets it touches:

```
Connected nets for U400 (Paula) on A3000:
  pin 1 (LEFT_AUDIO):  U400→C443→R207→J3 pin 5
  pin 2 (GND):         power plane
  pin 3 (CLK14):       U400→Y1 pin 3
```

The LLM now has the actual signal-path context to reason about
audio-fault paths.

### UI

`board.html` already lights up nets on the NetScope viewer (`net
tracer` button). Extend that to the KiCanvas viewer using the new
graph: click a pin, highlight every other refdes/pin on the same net.

### Test strategy

`tests/test_kicad_nets.py`:

- `test_parses_named_net`.
- `test_parses_unnamed_net_with_n_prefix`.
- `test_by_refdes_inverted_index`.
- `test_pin_resolution_falls_back_to_symbol_property`.
- `test_advise_prompt_includes_net_context_when_refdes_in_query`.

### Estimated effort

Parser + tests: ~2 days. advise() integration: ~0.5 day. UI: ~1 day.

---

## Feature 5 — Re-crawl and new sources

**Motivation.** Current Hertell count is 78 sections — that's a
fraction of his actual content. EAB is 133 — same story. We've
under-crawled. Plus new sources: amiga.org, generationamiga.com.

### Re-crawl

1. Bump `EAB_THREADS_PER_FORUM` to 100, `EAB_MAX_INDEX_PAGES` to 5,
   re-run on mp2. Expect ~500-1000 new sections.
2. Re-run Hertell mirror; the WordPress site adds posts occasionally.
3. Re-run YouTube on `@ChrisEdwardsRestoration`; cheap incremental.

No code changes required. Document in `crawlers.md` that these are
periodic ops, not one-shots.

### amiga.org

The amiga.org forums use phpBB or similar. Crawler outline:

1. Write `crawl/amiga_org.py` — vanilla `urllib` (no JS gate, no
   wget — explicit per-thread crawl with polite delay).
2. Subforums of interest: "Classic Repair" (or whichever current name).
3. Output `raw/amiga_org/<DATE>/threads/<id>/page-<N>.html`.
4. Extractor `extract/run_amiga_org.py` parses the post markup.
5. Register `SOURCE_LABELS` entry: `("amigaorg", "%amiga.org%")`.
6. Add `feature.amigaorg_corpus` flag.

### Test strategy

`tests/test_amiga_org_crawler.py`:

- `test_extracts_thread_id_from_url`.
- `test_parses_post_markup_into_sections`.
- `test_strips_signature_blocks`.
- `test_skips_already_downloaded_files`.

### Estimated effort

Re-crawl: trivial. amiga.org crawler: ~1 day (parser + tests).

---

## Feature 6 — sqlite-vec semantic store

**Motivation.** `/api/semantic` does a full Python cosine loop over
every section embedding. At 10 k sections it's ~50 ms. At 50 k it'll be
sluggish. sqlite-vec is a SQLite extension that adds vector data types
and ANN queries (cosine + L2). Drop-in replacement: same SQLite, no
new operational dependency.

### Migration

`extract/embed.py` keeps writing to `section_embeddings`. New
`extract/build_vec_index.py` reads that table and writes a sqlite-vec
virtual table:

```sql
CREATE VIRTUAL TABLE section_vec USING vec0(
  section_id INTEGER PRIMARY KEY,
  embedding  FLOAT[768]
);
INSERT INTO section_vec(section_id, embedding)
SELECT section_id, vec FROM section_embeddings;
```

`/api/semantic` switches to:

```sql
SELECT s.*, vec_distance_cosine(v.embedding, ?) AS distance
FROM section_vec v JOIN sections s ON s.id = v.section_id
ORDER BY distance LIMIT ?
```

Fallback: if `sqlite-vec` isn't loadable on the host, the API falls
back to the current Python loop. Logged once at boot.

### Test strategy

`tests/test_vec_search.py`:

- `test_skip_if_no_vec_extension` — guard skip when extension missing.
- `test_vec_returns_same_top_k_as_python_loop` — equivalence on a
  fixture corpus.
- `test_vec_handles_zero_norm_gracefully`.

Plus a benchmark not run by default: `pytest -m bench` shows the
before/after ms.

### Estimated effort

Migration + tests: ~1 day. Operational verification on mp2: ~0.5 day.

---

## Feature 7 — Mobile-friendly board viewer

**Motivation.** BoingTrace's natural habitat is the workbench. Phone in
one hand while soldering. Today's `board.html` uses a 1fr / 420px grid
that breaks at iPhone width.

### Changes

`board.html`, `board-netscope.html`, `pdf-jump.html`:

- Use CSS Grid with `@media (max-width: 720px)` to collapse the
  sidebar into a bottom sheet.
- Touch-friendly controls: at least 44px tap targets.
- Pinch-zoom on the canvas viewers via Pointer Events.
- Sticky bottom bar for "search" / "Ask AI" toggles.

A PWA manifest + a service worker that caches the static assets so the
viewer works offline (assuming the user has the corpus in their
session storage from a prior load).

### Test strategy

`tests/test_viewer_mobile.py`:

- HTML linting that key responsive breakpoints exist.
- Headless browser test (playwright in a 375x812 viewport) that
  `board.html` doesn't horizontal-scroll.
- Same for `board-netscope.html`.

CSS is hard to unit-test rigorously; the goal is "smoke tests catch the
common breakage".

### Estimated effort

CSS overhaul: ~2 days. PWA: ~1 day. Tests: ~0.5 day.

---

## Feature 8 — Per-refdes notes promotion

**Motivation.** `annotations` already supports `(board, refdes)` notes,
but they're not shown in:

- the jump-menu (when clicking a refdes anywhere)
- the search results (when a section mentions a refdes that has notes)
- the advise() prompt (so the LLM doesn't know about community
  wisdom)

Promote them.

### Schema

Existing `annotations` table is fine. No migration needed.

### API

```
GET /api/annotations?board=<dir>&refdes=<rd>
```

(already exists)

New:

```
GET /api/refdes/{refdes}/notes?model=<code>
```

Cross-board lookup — "show me every note anyone has written about U175
on any A4000-class board". Used by the jump-menu.

### UI

`viewer/jump-menu.js` — when opening for a refdes, fetch
`/api/refdes/{rd}/notes` alongside the existing cross-source lookup.
Show a "Community notes (N)" section in the popup with the most recent
3.

`viewer/ask-tab.js` — when advise() returns a check with a refdes,
fetch notes for that `(model, refdes)` and inline them under the
"why".

### advise() integration

In `api/advise.py:hybrid_retrieve`, after gathering sections, also
gather notes for refdes mentioned in the top sections + the query.
Append them to the prompt as a separate "Community notes" block.

### Test strategy

`tests/test_refdes_notes.py`:

- `test_notes_lookup_returns_notes_for_refdes`.
- `test_notes_lookup_scopes_to_model_when_provided`.
- `test_advise_prompt_includes_notes_when_present`.
- `test_no_notes_field_omitted_from_prompt`.

### Estimated effort

API + tests: ~1 day. UI: ~1 day. advise() integration: ~0.5 day.

---

## Feature 9 — Recent activity admin digest

**Motivation.** As more people use BoingTrace, the admin wants to know:
"What did people search for this week? Which advise() calls failed?
Which boards got the most clicks?" Today this lives only in raw
audit_log + llm_log.

### API

```
GET /api/admin/activity?since_hours=168
```

Returns:

```json
{
  "since_hours": 168,
  "summary": {
    "requests": 1240,
    "unique_users": 18,
    "advise_calls": 67,
    "advise_errors": 3
  },
  "top_queries": [
    { "query": "amiga 4000 yellow screen", "n": 12 },
    ...
  ],
  "top_users": [
    { "username": "chris", "requests": 412, "advise_calls": 22 },
    ...
  ],
  "top_refdes_clicked": [
    { "refdes": "U175", "n": 31 },
    ...
  ],
  "top_sections_cited": [
    { "section_id": 12, "title": "...", "advise_citations": 8 },
    ...
  ],
  "top_models_scoped": [
    { "model": "A4000", "n": 28 },
    ...
  ]
}
```

The "top_refdes_clicked" comes from audit_log paths that match
`/api/refdes/{value}`; we extract the refdes from the path. The
"top_sections_cited" comes from llm_log.retrieved_section_ids — parse
the JSON arrays and group.

### UI

`viewer/admin.html` — new "Activity" tab. Same table shape as the
existing tabs (LLM log, audit). Top-N tables with click-through into
the relevant detail.

### Test strategy

`tests/test_activity_digest.py`:

- `test_summary_counts_match_audit_log`.
- `test_top_queries_strips_user_prefix` (we don't want to leak query
  text from other users in shared environments — admin gets full
  access).
- `test_top_refdes_extracts_from_path`.
- `test_advise_errors_counted_separately`.
- `test_empty_window_returns_empty_arrays`.

### Estimated effort

SQL + endpoint: ~1 day. UI: ~0.5 day. Tests: ~0.5 day.

---

## Cross-cutting test infrastructure

A few things needed to make the per-feature tests run cleanly:

- `tests/conftest.py` — fixtures for a temp SQLite, a temp `processed/`
  dir, a mock Ollama endpoint, a logged-in admin client.
- `tests/fixtures/` — small KiCad files for parser tests, a couple of
  Hertell HTML fixtures, a one-minute VTT fixture.
- `pyproject.toml` (or `pytest.ini`) — `pytest -m "not bench"` default;
  `pytest -m bench` for performance tests.
- GitHub Actions / local `make test` — run on every push, against the
  fixtures (not the real corpus).

Existing `tests/test_advise.py` is the model.

## Sequencing rationale

The features are sequenced from least to most disruptive:

1. **BOM index** — pure mechanical, no schema change, no LLM change.
2. **Refdes reverse lookup** — pure UI/data, data already exists.
3. **Feedback loop** — adds one table, mostly UI.
4. **Net graph** — adds one JSON file + LLM prompt change. Big UX win.
5. **Re-crawl** — operational, no code.
6. **sqlite-vec** — opt-in, falls back to current behaviour.
7. **Mobile** — CSS only, falls back cleanly on desktop.
8. **Notes promotion** — touches advise(), but small.
9. **Activity digest** — SQL only.

This order keeps the operational surface stable while delivering the
biggest UX wins (1, 2, 4) early. The performance and mobile work
(6, 7) can happen any time without breaking anything.
