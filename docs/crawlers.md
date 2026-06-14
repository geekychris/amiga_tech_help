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

## EAB — `crawl/eab/` (Scrapy + scrapy-playwright)

A Scrapy project, not a script. `scrapy crawl eab` runs the spider.

- **Output:**
  - `raw/eab/<DATE>/index.jsonl` (one row per thread)
  - `raw/eab/<DATE>/threads/<thread_id>/page-<N>.html`
  - `raw/eab/.jobdir/` (Scrapy state: scheduler queue + dupes-filter for
    cross-run resume)
- **Subforums** crawled (see `HARDWARE_SUBFORUMS` in
  `crawl/eab/spiders/eab_spider.py`):
  Support / Hardware (`f=34`), Classic Hardware Issues (`f=50`),
  Hardware projects / showroom (`f=16`), Amiga Scene (`f=13`).

### Anubis strategy

EAB is fronted by Anubis, a JS proof-of-work gate that issues a cookie
named `techaro.lol-anubis-auth` after the browser solves the challenge.
Plain HTTP clients receive the interstitial instead of content.

The hybrid in this spider:

1. **First request per subforum** routes through scrapy-playwright. Chromium
   solves Anubis, the cookie lands in the Scrapy cookie jar.
2. **Subsequent requests** are vanilla Scrapy HTTP downloads that reuse
   the cookie — ~30× faster than running Chromium for every fetch.
3. **`AnubisRecoveryMiddleware`** (in `crawl/eab/middlewares.py`)
   inspects every response body. If it looks like the Anubis interstitial
   (cookie expired, the gate rotates roughly every 30 min), the request
   is re-routed through Playwright to re-solve. The crawl carries on.

### Politeness & throttling

- `DOWNLOAD_DELAY = 2.0` (default) — matches the maintainer's request.
- `AUTOTHROTTLE_ENABLED = True` — Scrapy auto-tunes the delay up if EAB
  starts slowing down.
- `CONCURRENT_REQUESTS_PER_DOMAIN = 4` — modest parallelism, far below
  what would harm a vBulletin install.
- `RETRY_TIMES = 3` for 429/5xx/transient.
- `USER_AGENT` identifies us as `amiga_knowledge-crawler/0.1
  (chris@hitorro.com; personal research)`.

### Defaults — depth

| Var | Default | Purpose |
|-----|---------|---------|
| `EAB_THREADS_PER_FORUM` | **100** | up from 30 — `docs/02-crawl-sources.md` calls for ~1000+ threads |
| `EAB_MAX_INDEX_PAGES` | **5** | up from 1 |
| `EAB_MAX_PAGES_PER_THREAD` | 20 | unchanged |
| `EAB_DOWNLOAD_DELAY` | 2.0 | polite delay floor |
| `EAB_OUTPUT_DATE` | today | override the dated dir |
| `EAB_LOG_LEVEL` | INFO | DEBUG when triaging |

Upper bound at defaults: 4 subforums × 5 pages × 100 threads ≈ 2 000
threads × ~5 pages average = 10 000 page fetches. At 2 s delay + 4
concurrent that's ~30–45 minutes for a fresh full crawl. With JOBDIR
resume, subsequent runs only fetch threads not already on disk.

### Resume + idempotency

`JOBDIR=raw/eab/.jobdir/` persists the scheduler queue + dupes-filter
across runs. Two consequences:

- **Mid-crawl resume**: kill the process and re-run. Pending requests
  reload, completed ones don't re-fetch.
- **Cross-run dedup**: weekly re-crawls skip URLs that have already
  been downloaded into the JOBDIR's request-fingerprint store. To force
  a full re-crawl, delete `raw/eab/.jobdir/`.

Per-page HTML files also skip if `raw/eab/<DATE>/threads/<id>/page-<N>.html`
already exists at non-zero size.

### Opt-in

`SKIP_EAB=1` is still the default in `scripts/install.sh`. Set
`SKIP_EAB=0` to enable. EAB is also gated behind `feature.eab_corpus` so
the admin can hide it from the live UI without re-crawling.

### When to re-run

Monthly. EAB adds ~50–200 threads per month in hardware-relevant
forums. With JOBDIR dedupes, the incremental crawl is cheap.

### Deprecated script

`crawl/eab_playwright.deprecated.py` is the old single-process
Playwright script — left in the tree because the Anubis-recovery
detector in `crawl/eab/middlewares.py` was informed by it. Don't run
it; the Scrapy project is the canonical path.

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
