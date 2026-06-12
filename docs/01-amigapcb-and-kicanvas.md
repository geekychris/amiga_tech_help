# How amigapcb.org renders, and how we're going to do it instead

A side note for your education. Not a build doc.

## TL;DR

- **amigapcb.org does NOT use KiCad.** It's a closed-source PHP/JavaScript application backed by a MySQL database, with the client-side JavaScript shipped AES-encrypted. Board layer art is served as raster PNGs.
- **We're not going to clone its renderer.** Instead we'll use [KiCanvas](https://kicanvas.org), an open-source browser-based viewer for KiCad files, and feed it the open KiCad sources that already exist for several Amiga boards.
- This is a strict improvement: KiCanvas renders both **schematics** (`.kicad_sch`) and **boards** (`.kicad_pcb`), it has built-in search, it's embeddable as a single web component, and we own every byte of the data.

## What amigapcb.org actually is (forensics)

Pulling `https://www.amigapcb.org/` and inspecting the HTML:

```html
<script src="aes.js"></script>
<script src="code.js?rnd=1781194855.2707"></script>
<script src="pdfjs/build/pdf.js"></script>
```

The page loads `aes.js` *before* `code.js`. The `code.js` payload is AES-encrypted/obfuscated at the client. There's a `.php` index and a single SQL fragment leaked in the page comments referencing `boardgroup` and `boards` tables with a `has_layout` flag. PDF.js is included, suggesting they overlay PDF schematic sheets on top of board art.

Visible asset hints: `gfx/a500r8a.png` (the OG image meta), and the rest of the rendering layers presumably come from similar raster paths fetched at runtime.

**Verdict:** custom in-browser raster compositor over a private DB. Author clearly invested significant work. We could request the underlying data, but they have no obligation to share, and reverse-engineering an AES-obfuscated bundle is the wrong fight.

## Where the KiCad files live today

These are the open, license-clean board sources we'll use:

| Board | Repository | Format | Status |
|---|---|---|---|
| ReAmiga 3000TH | `github.com/iansbremner/ReAmiga-3000---KiCAD` | KiCad | Mature |
| Amiga 2000 Rev 6.2 | `github.com/rhaamo/kicad-amiga2000` | KiCad | Mature |
| Amiga 4000 Rev.B replica | `github.com/scratje/a4000` | KiCad | Active |
| Rämixx500 (A500+) | Hackaday project 180442 | KiCad | Mature |
| ReAmiga 1200 (Hertell) | wordpress.hertell.nu | Sprint Layout | **Needs conversion** |
| AmigaPCI (jasonsbeer) | `github.com/jasonsbeer/AmigaPCI` | KiCad | New design — less relevant for repair KB |

Caveat: these are *recreations*, not Commodore originals. Electrically equivalent for most chips and refdes — but a few revs have differences (e.g. A2000 rev 6.0 vs 6.2). We'll record the source revision per file and surface it in the UI. For original-only sheets we'll fall back to AmigaWiki PDFs.

## How KiCanvas works

KiCanvas is vanilla TypeScript + Canvas/WebGL. No build step required at consumer side — you load one script and use a custom element. It parses KiCad 6+ files client-side and renders them.

### Minimal embed

```html
<script type="module" src="https://kicanvas.org/kicanvas/kicanvas.js"></script>

<kicanvas-embed src="boards/reamiga-3000/board.kicad_pcb"
                controls="full">
</kicanvas-embed>
```

That's the whole integration. `controls="full"` adds the layer toggle, search box, and zoom UI.

### Multiple files in one viewer

```html
<kicanvas-embed controls="full">
    <kicanvas-source src="board.kicad_pcb"></kicanvas-source>
    <kicanvas-source src="board.kicad_sch"></kicanvas-source>
</kicanvas-embed>
```

This is how we'll show schematic and board side-by-side for a given Amiga model.

### What we get for free

- Pan, zoom, fit-to-page
- Layer visibility toggle (copper top/bottom, silkscreen, soldermask, etc.)
- Click a component → inspector panel with refdes, value, footprint
- Net/footprint search box
- Theming
- It runs entirely in the browser — we can serve everything as static files from any host

### What we'll add on top

A right-hand sidebar that listens for component-click events from `<kicanvas-embed>` and queries our knowledge API:

```
GET /api/issues?model=A3000&refdes=U175
→ ranked list of forum posts / Hertell guides / wiki entries mentioning U175
```

The UI flow becomes: user clicks U175 in the board view → sidebar shows "common failure modes for the Ramsey chip, with sources." That's the whole product thesis.

### Status / sharp edges

- **Alpha.** API stability is "not yet ready" per the README, but the `<kicanvas-embed>` element above is the documented surface and has been stable in practice for months.
- **KiCad 6+ only.** Some KiCad 7 features (custom schematic fonts) may not render. Practically irrelevant — the Amiga repos are all KiCad 6/7-compatible.
- **No KiCad 5.** None of our target repos use v5.
- **Self-host the script** rather than relying on `kicanvas.org` directly. Pin to a commit. Otherwise an upstream change could silently break our viewer.

## How it stitches into the knowledge runtime

```
                ┌────────────────────────────┐
                │  viewer/ (static site)     │
                │                            │
  user click ──►│  <kicanvas-embed>          │── fires event ──┐
                │       │                    │                 │
                │       └─ KiCad files       │                 ▼
                │          (kicad/*)         │      ┌──────────────────┐
                │                            │      │  api/  (FastAPI) │
                │  sidebar (vanilla JS) ◄────────── │  /issues?refdes= │
                └────────────────────────────┘      │                  │
                                                    │   SQLite + FTS5  │
                                                    │   + sqlite-vec   │
                                                    └────────▲─────────┘
                                                             │
                                       ┌─────────────────────┴────────┐
                                       │ extract/ pipeline             │
                                       │  raw HTML ─► trafilatura      │
                                       │           ─► refdes regex     │
                                       │           ─► local LLM (Nemotron) │
                                       │           ─► JSONL            │
                                       └───────────────▲───────────────┘
                                                       │
                                                       │
                                              ┌────────┴─────────┐
                                              │ crawl/           │
                                              │  wget mirrors    │
                                              │  Scrapy spiders  │
                                              │  yt-dlp subs     │
                                              └──────────────────┘
```

The refdes (e.g. `U175`, `Ramsey`) is the join key between the board view and the knowledge base. Everything else falls out of that.
