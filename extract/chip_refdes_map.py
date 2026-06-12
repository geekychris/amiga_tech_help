"""Build a chip-name → refdes map per Amiga model, from AmigaWiki PDFs.

NetScope/amigapcb.org's parts.json identifies parts only by refdes (`U400`,
`R102`) — never by the Amiga-community chip name (Paula, Lisa, Buster…).
So when the user types "paula" in the NetScope viewer we have nothing to
pan to.

This script extracts that mapping by reading the text layer of each
schematic PDF: for every chip-name word it finds, it picks the nearest
`U…` refdes within ~80 PDF points (≈ 1.1 in) on the same page. That's the
"chip's label is next to the chip's refdes" pattern Commodore used
consistently across the A2000 / A3000 / A4000 / A1200 / CD32 schematics.

Output: processed/chip_to_refdes_by_model.json

  {
    "A4000": {
      "Paula":     {"refdes": "U400", "pdf": "A4000_Rb.pdf",
                     "page":   9,     "distance": 14.2},
      "Lisa":      {...},
      ...
    },
    "A1200": {...},
    ...
  }

We pick the closest match across whichever PDF(s) cover a given model;
"distance" is the Euclidean centroid-to-centroid distance in PDF points,
kept so the viewer can show a confidence cue. Misses (chip not on any of
the model's PDFs, or only mentioned in a different context) are simply
absent from the model's dict.

Tesseract is NOT used here — AmigaWiki PDFs have embedded text layers
(see [[project_pdf_xy_index]]). Same reasoning as `extract.pdf_refdes_xy`.
"""
from __future__ import annotations
import json
import re
import sys
from pathlib import Path

import pdfplumber

from .pdf_refdes import latest_amigawiki_pdfs, model_for_filename


ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "processed" / "chip_to_refdes_by_model.json"

# Chip names to look for. Order matters when one is a substring of another
# (e.g. SUPER AGNUS contains AGNUS) — longest first so we don't double-count.
CHIP_NAMES_BY_LEN = sorted([
    "Paula",
    "Agnus", "Fat Agnus", "Super Agnus",
    "Denise", "Super Denise",
    "Lisa",
    "Alice",
    "Gary",
    "Buster", "Super Buster",
    "Ramsey",
    "Amber",
    "Gayle",
    "Bridgette",
    "Akiko",
    "Budgie",
    "CIA",     # both CIAs are typically labeled "CIA"
], key=lambda s: -len(s))

# Pattern for the refdes types we pair chips with. Chips are always U or Q
# (ICs); resistors/caps next to a chip aren't meaningful.
REFDES_RE = re.compile(r"^([UQ])(\d{1,4})$")

# Search radius in PDF points (1 pt = 1/72 in). 80pt ≈ 1.1 in — empirically
# covers the typical schematic-cell footprint for one chip on Commodore
# schematic drawings.
SEARCH_RADIUS_PT = 80.0


def _chip_name_in_word(word_text: str) -> str | None:
    """Return the canonical chip name if the word *is* one, else None."""
    t = (word_text or "").strip()
    if not t:
        return None
    tu = t.upper()
    for c in CHIP_NAMES_BY_LEN:
        if tu == c.upper():
            return c
    return None


def _refdes_in_word(word_text: str) -> str | None:
    m = REFDES_RE.match((word_text or "").strip().upper())
    return f"{m.group(1)}{m.group(2)}" if m else None


def _centroid(w: dict) -> tuple[float, float]:
    return ((float(w["x0"]) + float(w["x1"])) / 2,
            (float(w["top"]) + float(w["bottom"])) / 2)


def scan_pdf(pdf_path: Path) -> dict[str, dict]:
    """Return {chip_name: {refdes, page, distance}} for this single PDF.

    If a chip name appears multiple times across pages, the closest-refdes
    pairing wins.
    """
    result: dict[str, dict] = {}
    with pdfplumber.open(pdf_path) as pdf:
        for page_idx, page in enumerate(pdf.pages, start=1):
            words = page.extract_words(x_tolerance=2, y_tolerance=2,
                                       keep_blank_chars=False) or []
            # Pre-extract refdes positions for quick lookup.
            refdes_pts: list[tuple[str, float, float]] = []
            for w in words:
                rd = _refdes_in_word(w.get("text"))
                if rd:
                    cx, cy = _centroid(w)
                    refdes_pts.append((rd, cx, cy))

            for w in words:
                chip = _chip_name_in_word(w.get("text"))
                if not chip:
                    continue
                cx, cy = _centroid(w)
                best_rd = None
                best_d = SEARCH_RADIUS_PT
                for rd, rx, ry in refdes_pts:
                    d = ((cx - rx) ** 2 + (cy - ry) ** 2) ** 0.5
                    if d < best_d:
                        best_d = d
                        best_rd = rd
                if not best_rd:
                    continue
                prev = result.get(chip)
                if not prev or best_d < prev["distance"]:
                    result[chip] = {"refdes": best_rd, "page": page_idx,
                                    "distance": round(best_d, 1)}
    return result


def main() -> int:
    pdf_dir = latest_amigawiki_pdfs()
    pdfs = sorted(pdf_dir.glob("*.pdf"))
    by_model: dict[str, dict[str, dict]] = {}

    print(f"Scanning {len(pdfs)} AmigaWiki PDFs for chip → refdes pairs…")
    for pdf_path in pdfs:
        fn = pdf_path.name
        model = model_for_filename(fn)
        if not model:
            print(f"  {fn:<28} no model — skipping")
            continue
        chips = scan_pdf(pdf_path)
        if not chips:
            print(f"  {fn:<28} model={model} — no chip names found")
            continue
        print(f"  {fn:<28} model={model:<6} chips found: {', '.join(chips)}")
        # Merge into model bucket. For boards with multiple PDFs per model
        # (A4000 has Rev B + CR Rev D), keep the lowest-distance pairing.
        bucket = by_model.setdefault(model, {})
        for chip, info in chips.items():
            info_full = {**info, "pdf": fn}
            prev = bucket.get(chip)
            if not prev or info["distance"] < prev["distance"]:
                bucket[chip] = info_full

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(by_model, indent=2))
    print(f"\nwrote {OUT_PATH}")
    print(f"models covered: {len(by_model)}; total chip→refdes pairs: "
          f"{sum(len(v) for v in by_model.values())}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
