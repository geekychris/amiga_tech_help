"""Upgrade every legacy `.kicad_pcb` under `kicad/` to KiCad-8 sexpr.

Why: KiCanvas's WebGL renderer only parses KiCad-6+ sexpr boards. Most of
the community Amiga recreations (Rämixx 500, A600 Reborn, ReAmiga 3000)
ship KiCad-5 files (version stamp `20171130`). Opening those in KiCad 9
and saving rewrites them in modern sexpr (version `20241229`), which lands
inside the KiCanvas window. This script drives that load+save loop headlessly
via the `pcbnew` Python module bundled with KiCad.

Run with the KiCad-bundled interpreter:

    /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/\
        Versions/3.9/bin/python3.9 scripts/upgrade_kicad_pcbs.py [--dry-run]

The wrapper `scripts/upgrade_kicad_pcbs.sh` picks the right interpreter
automatically.

Behaviour:
  - Idempotent: files already inside the KiCanvas window are skipped.
  - In-place: overwrites the original. Each board sits in its own git
    clone, so the modification is visible via that clone's `git status`.
  - Reports before/after version stamps and the warnings emitted by
    pcbnew (typically about legacy zone fills).
  - Refuses to touch files newer than the installed kicad-cli — those
    can't be loaded.
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KICAD_DIR = ROOT / "kicad"

# Same boundaries as kicad/_inventory.py — keep them in sync if you tweak
# either side.
KICANVAS_MIN_VERSION = 20211014
KICANVAS_MAX_VERSION = 20250000

VERSION_RE = re.compile(rb"\(version\s+(\d{6,8})")


def kicad_version(path: Path) -> int | None:
    try:
        head = path.read_bytes()[:512]
    except OSError:
        return None
    m = VERSION_RE.search(head)
    return int(m.group(1)) if m else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="only report what would change")
    ap.add_argument("--board", action="append",
                    help="limit to specific board dir (repeatable)")
    args = ap.parse_args()

    try:
        import pcbnew  # noqa: F401
    except ImportError:
        sys.stderr.write(
            "ERROR: pcbnew not importable from this interpreter. "
            "Run via scripts/upgrade_kicad_pcbs.sh, or with the KiCad-bundled "
            "Python (e.g. /Applications/KiCad/KiCad.app/Contents/Frameworks/"
            "Python.framework/Versions/3.9/bin/python3.9).\n"
        )
        return 2

    # Walk every board subdir recursively (some clones nest PCB deeper —
    # e.g. a600reborn/A600_Svideo_Working/KiCAD/Amiga600.kicad_pcb).
    pcbs = sorted(p for p in KICAD_DIR.rglob("*.kicad_pcb")
                  if not any(part.startswith("_") for part in p.relative_to(KICAD_DIR).parts))
    if args.board:
        wanted = set(args.board)
        pcbs = [p for p in pcbs if p.parent.name in wanted]

    if not pcbs:
        print("no .kicad_pcb files found under kicad/")
        return 0

    print(f"{'board':<28} {'file':<48} {'before':>10}  {'after':>10}  status")
    print("-" * 110)
    rc = 0
    for p in pcbs:
        before = kicad_version(p)
        rel    = p.relative_to(KICAD_DIR)
        board  = rel.parts[0]
        name   = "/".join(rel.parts[1:])

        if before is None:
            print(f"{board:<28} {name:<48} {'':>10}  {'':>10}  skip — no version stamp")
            continue
        if KICANVAS_MIN_VERSION <= before < KICANVAS_MAX_VERSION:
            print(f"{board:<28} {name:<48} {before:>10}  {before:>10}  skip — already compatible")
            continue
        if before >= KICANVAS_MAX_VERSION:
            print(f"{board:<28} {name:<48} {before:>10}  {'':>10}  skip — too new for installed kicad-cli")
            continue

        if args.dry_run:
            print(f"{board:<28} {name:<48} {before:>10}  {'?':>10}  would upgrade")
            continue

        try:
            board_obj = pcbnew.LoadBoard(str(p))
            pcbnew.SaveBoard(str(p), board_obj)
        except Exception as e:
            print(f"{board:<28} {name:<48} {before:>10}  {'!':>10}  FAILED: {e}")
            rc = 1
            continue
        after = kicad_version(p)
        ok = after is not None and after > before
        print(f"{board:<28} {name:<48} {before:>10}  {after or '?':>10}  {'ok' if ok else 'unchanged?'}")

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
