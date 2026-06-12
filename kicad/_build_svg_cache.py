"""Generate static SVGs for every KiCad PCB/schematic under kicad/.

The SVGs are used by viewer/board-svg.html for boards/sheets that KiCanvas
can't render (KiCad 5 legacy, mostly).

Output:
  kicad/_svg_cache/<board-dir>/pcb-<view>.svg     where view in {top,bottom,silk}
  kicad/_svg_cache/<board-dir>/sch-<sheet>.svg
"""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT       = Path(__file__).resolve().parent.parent
KICAD_DIR  = ROOT / "kicad"
CACHE_DIR  = KICAD_DIR / "_svg_cache"
# Override with KICAD_CLI env var (Linux: /usr/bin/kicad-cli; the Dockerfile
# sets PATH so plain "kicad-cli" also works). Default points at the macOS
# .app bundle so local dev keeps working.
KICAD_CLI  = os.environ.get(
    "KICAD_CLI",
    "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
)

# PCB view definitions: (view_name, [layers, ...]).
# kicad-cli emits SVG with all requested layers stacked, which is the closest
# thing to what amigapcb.org's "show silkscreen on top of copper" mode looks
# like to a human eye.
PCB_VIEWS = [
    ("top",    ["F.Cu", "F.Silkscreen", "F.Mask", "Edge.Cuts"]),
    ("bottom", ["B.Cu", "B.Silkscreen", "B.Mask", "Edge.Cuts"]),
    ("silk",   ["F.Silkscreen", "B.Silkscreen", "Edge.Cuts"]),
]


def run_pcb_svg(pcb: Path, out: Path, layers: list[str], mirror: bool = False) -> bool:
    out.parent.mkdir(parents=True, exist_ok=True)
    args = [
        KICAD_CLI, "pcb", "export", "svg",
        "--output", str(out),
        "--layers", ",".join(layers),
        "--mode-single",
        "--fit-page-to-board",
        "--page-size-mode", "2",
    ]
    if mirror:
        args.append("--mirror")
    args.append(str(pcb))
    r = subprocess.run(args, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        sys.stderr.write(f"  PCB export failed for {pcb.name} → {out.name}:\n{r.stderr}\n")
        return False
    return True


def run_sch_svg(sch: Path, out_dir: Path) -> int:
    """Export every page of a schematic to SVG. Returns count emitted."""
    out_dir.mkdir(parents=True, exist_ok=True)
    args = [
        KICAD_CLI, "sch", "export", "svg",
        "--output", str(out_dir),
        "--no-background-color",
        str(sch),
    ]
    r = subprocess.run(args, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        sys.stderr.write(f"  SCH export failed for {sch.name}:\n{r.stderr[:500]}\n")
        return 0
    return len(list(out_dir.glob("*.svg")))


def main(rebuild: bool = False) -> int:
    inventory = json.loads((KICAD_DIR / "_inventory.json").read_text())

    if rebuild and CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    rendered: dict[str, dict] = {}

    for board in inventory["boards"]:
        board_dir = board["dir"]
        board_cache = CACHE_DIR / board_dir
        record = {"pcb_svgs": [], "sch_svg_dir": None}

        for pcb in board["pcbs"]:
            pcb_path = ROOT / pcb["path"]
            # If KiCanvas can render this natively, we still pre-generate SVG
            # as a fallback for embedding / printing.
            for view_name, layers in PCB_VIEWS:
                out = board_cache / f"pcb-{pcb_path.stem}-{view_name}.svg"
                mirror = (view_name == "bottom")
                if out.exists() and not rebuild:
                    record["pcb_svgs"].append(str(out.relative_to(ROOT)))
                    continue
                print(f"  PCB {board_dir}/{pcb_path.name} → {view_name}")
                if run_pcb_svg(pcb_path, out, layers, mirror=mirror):
                    record["pcb_svgs"].append(str(out.relative_to(ROOT)))

        # Schematics: export each .kicad_sch / .sch. KiCad's sch CLI walks
        # hierarchical sheets automatically, so we usually only need to pass
        # the top-level page. For projects where every sheet is a separate
        # file (like ReAmiga 3000), we export each one explicitly.
        sch_records = board["schs"]
        # Heuristic: if there's a *.kicad_pro alongside, use the top schematic.
        # Otherwise hand each sheet to kicad-cli.
        if sch_records:
            for sch in sch_records:
                sch_path = ROOT / sch["path"]
                out_dir = board_cache / f"sch-{sch_path.stem}"
                count = run_sch_svg(sch_path, out_dir)
                if count:
                    record["sch_svg_dir"] = str(board_cache.relative_to(ROOT))

        rendered[board_dir] = record

    manifest_path = CACHE_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(rendered, indent=2))
    print()
    print(f"manifest → {manifest_path.relative_to(ROOT)}")
    for k, v in rendered.items():
        print(f"  {k:<32} {len(v['pcb_svgs'])} pcb svgs, sch dir: {v['sch_svg_dir'] is not None}")
    return 0


if __name__ == "__main__":
    rebuild = "--rebuild" in sys.argv
    raise SystemExit(main(rebuild=rebuild))
