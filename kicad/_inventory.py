"""Inventory every KiCad board/schematic under kicad/ and produce a manifest.

For each .kicad_pcb / .kicad_sch we record:
  - KiCad file-format version
  - Whether KiCanvas can render it (KiCanvas requires KiCad 6+ = version 20211014+)
  - Whether kicad-cli can render it to SVG as a fallback

Output: kicad/_inventory.json
This drives the board landing page.
"""
from __future__ import annotations
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KICAD_DIR = ROOT / "kicad"

# KiCad version timeline:
#   20171130 = KiCad 5.0 / 5.1
#   20221018, 20230121, 20240108 = KiCad 6 / 7 / 8 (sexpr)
#   20260206 etc.                = KiCad 9 *nightly* (post-9.0.2)
# KiCanvas's stable bundle supports KiCad 6/7/8 layout. KiCad-9-nightly files
# contain forward-incompatible (footprint ...) field additions that crash both
# kicad-cli 9.0.2 and the KiCanvas parser. So treat anything >= 20250000 as
# "too new" for the current toolchain.
KICANVAS_MIN_VERSION = 20211014
KICANVAS_MAX_VERSION = 20250000


VERSION_RE = re.compile(r"\(version\s+(\d{6,8})")


def kicad_version(path: Path) -> int | None:
    """Read the version stamp from the first ~200 bytes of a KiCad file."""
    try:
        head = path.read_bytes()[:512].decode("utf-8", errors="replace")
    except Exception:
        return None
    m = VERSION_RE.search(head)
    if not m:
        return None
    return int(m.group(1))


def kicanvas_compatible(version: int | None) -> bool:
    return (version is not None
            and KICANVAS_MIN_VERSION <= version < KICANVAS_MAX_VERSION)


# Human-readable description of a KiCad file's format, used by the UI to
# explain *why* a board is interactive / SVG-fallback / unrenderable.
def format_label(version) -> str:
    """Map a version stamp to "KiCad N sexpr" / "KiCad 5 legacy" / "unknown"."""
    if version == "legacy":
        return "KiCad 5 legacy .sch (no sexpr version)"
    if version is None:
        return "unknown / unsupported"
    # Approximate generation boundaries based on KiCad release history.
    if version < 20211014:
        return f"KiCad 5 sexpr (version {version})"
    if version < 20230101:
        return f"KiCad 6 sexpr (version {version})"
    if version < 20240101:
        return f"KiCad 7 sexpr (version {version})"
    if version < 20250000:
        return f"KiCad 8 sexpr (version {version})"
    return f"KiCad 9 nightly (version {version})"


def renderer_for(version) -> str:
    """Pick which renderer will handle this file in the viewer."""
    if isinstance(version, int) and kicanvas_compatible(version):
        return "kicanvas-webgl"
    if version == "legacy" or isinstance(version, int):
        return "kicad-cli-svg"
    return "none"


def board_dirs() -> list[Path]:
    """Return immediate subdirectories of kicad/ that look like board repos."""
    out = []
    for d in sorted(KICAD_DIR.iterdir()):
        if not d.is_dir():
            continue
        if d.name.startswith("_"):
            continue   # _svg_cache, _inventory, etc.
        out.append(d)
    return out


# Manual model mapping for each cloned repo. Keep this curated so the UI knows
# which Commodore model each recreation corresponds to.
BOARD_META = {
    "amiga2000-rev6.2":           {"model": "A2000",  "label": "Amiga 2000 Rev 6.2",        "origin": "rhaamo (recreation)"},
    "ramixx500":                  {"model": "A500+",  "label": "Rämixx 500 (A500+ Rev 8A.1)","origin": "SukkoPera (recreation)"},
    "a600reborn":                 {"model": "A600",   "label": "A600 Reborn (S-Video mod)", "origin": "istedman (recapture)"},
    "reamiga-3000":               {"model": "A3000",  "label": "ReAmiga 3000TH",            "origin": "Hertell → iansbremner"},
    "a4000-revB":                 {"model": "A4000",  "label": "A4000 Rev B (EAGLE)",       "origin": "scratje (EAGLE not KiCad)"},
    "a4000-acill":                {"model": "A4000",  "label": "A4000 Rev B Replica",       "origin": "Acill (recreation)"},
    "a4000-daughterboard":        {"model": "A4000",  "label": "A4000 Daughterboard",       "origin": "arananet (gerbers only)"},
    "bleullama-amigaschematics":  {"model": "various","label": "Amiga peripheral schematics","origin": "BleuLlama (keyboards, controllers)"},
    "a4091-a4092":                {"model": "A4091",  "label": "A4092 — modern A4091 SCSI", "origin": "A4091 org (Zorro III SCSI, NCR 53C710 + XC95144XL CPLD)"},
}


def main() -> int:
    boards = []
    for bd in board_dirs():
        meta = BOARD_META.get(bd.name, {"model": "?", "label": bd.name, "origin": "?"})
        pcbs = sorted(bd.rglob("*.kicad_pcb"))
        schs = sorted(bd.rglob("*.kicad_sch"))
        legacy_schs = sorted(bd.rglob("*.sch"))
        eagle_brds = sorted(bd.rglob("*.brd"))

        pcb_records = []
        for p in pcbs:
            v = kicad_version(p)
            pcb_records.append({
                "path":              str(p.relative_to(ROOT)),
                "name":              p.name,
                "version":           v,
                "kicanvas":          kicanvas_compatible(v),
                "kicad_cli_svg":     v is not None,
                "format_label":      format_label(v),
                "renderer":          renderer_for(v),
            })

        sch_records = []
        for p in schs:
            v = kicad_version(p)
            sch_records.append({
                "path":              str(p.relative_to(ROOT)),
                "name":              p.name,
                "version":           v,
                "kicanvas":          kicanvas_compatible(v),
                "kicad_cli_svg":     v is not None,
                "format_label":      format_label(v),
                "renderer":          renderer_for(v),
            })
        for p in legacy_schs:
            sch_records.append({
                "path":              str(p.relative_to(ROOT)),
                "name":              p.name,
                "version":           "legacy",
                "kicanvas":          False,
                "kicad_cli_svg":     True,            # KiCad 9 cli can read legacy .sch
                "format_label":      format_label("legacy"),
                "renderer":          renderer_for("legacy"),
            })

        boards.append({
            "dir":          bd.name,
            "model":        meta["model"],
            "label":        meta["label"],
            "origin":       meta["origin"],
            "pcbs":         pcb_records,
            "schs":         sch_records,
            "eagle_brds":   [str(p.relative_to(ROOT)) for p in eagle_brds],
            "pcb_count":    len(pcbs),
            "sch_count":    len(schs) + len(legacy_schs),
        })

    out = {"boards": boards}
    out_path = KICAD_DIR / "_inventory.json"
    out_path.write_text(json.dumps(out, indent=2))
    print(f"wrote {out_path}")
    print()
    print(f"{'dir':<32} {'model':<8} {'pcbs':>4} {'schs':>4}  kicanvas")
    print("-" * 70)
    for b in boards:
        kc = any(p["kicanvas"] for p in b["pcbs"])
        cli = any(p["kicad_cli_svg"] for p in b["pcbs"])
        status = "✓" if kc else ("svg" if cli else "✗")
        print(f"{b['dir']:<32} {b['model']:<8} {b['pcb_count']:>4} {b['sch_count']:>4}  {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
