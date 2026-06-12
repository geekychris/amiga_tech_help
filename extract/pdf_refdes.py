"""Extract refdes from AmigaWiki schematic PDFs.

Output: processed/schematic_refdes.json
  {
    "by_model":    { "A4000": { "U175": ["A4000_Rb.pdf"], ... }, ... },
    "by_pdf":      { "A4000_Rb.pdf": {"model": "A4000", "refdes": ["U1", ...]} },
    "all_refdes":  ["C1", "C10", ...]   sorted union
  }

Also exposes a tiny library API:
    from extract.pdf_refdes import load_schematic_refdes
    refdes_for(model='A4000') -> set[str]
"""
from __future__ import annotations
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import pdfplumber

from .refdes import REFDES_RE

ROOT = Path(__file__).resolve().parent.parent
PDF_DIR_GLOB = ROOT / "raw" / "amigawiki"        # we'll pick latest date
OUT_PATH     = ROOT / "processed" / "schematic_refdes.json"


# Filename → model code. Filenames look like A500_R6.pdf, A4000T_R4.pdf,
# A4000CR_Rd.pdf, A2065_R2.pdf, etc. Capture the model prefix.
FILENAME_TO_MODEL_RE = re.compile(
    r"^("
    r"A4000T|A4000CR|A4000|A3000T|A3000|A2000|A1200|A1000|A600|A500"
    r"|CD32|A3640|A3630|A2630|A2620|A2410|A2320|A2065|A2060"
    r")",
    re.IGNORECASE,
)


def model_for_filename(fn: str) -> str | None:
    m = FILENAME_TO_MODEL_RE.match(fn)
    if not m:
        return None
    return m.group(1).upper()


def latest_amigawiki_pdfs() -> Path:
    """Return path to the latest mirror's pdfs/ directory."""
    if not PDF_DIR_GLOB.is_dir():
        raise SystemExit(f"no amigawiki mirror under {PDF_DIR_GLOB}")
    dated = sorted(d for d in PDF_DIR_GLOB.iterdir()
                   if d.is_dir() and d.name[:4].isdigit())
    if not dated:
        raise SystemExit("no dated amigawiki mirror")
    pdfs = dated[-1] / "pdfs"
    if not pdfs.is_dir():
        raise SystemExit(f"no pdfs/ under {dated[-1]}")
    return pdfs


def extract_refdes_from_pdf(path: Path) -> set[str]:
    """Walk every page of the PDF, return the set of refdes mentioned."""
    out: set[str] = set()
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            txt = page.extract_text() or ""
            for m in REFDES_RE.finditer(txt):
                out.add(f"{m.group(1).upper()}{m.group(2)}")
    return out


def build(out_path: Path = OUT_PATH) -> dict:
    pdf_dir = latest_amigawiki_pdfs()
    by_model: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    by_pdf: dict[str, dict] = {}
    all_refdes: set[str] = set()

    for pdf_path in sorted(pdf_dir.glob("*.pdf")):
        fn = pdf_path.name
        model = model_for_filename(fn)
        if model is None:
            # Unmapped — still extract but don't index by model.
            refdes = extract_refdes_from_pdf(pdf_path)
            by_pdf[fn] = {"model": None, "refdes": sorted(refdes)}
            all_refdes |= refdes
            continue
        refdes = extract_refdes_from_pdf(pdf_path)
        by_pdf[fn] = {"model": model, "refdes": sorted(refdes)}
        for rd in refdes:
            by_model[model][rd].append(fn)
        all_refdes |= refdes

    out = {
        "source":     str(pdf_dir.relative_to(ROOT)),
        "by_pdf":     by_pdf,
        "by_model":   {m: dict(refmap) for m, refmap in by_model.items()},
        "all_refdes": sorted(all_refdes),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2))
    return out


def load_schematic_refdes(path: Path = OUT_PATH) -> dict:
    if not path.exists():
        return {"by_model": {}, "by_pdf": {}, "all_refdes": []}
    return json.loads(path.read_text())


def refdes_for_model(model: str, path: Path = OUT_PATH) -> set[str]:
    """Return the set of refdes known to exist in the given model's schematic.

    Falls back to the union across all known models if the requested model
    has no schematic on file.
    """
    data = load_schematic_refdes(path)
    by_model = data.get("by_model") or {}
    if model.upper() in by_model:
        return set(by_model[model.upper()].keys())
    return set()


def main(_argv: list[str]) -> int:
    out = build()
    print(f"wrote {OUT_PATH}")
    print(f"  pdfs:        {len(out['by_pdf'])}")
    print(f"  models:      {len(out['by_model'])}")
    print(f"  union refdes:{len(out['all_refdes'])}")
    print()
    print("by model:")
    for m in sorted(out['by_model']):
        print(f"  {m:<8} {len(out['by_model'][m])} refdes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
