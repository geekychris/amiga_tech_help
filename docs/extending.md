# Extending

Cookbook for the common extension tasks. Each recipe is end-to-end —
files to touch, commands to run, how to verify.

## Add a new KiCad board

You found another open-source Amiga PCB project on GitHub. Add it to
the board catalog.

1. **Add the repo URL** to `scripts/setup_kicad.sh` `REPOS` list:
   ```bash
   REPOS=(
     ...
     "my-board|https://github.com/somebody/MyAmigaBoard.git"
   )
   ```
2. **Register board metadata** in `kicad/_inventory.py` `BOARD_META`:
   ```python
   "my-board": {
     "model":  "A500",
     "label":  "My Amiga 500 Recreation",
     "origin": "somebody (recreation)",
   },
   ```
3. **Add an index card** in `viewer/index.html` linking to the main
   PCB. Look at how `a4091-a4092` does it — main PCB / schematic / SVG
   fallback links.
4. **Clone the repo** locally:
   ```bash
   cd kicad && git clone --depth=1 https://github.com/.../MyAmigaBoard.git my-board
   cd ..
   ```
5. **Rebuild the indexes**:
   ```bash
   python3 kicad/_inventory.py            # tags KiCad version + renderer
   python3 -m extract.board_positions     # XY index of refdes
   python3 -m extract.kicad_sheets        # schematic sheets per refdes/chip
   python3 kicad/_build_svg_cache.py      # SVG fallback (needs kicad-cli)
   ```
6. **Smoke-test**:
   ```bash
   curl -s 'http://127.0.0.1:8765/api/boards' | jq '.boards[] | select(.dir=="my-board")'
   curl -s 'http://127.0.0.1:8765/api/board-positions/my-board' | jq '.viewbox, (.refdes | keys | length)'
   ```

If the board has multiple PCBs, `extract.board_positions` picks the one
with the most refdes as the canonical one (see
`extract/board_positions.py:main`). Daughterboards still render
correctly in KiCanvas; they just lose the refdes jump-to-position
helper.

### Deploying to mp2

```bash
rsync -av --no-perms --no-owner --no-group \
  kicad/_inventory.py extract/board_positions.py extract/kicad_sheets.py scripts/setup_kicad.sh viewer/index.html \
  mp2.hitorro.com:~/amiga_knowledge/ --relative

ssh mp2.hitorro.com 'DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONFIG=$HOME/.docker-amiga docker compose build web && \
  DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONFIG=$HOME/.docker-amiga docker exec amiga-knowledge bash -c "
    cd /app/kicad && git clone --depth=1 https://github.com/.../MyAmigaBoard.git my-board
    python3 /app/kicad/_inventory.py
    python3 -m extract.board_positions
    python3 -m extract.kicad_sheets
    python3 /app/kicad/_build_svg_cache.py
  " && \
  DOCKER_HOST=unix:///var/run/docker.sock DOCKER_CONFIG=$HOME/.docker-amiga docker compose up -d web'
```

The bind-mounted `/home/chris/amiga-data/kicad` is owned by root from
the container's perspective — `docker exec` (which runs as root in
the container) is what writes to it.

## Add a chip alias

Your corpus mentions "Big Agnes" but the extractor doesn't tag it.

1. Edit `extract/refdes.py:CUSTOM_CHIPS` — add `"Big Agnes"` (the regex
   is rebuilt at import).
2. Edit `extract/chip_refdes_map.py:CHIP_NAMES_BY_LEN` — same string,
   so the chip → refdes mapper learns it. Order matters: longest
   first (compound names before their substrings).
3. Re-run extraction:
   ```bash
   python3 -m extract.run_hertell        # and any other source you crawl
   python3 -m extract.chip_refdes_map    # rebuild chip → refdes map
   python3 -m api.db                     # rebuild SQLite (re-loads JSONL)
   python3 -m extract.embed              # re-embed (chip name affects embedding)
   ```

Verify:

```bash
sqlite3 processed/knowledge.sqlite \
  "SELECT chip, COUNT(*) FROM section_chips WHERE chip='Big Agnes' GROUP BY chip"
```

## Add a new Amiga model code

You want `A500II` (hypothetical) added to the model inference.

1. `extract/refdes.py:MODEL_PATTERNS` — add an entry near A500. More
   specific patterns first.
   ```python
   (_model(r"A500II|Amiga\s*500\s*II"), "A500II"),
   ```
2. `api/advise.py:KNOWN_MODEL_PATTERNS` — same. (Two lists exist because
   one is shared with the parsers, one is used inside advise() with
   slightly different boundary rules.)
3. Re-extract corpus so existing sections get tagged:
   ```bash
   python3 -m extract.run_hertell
   python3 -m extract.run_eab       # if applicable
   python3 -m extract.run_youtube   # if applicable
   python3 -m api.db
   ```
4. PDF schematic for the model? Drop the PDF in
   `raw/amigawiki/<DATE>/pdfs/A500II_R1.pdf` and run:
   ```bash
   python3 -m extract.pdf_refdes
   python3 -m extract.pdf_refdes_pages
   python3 -m extract.pdf_refdes_xy
   python3 -m extract.chip_refdes_map
   ```

The model now participates in `infer_model`, model boost in
`hybrid_retrieve`, schematic refdes validation, and the filter facet.

## Add a new crawler

Full template in [crawlers.md](crawlers.md). Summary:

1. Write `crawl/<source>.py` (or `crawl/mirror_<source>.sh` if a wget
   mirror is enough). Output to `raw/<source>/<DATE>/`.
2. Write `extract/run_<source>.py` that walks the latest mirror and
   emits `processed/<source>/posts.jsonl` in the standard schema.
3. Add the JSONL path to `api.db.build`'s `jsonl_paths` dict (look at
   `scripts/install.sh` to see how each source is registered).
4. Add a `SOURCE_LABELS` entry in `api/server.py` so the facet pill
   colour-codes correctly.
5. Add a `SKIP_<SOURCE>` env knob to `scripts/install.sh`.
6. (Optional) Add a feature flag in `api/auth.py:KNOWN_FLAGS`
   (`feature.<source>_corpus`).

## Add a feature flag

You're shipping a feature that should be admin-toggleable.

1. Append to `api/auth.py:KNOWN_FLAGS`:
   ```python
   ("feature.my_thing", "Enable My Thing in the viewer"),
   ```
2. On boot, `auth.ensure_schema()` runs `INSERT OR IGNORE` for every
   `KNOWN_FLAGS` entry, so the row gets created automatically on the
   next server start.
3. In the viewer JS, gate the UI:
   ```js
   const flags = await (await fetch('/api/flags')).json();
   if (flags.flags.find(f => f.name === 'feature.my_thing' && f.enabled)) {
     // mount the thing
   }
   ```
4. In the server, gate the endpoint:
   ```python
   if not auth_mod.flag_enabled('feature.my_thing'):
     raise HTTPException(403, "feature disabled")
   ```
5. Admin can toggle it at `/viewer/admin.html` → "Feature flags".

## Add an admin endpoint + UI tab

Pattern follows the LLM-log tab. Concrete steps:

1. **Server endpoint** in `api/server.py`:
   ```python
   @app.get("/api/admin/my-thing")
   def admin_my_thing(request: Request, limit: int = 50):
       require_admin(request)
       return {"items": ...}
   ```
2. **HTML tab** in `viewer/admin.html` — add a nav button, a hidden
   `<section id="tab-mything">` with table markup, and CSS.
3. **JS** — fetch the endpoint on tab activation, render the table.
   Follow the `refreshLlmLog` shape at the bottom of `admin.html`.

Route ordering tip: if you have both `/api/admin/my-thing/stats` and
`/api/admin/my-thing/{id}` style routes, declare `/stats` **before**
`/{id}` or FastAPI will route `stats` into the `{id: int}` handler and
422.

## Upgrade an old KiCad 5 board

KiCanvas only renders KiCad 6+ sexpr. If you cloned a KiCad 5 board:

```bash
bash scripts/upgrade_kicad_pcbs.sh kicad/<board>
python3 kicad/_inventory.py   # bumps the renderer tag
```

The upgrade script drives KiCad-bundled pcbnew to load + save as KiCad
8 (version `20241229`). Schematics aren't upgraded — KiCad 5 `.sch` is
kept as-is for the SVG renderer.

You need KiCad installed on the upgrade host. The Docker image has
KiCad 9; you can run the upgrade inside it:

```bash
docker compose exec web bash scripts/upgrade_kicad_pcbs.sh /app/kicad/<board>
```

## Add an annotation field

Annotations are `(board, refdes, body, author_name, ...)`. To add a
new column (e.g. `severity`):

1. `api/annotations.py` — schema is `CREATE TABLE IF NOT EXISTS`. For an
   in-place add, run an `ALTER TABLE` once:
   ```python
   conn.execute("ALTER TABLE annotations ADD COLUMN severity TEXT")
   ```
   Or, since SQLite drops are cheap and annotations are small,
   you can drop + rebuild in dev.
2. Add the field to `list_annotations` SELECT, the `insert_annotation`
   INSERT, and the `update_annotation` UPDATE.
3. Add the field to the viewer's `annotations.js` form.

## Reload a single source without rebuilding everything

`api.db.build(jsonl_paths)` accepts any subset of sources. To re-load
just YouTube without touching Hertell/EAB:

```python
from api import db
from pathlib import Path
ROOT = Path("/path/to/repo")
db.build({"youtube": ROOT / "processed/youtube/posts.jsonl"})
```

This drops only the rows for that `source_id` and re-inserts. The edge
tables, FTS5, and embeddings update automatically (FTS5 via the
content-rowid link; embeddings stay current for sections whose
section_id didn't change).

## Investigate a specific advise() call

Every advise() call writes a `llm_log` row. To dig into one:

```bash
sqlite3 processed/knowledge.sqlite "
SELECT id, ts, username, scope_model, query, response_summary, error
FROM llm_log
ORDER BY id DESC LIMIT 20"

# pick one, then:
sqlite3 processed/knowledge.sqlite "
SELECT user_prompt, response_full
FROM llm_log WHERE id = <N>"
```

Or open `/viewer/admin.html` → "LLM log" tab, click any row for the
full prompt + response + retrieved section ids.

## Common rebuilds — quick reference

| You changed | Re-run |
|------------|--------|
| `extract/refdes.py` (regex, chip list) | every `extract/run_*` + `api.db` + `extract.embed` |
| `extract/wp_parse.py` | `extract.run_hertell` + `api.db` + `extract.embed` |
| `kicad/_inventory.py:BOARD_META` | `kicad/_inventory.py` |
| `kicad/<board>/...kicad_pcb` | `extract.board_positions` + `kicad._build_svg_cache` |
| `kicad/<board>/...kicad_sch` | `extract.kicad_sheets` |
| `api/auth.py:KNOWN_FLAGS` | restart server (flags auto-insert on boot) |
| `api/server.py:SOURCE_LABELS` | restart server |
| any `crawl/*` | the matching `extract/run_*` + `api.db` + `extract.embed` |
| `extract/embed.py` (model change) | drop `section_embeddings` + `extract.embed` |
| viewer HTML/JS/CSS | hard-reload the browser (no build step) |

## Conventions

- Each crawler writes a dated subdirectory under `raw/<source>/`. The
  extractor reads the most recent date by default; pass a path to
  override.
- Each extractor emits a single `posts.jsonl` under
  `processed/<source>/`. `api.db.build` is the single entry point for
  SQLite loading.
- `processed/*.json` (board_positions, kicad_sheets,
  chip_to_refdes_by_model, pdf_refdes_xy) are flat JSON, rebuilt
  in-place. The API reads them on each request — no in-memory cache
  invalidation needed when you re-run an extractor.
- Auxiliary SQLite tables (`users`, `feature_flags`, `audit_log`,
  `llm_log`, `annotations`, `section_embeddings`) use
  `CREATE TABLE IF NOT EXISTS` and survive `api.db` rebuilds.
- Logging via `from api.logging_config import get_logger`. Don't print().
