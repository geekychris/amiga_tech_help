# Crawlers

Six crawlers feed `raw/`. Each writes into a **dated subdirectory** so
re-runs land side-by-side and you can diff or roll back. The most
recent dated dir is what the extractors pick up by default.

```
raw/
├── hertell/<DATE>/wordpress.hertell.nu/...
├── eab/<DATE>/{index.jsonl,threads/<id>/page-<N>.html}
├── youtube/<channel-slug>/<DATE>/{index.jsonl,subs/<vid>.en.vtt}
├── amigawiki/<DATE>/{schematics_index.html,pdfs/*.pdf}
└── netscope/<DATE>/{index.json,boards/<id>/{board.json,parts.json,layers/*}}
```

Most crawlers are bash + wget/curl; the two that need JS execution
(EAB's Anubis challenge) or yt-dlp orchestration (YouTube) are Python.
None of them write into `processed/` — that's the extractor stage's
job.

## Hertell wordpress — `crawl/mirror_hertell.sh`

`wget --mirror` of `https://wordpress.hertell.nu`.

- **Output:** `raw/hertell/<DATE>/wordpress.hertell.nu/`
- **Politeness:** `--wait=0.5 --random-wait` (0.25–0.75 s jitter).
- **UA:** `amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)`
- **Rejects:** wp-login, wp-admin, replytocom, share queries.
- **Idempotency:** Each daily run goes into its own dated dir. Running
  twice on the same day overwrites in place. To re-extract without
  re-crawling, point `extract.run_hertell` at an existing dated dir:
  ```
  python -m extract.run_hertell raw/hertell/2026-06-11
  ```
- **Cost:** ~78 sections in the current mirror, ~10 MB.

When to re-run: weekly is plenty — Hertell posts maybe once a quarter.

## EAB — `crawl/eab_playwright.py`

Playwright-driven Chromium against `https://eab.abime.net`.

- **Output:**
  - `raw/eab/<DATE>/index.jsonl` (one row per thread)
  - `raw/eab/<DATE>/threads/<thread_id>/page-<N>.html`
- **Subforums** crawled (see `HARDWARE_SUBFORUMS` in the script):
  Support / Hardware (`f=34`), Classic Hardware Issues (`f=50`),
  Hardware projects / showroom (`f=16`), Amiga Scene (`f=13`).
- **Politeness:** `NAV_DELAY_S=2.0` default between fetches. EAB's
  maintainer asked for slow crawls.
- **Anubis:** the first fetch hits the JS-PoW interstitial. We wait
  up to 30 s for a vBulletin-shaped element to appear, then assume
  the cookie is set and continue.
- **Env knobs:**
  | Var | Default | Purpose |
  |-----|---------|---------|
  | `EAB_THREADS_PER_FORUM` | 30 | how many threads per subforum to capture |
  | `EAB_MAX_INDEX_PAGES` | 1 | how many index pages per subforum |
  | `EAB_MAX_PAGES_PER_THREAD` | 20 | pagination cap per thread |
  | `EAB_NAV_DELAY_S` | 2.0 | polite delay |
  | `EAB_OUTPUT_DATE` | today | override the dated dir |
- **Idempotency:** the script skips threads whose HTML files already
  exist for the current dated dir. To force a refresh, delete the dir
  first.
- **Opt-in:** `SKIP_EAB=1` is the default in `scripts/install.sh`.
  Set `SKIP_EAB=0` to enable.

When to re-run: monthly — EAB is active. Increase
`EAB_THREADS_PER_FORUM` and `EAB_MAX_INDEX_PAGES` for a deeper crawl.

## YouTube — `crawl/youtube_channel.py`

`yt-dlp` wrapper. Two phases per channel:

1. **List videos** — `yt-dlp --skip-download --flat-playlist`, one cheap
   API hit.
2. **Per video** — fetch metadata + write VTT auto-captions to disk.
   Skips videos whose VTT already exists at the same size.

- **Output:**
  - `raw/youtube/<channel-slug>/<DATE>/index.jsonl`
  - `raw/youtube/<channel-slug>/<DATE>/subs/<video_id>.en.vtt`
- **Politeness:** `YT_DELAY_S=1.5` default between videos.
- **Env knobs:**
  | Var | Default | Purpose |
  |-----|---------|---------|
  | `YT_DLP_BIN` | `$PATH` | path override |
  | `YT_DELAY_S` | 1.5 | inter-video sleep |
  | `YT_MAX_VIDEOS` | 0 (no cap) | crawl ceiling |
  | `YT_OUTPUT_DATE` | today | override the dated dir |
- **Channel-slug:** by default `<channel-handle-minus-@>`. Override
  with `--channel-slug=cer`.
- **Filtering:** the crawler downloads everything; the **extractor**
  (`run_youtube`) applies `AMIGA_KEYWORDS_RE` to drop non-Amiga videos.
- **Opt-in:** `SKIP_YOUTUBE=1` is the default in `scripts/install.sh`.
  Set `SKIP_YOUTUBE=0` and `YT_CHANNELS="@ChrisEdwardsRestoration @other"`.

When to re-run: weekly if you're tracking an active repair channel; the
existing-VTT skip makes incremental crawls cheap.

## AmigaWiki schematics — `crawl/mirror_amigawiki_schematics.sh`

`curl` the schematics index, regex out PDF hrefs, fetch each PDF
politely.

- **Output:**
  - `raw/amigawiki/<DATE>/schematics_index.html`
  - `raw/amigawiki/<DATE>/pdfs/<model>_<rev>.pdf`
- **Politeness:** serial `curl`, 1 s sleep between PDFs.
- **Idempotency:** writes overwrite in place within a dated dir.

Why not wget recursion? AmigaWiki is DokuWiki — every link is a
query-string URL (`/doku.php?id=...`). wget's recursion against
query-string URLs produces a mess. Pulling the index once and explicitly
fetching each PDF is simpler and cheaper.

When to re-run: yearly — schematics rarely change. Re-run if AmigaWiki
adds a new model PDF.

## NetScope amigapcb — `crawl/mirror_netscope.sh`

Mirrors the amigapcb.org dataset that NetScope (`pcb.amiga.technology`)
serves as plain JSON.

- **Output:**
  - `raw/netscope/<DATE>/index.json` — board manifest
  - `raw/netscope/<DATE>/boards/<id>/board.json`
  - `raw/netscope/<DATE>/boards/<id>/parts.json` — refdes + pins + nets
  - `raw/netscope/<DATE>/boards/<id>/layers/{TOP,BOT,SST,SMT,SMB,DRL}.json`
- **Politeness:** serial, `SLEEP=0.2` between requests.
- **Idempotency:** skips any file that already exists at the same
  Content-Length (cheap freshness check).
- **Symlink:** `raw/netscope/latest` is a symlink to the most recent
  dated dir so the viewer doesn't need to know the date.

When to re-run: yearly — amigapcb doesn't add new boards often.

## Adding a new crawler — template

The contract is simple:

1. Write into `raw/<source>/<DATE>/...`.
2. Be polite — at least a 0.5 s inter-request delay, identify yourself
   via UA, respect robots.txt.
3. Be idempotent — running twice in the same dated dir should do nothing
   the second time.
4. Add a sibling `extract/run_<source>.py` that walks the latest dated
   dir and writes `processed/<source>/posts.jsonl` with the standard
   `Page`/`Section` schema (see `extract/wp_parse.py:Page` for the
   shape).
5. Add a `SOURCE_LABELS` entry in `api/server.py` so the source pill
   colour-codes correctly.
6. Wire it into `scripts/install.sh` with a `SKIP_<SOURCE>` env knob.
7. Add a feature flag in `api/auth.py:KNOWN_FLAGS` if the source should
   be admin-gatable.

### Minimum skeleton

```python
# crawl/example.py
"""Crawl example.com forum threads into raw/example/<DATE>/..."""
from __future__ import annotations
import datetime, json, os, sys, time
from pathlib import Path
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
DELAY_S = float(os.environ.get("EXAMPLE_DELAY_S", "1.0"))
UA = "amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)"

def date_today() -> str:
    return os.environ.get("EXAMPLE_OUTPUT_DATE") or datetime.date.today().isoformat()

def fetch(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 0:
        return False  # idempotency
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        dest.write_bytes(r.read())
    time.sleep(DELAY_S)
    return True

def main() -> int:
    dest_root = ROOT / "raw" / "example" / date_today()
    dest_root.mkdir(parents=True, exist_ok=True)
    # ... your crawl loop ...
    print(f"wrote into {dest_root}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
```

### Minimum extractor

```python
# extract/run_example.py
"""Walk the latest raw/example/<DATE>/... mirror; write posts.jsonl."""
import json
from pathlib import Path
from .refdes import find_refdes, find_custom_chips, find_models

ROOT = Path(__file__).resolve().parent.parent

def latest(base: Path) -> Path:
    dated = sorted(d for d in base.iterdir() if d.is_dir() and d.name[:4].isdigit())
    return dated[-1]

def main() -> int:
    src = latest(ROOT / "raw" / "example")
    out = ROOT / "processed" / "example" / "posts.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as fp:
        for thread_html in src.rglob("*.html"):
            page = build_page_from(thread_html)   # YOUR PARSER
            fp.write(json.dumps(page) + "\n")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
```

The `page` dict must have at least `source_url`, `title`, `sections:
[{heading, text, refdes, custom_chips, models}, ...]`. See
`extract/wp_parse.py` for the canonical shape.

Once both files exist:

```bash
# add to api.db.build invocation in api/db.py (the jsonl_paths dict)
# add SKIP_EXAMPLE knob to scripts/install.sh
# add SOURCE_LABELS entry in api/server.py
# add feature flag in api/auth.py KNOWN_FLAGS if gating is desired
```

Re-run the install script — the new corpus shows up in the search and
advise() with a fresh source pill.

## Operations

### Disk usage

A full crawl as of 2026-06:

| Source | Approx size |
|--------|-------------|
| Hertell | ~10 MB |
| EAB (default depth) | ~50 MB |
| YouTube (one channel) | ~150 MB |
| AmigaWiki | ~30 MB |
| NetScope | ~212 MB |

### Verifying a crawl

After running a crawler, check:

```bash
ls -la raw/<source>/$(date -u +%Y-%m-%d) | head -20
du -sh raw/<source>/$(date -u +%Y-%m-%d)
```

The corresponding extractor should produce a JSONL file in
`processed/<source>/`. Sanity-check the count:

```bash
wc -l processed/<source>/posts.jsonl
head -1 processed/<source>/posts.jsonl | python3 -m json.tool | head -30
```

Then rebuild the DB and search for content:

```bash
python3 -m api.db
sqlite3 processed/knowledge.sqlite "SELECT source_url, title, char_count FROM sections WHERE source_url LIKE '%<host>%' LIMIT 5"
```
