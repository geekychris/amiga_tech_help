"""Find Amiga refdes mentions (U175, C433, J213, ...) and named custom chips."""
from __future__ import annotations
import re
from collections import Counter

# Standard refdes pattern: a designator letter followed by 1-4 digits, on word boundary.
# Letters cover the common cases on Commodore Amiga schematics:
#   U=IC  R=resistor  C=cap  Q=transistor  D=diode  J=jumper/connector
#   L=inductor  Y=crystal  K=relay  T=transformer  S=switch  F=fuse
#   FB=ferrite bead  TP=test point  CN=connector
# The trailing (?!\d) makes sure we don't truncate longer numbers (e.g. R12345).
REFDES_RE = re.compile(
    r"\b(U|R|C|Q|D|J|L|Y|K|T|S|F|FB|TP|CN)(\d{1,4})\b(?!\d)",
    re.IGNORECASE,
)

# Custom Amiga chips, by their colloquial names. Case-sensitive matters here —
# "Paula" the chip vs "paula" the word inside another word.
CUSTOM_CHIPS = (
    "Agnus", "Fat Agnus", "Super Agnus",
    "Alice",
    "Lisa",
    "Paula",
    "Denise", "Super Denise",
    "Gary",
    "Buster", "Super Buster",
    "Ramsey",
    "Amber",
    "Bridgette",
    "Akiko",
    "CIA",          # 8520
    "Gayle",
    "Budgie",
    "Fat Gary",
)
CUSTOM_CHIP_RE = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in CUSTOM_CHIPS) + r")\b"
)

# Amiga model identifiers in text. Order matters: more specific patterns first,
# so the loop catches "A4000T" before "A4000" and "A4000CR" before "A4000".
#
# We use explicit non-alphanumeric lookarounds rather than `\b` because file
# names like "A4000CR_Rd_schematic.pdf" embed the model in a token where `_`
# is part of \w — so `\bA4000CR\b` would fail to match. Treating `_` as a
# boundary is what we actually want.
_NA = r"[A-Za-z0-9]"  # the chars we want NOT to see around a model token
def _model(re_body: str) -> re.Pattern:
    return re.compile(rf"(?<!{_NA})(?:{re_body})(?!{_NA})", re.IGNORECASE)

MODEL_PATTERNS = [
    (_model(r"A4000T|Amiga\s*4000\s*T"), "A4000T"),
    (_model(r"A4000CR|Amiga\s*4000\s*CR"), "A4000CR"),
    (_model(r"A4000|Amiga\s*4000"),      "A4000"),
    (_model(r"A3000T|Amiga\s*3000\s*T"), "A3000T"),
    (_model(r"A3000|Amiga\s*3000"),      "A3000"),
    (_model(r"A2000|Amiga\s*2000"),      "A2000"),
    (_model(r"A1200|Amiga\s*1200"),      "A1200"),
    (_model(r"A1000|Amiga\s*1000"),      "A1000"),
    (_model(r"A600|Amiga\s*600"),        "A600"),
    (_model(r"A500\+|Amiga\s*500\s*\+"), "A500+"),
    (_model(r"A500|Amiga\s*500"),        "A500"),
    (_model(r"CD32"),                    "CD32"),
    (_model(r"A3640"),                   "A3640"),
    (_model(r"A3630"),                   "A3630"),
    (_model(r"A2630"),                   "A2630"),
    (_model(r"A2620"),                   "A2620"),
    (_model(r"TF1260"),                  "TF1260"),
]


def find_refdes(text: str) -> Counter[str]:
    """Return Counter of normalized refdes mentions in text.

    Normalization: uppercase letter prefix + raw digits, so "u175" and "U175" merge.
    """
    counts: Counter[str] = Counter()
    for m in REFDES_RE.finditer(text):
        prefix = m.group(1).upper()
        digits = m.group(2)
        counts[f"{prefix}{digits}"] += 1
    return counts


def find_custom_chips(text: str) -> Counter[str]:
    return Counter(m.group(1) for m in CUSTOM_CHIP_RE.finditer(text))


def find_models(text: str) -> list[str]:
    """Return ordered list of unique model codes found, most-specific first."""
    found: list[str] = []
    seen: set[str] = set()
    for pat, code in MODEL_PATTERNS:
        if pat.search(text) and code not in seen:
            found.append(code)
            seen.add(code)
    return found
