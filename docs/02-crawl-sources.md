# Crawl source status

Snapshot as of 2026-06-11. Updated when sources change reachability.

| Source | URL | Status | Tooling | Notes |
|---|---|---|---|---|
| John "Chucky" Hertell | wordpress.hertell.nu | ✅ mirrored | `crawl/mirror_hertell.sh` (wget) | 2.6 GB, 61 single-post pages, 78 sections extracted |
| AmigaWiki schematics | amigawiki.org/doku.php?id=en:service:schematics | ✅ mirrored | `crawl/mirror_amigawiki_schematics.sh` (curl) | 23 PDFs, 2194 refdes ground-truth |
| Lemon Amiga forums | lemonamiga.com/forum | ✅ open | `crawl/lemon_amiga_spider.py` (Scrapy) | f=6 = Software & Hardware |
| Big Book of Amiga HW | amiga.resource.cx | ✅ open | TBD | hardware DB / refs |
| English Amiga Board | eab.abime.net | ⛔ Anubis | needs Playwright | JS proof-of-work — `techaro.lol-anubis-auth` cookie required |
| Amibay | amibay.com | ⛔ 403 | needs login/Playwright | Cloudflare-gated |
| VCFED | forum.vcfed.org | ❓ unknown URL | TBD | XenForo; needs URL confirmation |
| amiga.org | amiga.org | ❓ 404 | TBD | archived/moved? |

## Why EAB is deferred

`eab.abime.net` is the highest-density forum source we know of for Amiga
hardware troubleshooting, but it now sits behind Anubis — a JS proof-of-work
bot challenge that serves a "Making sure you're not a bot!" interstitial to
everything that doesn't run JavaScript. Plain HTTP clients (curl, requests,
plain Scrapy, wget) all receive the challenge page instead of content.

Three routes to crawl EAB:

1. **scrapy-playwright** — runs a headless browser per request inside the
   Scrapy pipeline. Slowest, but integrates cleanly with our existing
   throttling/JOBDIR resume.
2. **One-shot Chromium + cookie replay** — open EAB in a real browser, solve
   Anubis, copy the `techaro.lol-anubis-auth` cookie into Scrapy, run a normal
   crawl until the cookie expires (~30 min) and re-solve.
3. **Pure Playwright script** — drive Chromium directly, save HTML to disk.
   Fewer moving parts than scrapy-playwright, no Scrapy benefits either.

When we revisit EAB, route 1 is the right architecture for full-archive
crawls; route 2 is the right architecture for a one-off "grab the top 500
hardware threads" scoping run.

## Politeness baseline

For all sources unless specifically noted:

- `DOWNLOAD_DELAY = 2` (Scrapy) or `--wait=2` (wget) on first run
- `--wait=0.5` on resumes once the site is shown to tolerate it
- Identifying User-Agent: `amiga_knowledge-crawler/0.1 (chris@hitorro.com; personal research)`
- Respect robots.txt unless documented exception
- Crawls land in `raw/<source>/<YYYY-MM-DD>/` so they can be diffed, re-run,
  and rolled forward without losing prior captures
