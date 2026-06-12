"""Index each AmigaWiki PDF: refdes → page numbers.

Writes processed/schematic_pages.json:

  {
    "by_model": {
      "A4000": {
        "U175": [{"pdf": "A4000_Rb.pdf", "page": 5}, ...],
        ...
      }
    }
  }

So when the LLM suggests "check U175 on A4000", the viewer can open the PDF
at the right page via PDF.js `#page=N`.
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
OUT_PATH = ROOT / "processed" / "schematic_pages.json"


def main() -> int:
    pdf_dir = latest_amigawiki_pdfs()
    by_model: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    by_pdf: dict[str, dict[str, list[int]]]    = defaultdict(lambda: defaultdict(list))

    for pdf_path in sorted(pdf_dir.glob("*.pdf")):
        fn = pdf_path.name
        model = model_for_filename(fn)
        print(f"  {fn} (model={model or '?'})…", flush=True)
        with pdfplumber.open(pdf_path) as pdf:
            for page_idx, page in enumerate(pdf.pages, start=1):
                txt = page.extract_text() or ""
                seen_on_page: set[str] = set()
                for m in REFDES_RE.finditer(txt):
                    rd = f"{m.group(1).upper()}{m.group(2)}"
                    if rd in seen_on_page:
                        continue
                    seen_on_page.add(rd)
                    by_pdf[fn][rd].append(page_idx)
                    if model:
                        by_model[model][rd].append({"pdf": fn, "page": page_idx})

    out = {
        "by_model": {m: dict(d) for m, d in by_model.items()},
        "by_pdf":   {f: dict(d) for f, d in by_pdf.items()},
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(out))
    print(f"\nwrote {OUT_PATH}  ({len(out['by_pdf'])} pdfs, {len(out['by_model'])} models)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
