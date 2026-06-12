"""Per-PDF refdes coordinate index — builds on top of `pdf_refdes_pages.py`.

`pdf_refdes_pages.py` answers *which page* a refdes lives on.
This script answers *where on the page* it sits, so the viewer can deep-link
straight to the chip (pan & highlight, not just open the page).

Output: processed/schematic_refdes_xy.json

  {
    "by_pdf": {
      "A4000_Rb.pdf": {
        "U175": [
          {"page": 5, "x0": 412.3, "y0": 220.1, "x1": 451.8, "y1": 232.0,
           "page_w": 1224.0, "page_h": 936.0}
        ],
        ...
      }
    },
    "page_sizes": {
      "A4000_Rb.pdf": [{"w": 612, "h": 792}, ...]
    }
  }

Coordinates are PDF points (1 pt = 1/72 in), origin at top-left, matching
pdfplumber / PyMuPDF conventions (Y grows downward). PDF.js uses the same
units, so the viewer renders straight at scale.

Refdes coverage:
  - Only AmigaWiki PDFs that have an embedded text layer (verified by
    `pdf_refdes_pages.py` already finding refdes mentions).
  - Same regex as the rest of the project (`extract.refdes.REFDES_RE`)
    so the coordinate index stays consistent with the keyword index.

We DO NOT run Tesseract here — that's reserved for the devili PNG scans,
which have no text layer. AmigaWiki PDFs are vector with positioned text.
"""
from __future__ import annotations
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

from .pdf_refdes import latest_amigawiki_pdfs, model_for_filename
from .refdes import REFDES_RE


ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "processed" / "schematic_refdes_xy.json"


def _refdes_from_word(w: str) -> str | None:
    """Return the canonical refdes if the word *is* one, else None.

    We use a fullmatch so a stray word like 'U175A' (sub-pin label) doesn't
    register as 'U175'. Refdes appear as standalone tokens on the schematic.
    """
    m = REFDES_RE.fullmatch(w.strip())
    if not m:
        return None
    return f"{m.group(1).upper()}{m.group(2)}"


def main() -> int:
    pdf_dir = latest_amigawiki_pdfs()
    by_pdf:  dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    page_sizes: dict[str, list[dict]] = {}

    pdfs = sorted(pdf_dir.glob("*.pdf"))
    print(f"Indexing {len(pdfs)} AmigaWiki PDFs for refdes coordinates…")
    for pdf_path in pdfs:
        fn = pdf_path.name
        sys.stdout.write(f"  {fn:<28} ")
        sys.stdout.flush()
        with pdfplumber.open(pdf_path) as pdf:
            sizes = []
            total_hits = 0
            for page_idx, page in enumerate(pdf.pages, start=1):
                sizes.append({"w": float(page.width), "h": float(page.height)})
                # extract_words gives one record per visually-grouped word,
                # each with x0/y0/x1/y1 in PDF points (top-left origin).
                # Use a slightly looser tolerance to keep multi-glyph refdes
                # together (e.g. "U175" rendered as 4 glyphs).
                words = page.extract_words(x_tolerance=1.5, y_tolerance=2, keep_blank_chars=False) or []
                seen_on_page: set[str] = set()
                for w in words:
                    text = (w.get("text") or "").strip()
                    if not text:
                        continue
                    rd = _refdes_from_word(text)
                    if not rd or rd in seen_on_page:
                        continue
                    seen_on_page.add(rd)
                    by_pdf[fn][rd].append({
                        "page":    page_idx,
                        "x0":      round(float(w["x0"]), 2),
                        "y0":      round(float(w["top"]), 2),
                        "x1":      round(float(w["x1"]), 2),
                        "y1":      round(float(w["bottom"]), 2),
                        "page_w":  round(float(page.width), 2),
                        "page_h":  round(float(page.height), 2),
                    })
                    total_hits += 1
        page_sizes[fn] = sizes
        print(f"  pages={len(sizes):>3}  refdes_hits={total_hits:>5}  uniq={len(by_pdf[fn]):>4}")

    out = {
        "by_pdf":     {k: dict(v) for k, v in by_pdf.items()},
        "page_sizes": page_sizes,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(out))
    print(f"\nwrote {OUT_PATH}  ({sum(len(v) for v in by_pdf.values())} (pdf,refdes) pairs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
