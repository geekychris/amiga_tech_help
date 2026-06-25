"""Seed the symptom taxonomy + tag every Document with what it discusses.

The taxonomy below is curated — fewer than 30 well-defined symptoms
that cover the common Amiga repair failure modes. Each carries:
  - `tags`        (broad category: video / audio / boot / power …)
  - `models`      (best-known affected models — informational only)
  - `description` (used as the embedding source)
  - `patterns`    (regex fragments; presence triggers a
                   `mentions_symptom` edge from a Document)

The mechanical regex pass is intentionally cheap: we want recall
biased over precision, then the planner's structured filters trim
noise at query time.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Dict, List

from .client import Gravel, wait_for
from .embed import embed_many

DB = Path("processed/knowledge.sqlite")

SYMPTOMS: List[Dict] = [
    # ---- video ----
    {
        "key": "no-video", "label": "No video output",
        "tags": ["video"], "models": ["A500","A2000","A1200","A3000","A4000"],
        "description": "Monitor reports no signal at all. Could be RGB / composite path, video buffer, Denise/Lisa, or a bad colour clock.",
        "patterns": [r"\bno (?:video|signal|picture)\b", r"\bblank (?:screen|monitor)\b", r"\bblack screen\b"],
    },
    {
        "key": "green-screen", "label": "Green screen on boot",
        "tags": ["video","boot"], "models": ["A500","A2000"],
        "description": "Solid green screen at power-on, typically after battery leakage damages chipmem control or DMA traces near Agnus.",
        "patterns": [r"green screen", r"all[- ]green"],
    },
    {
        "key": "yellow-screen", "label": "Yellow screen on boot",
        "tags": ["video","boot"], "models": ["A4000","A3000"],
        "description": "Yellow blank screen on boot. Classic A3000/A4000 chipmem fault; often Ramsey, Buster, or a SIMM seating issue.",
        "patterns": [r"yellow screen", r"yellow boot"],
    },
    {
        "key": "garbled-display", "label": "Garbled / corrupted display",
        "tags": ["video"], "models": ["A500","A1200","A2000","A3000","A4000"],
        "description": "Display shows snow, vertical bars, wrong colours, scrambled bitmaps. Chip RAM bus issue or DRAM/CAS chain.",
        "patterns": [r"garbled", r"corrupt(ed)? (?:display|video)", r"vertical bars", r"snow on screen"],
    },
    {
        "key": "checkerboard", "label": "Power-on grey checkerboard",
        "tags": ["video","boot"], "models": ["A500","A2000"],
        "description": "Boot ROM error pattern: grey checkerboard or coloured banner indicating chip detection failure.",
        "patterns": [r"checker(board)?", r"grenade screen", r"colou?red banner"],
    },
    # ---- audio ----
    {
        "key": "no-audio", "label": "No audio output",
        "tags": ["audio"], "models": ["A500","A1200","A2000","A4000"],
        "description": "Silent left / right / both channels. Paula filter or LM833 output amp, or cap rot on the audio path.",
        "patterns": [r"no audio", r"no sound", r"silent (?:channel|output)", r"dead audio"],
    },
    {
        "key": "muffled-audio", "label": "Muffled / distorted audio",
        "tags": ["audio"], "models": ["A1200","A4000"],
        "description": "Low-pass filter stuck on, capacitors leaked, or DC bias drifted. Common with surface-mount electrolytics.",
        "patterns": [r"muffled", r"distorted audio", r"crackl(?:e|ing) audio"],
    },
    # ---- boot ----
    {
        "key": "no-boot", "label": "Won't boot",
        "tags": ["boot"], "models": ["A500","A1200","A2000","A3000","A4000","CD32"],
        "description": "Power LED lights but no Workbench appears. Could be ROM, Kickstart, CPU, or chipset.",
        "patterns": [r"won'?t boot", r"no boot", r"dead board", r"hangs at"],
    },
    {
        "key": "boot-loop", "label": "Boot loop / resets",
        "tags": ["boot","power"], "models": ["A500","A1200","A2000"],
        "description": "Repeatedly resets during early boot. Reset line, watchdog, or unstable rail.",
        "patterns": [r"boot loop", r"keeps reset(?:ting)?", r"resets during boot"],
    },
    {
        "key": "no-chime", "label": "No boot chime / no Workbench hand",
        "tags": ["boot","video"], "models": ["A500","A2000"],
        "description": "Power on yields nothing — no insert-disk hand, no chime. Bad CPU, ROM, or Gary glue.",
        "patterns": [r"no (?:boot )?chime", r"no insert disk", r"no workbench hand"],
    },
    # ---- IO / drives ----
    {
        "key": "no-floppy", "label": "Floppy drive doesn't respond",
        "tags": ["io","floppy"], "models": ["A500","A1200","A2000"],
        "description": "Drive LED stays off or won't seek. Paula audio/floppy channel, drive control signals, or 23-pin cable.",
        "patterns": [r"floppy (?:drive)? (?:dead|broken|won'?t)", r"no floppy", r"drive (?:doesn'?t|won'?t) (?:read|spin|seek)"],
    },
    {
        "key": "no-ide", "label": "IDE / CF not detected",
        "tags": ["io","storage"], "models": ["A600","A1200","A4000"],
        "description": "Gayle/IDE controller not enumerating attached storage. Usually data line shorts, bad pull-ups, or Gayle damage.",
        "patterns": [r"\bIDE\b.*(?:not|doesn'?t).*(?:detect|see|find)", r"no (?:IDE|HDD|CF)", r"hd not detected"],
    },
    {
        "key": "dead-keyboard", "label": "Keyboard not responding",
        "tags": ["input","io"], "models": ["A500","A1200","A4000"],
        "description": "Caps Lock LED ok or scroll-rolling; no keys reach OS. CIA Even (8520) keyboard data lines or membrane.",
        "patterns": [r"keyboard (?:dead|not work|doesn'?t)", r"no keyboard", r"key(?:board)? rolls? scroll lock"],
    },
    {
        "key": "no-mouse", "label": "Mouse port unresponsive",
        "tags": ["input","io"], "models": ["A500","A1200","A2000"],
        "description": "Mouse won't move. Quadrature decode in Paula or 8520 CIA.",
        "patterns": [r"mouse (?:not work|doesn'?t|dead)", r"no mouse"],
    },
    {
        "key": "no-serial", "label": "Serial port doesn't transmit",
        "tags": ["io"], "models": ["A500","A1200","A2000"],
        "description": "Paula UART. Receiver may work even when TX is gone.",
        "patterns": [r"serial (?:not|broken|doesn'?t)", r"no (?:serial|RS-?232)"],
    },
    # ---- memory ----
    {
        "key": "chipmem-fault", "label": "Chip RAM failure",
        "tags": ["memory"], "models": ["A500","A2000","A3000","A4000"],
        "description": "DiagROM or AmigaTestKit reports chip RAM errors. SIMM seat, DRAM chip, or Agnus address lines.",
        "patterns": [r"chip ?mem", r"chip ?RAM (?:fail|error|bad)"],
    },
    {
        "key": "fastmem-fault", "label": "Fast RAM failure",
        "tags": ["memory"], "models": ["A3000","A4000"],
        "description": "Reported in fast RAM range. Ramsey, SIMM seating, or socket continuity.",
        "patterns": [r"fast ?mem", r"fast ?RAM (?:fail|error|bad)"],
    },
    # ---- power / hardware ----
    {
        "key": "battery-leak", "label": "Battery leakage damage",
        "tags": ["hardware","corrosion"], "models": ["A2000","A3000","A4000"],
        "description": "Varta NiCd has leaked alkaline electrolyte over Buster, Agnus, and surrounding tracks.",
        "patterns": [r"battery (?:leak|leakage|corrosion)", r"varta", r"green crystals?", r"battery (?:damage|spillage)"],
    },
    {
        "key": "cap-rot", "label": "Capacitor leakage (cap rot)",
        "tags": ["hardware","corrosion"], "models": ["A1200","A4000","CD32"],
        "description": "Surface-mount electrolytics have leaked. Etched tracks under the cap pads, audio + IO faults common.",
        "patterns": [r"cap (?:rot|leak)", r"(?:smd|surface[- ]mount) cap(?:acitor)?s? leak"],
    },
    {
        "key": "no-power", "label": "No power",
        "tags": ["power"], "models": ["A500","A1200","A2000","A4000"],
        "description": "PSU dead, fuse open, or short on +5V/+12V rail.",
        "patterns": [r"no power", r"power led off", r"dead (?:board|machine)\b"],
    },
    {
        "key": "blown-fuse", "label": "Blown fuse",
        "tags": ["power"], "models": ["A500","A1200","A2000","A4000"],
        "description": "F1 (or marked F-prefix on the mainboard) is open. Almost always a downstream short.",
        "patterns": [r"blown fuse", r"fuse (?:open|blown)"],
    },
    # ---- chipset specific ----
    {
        "key": "buster-fault", "label": "Buster Zorro arbiter fault",
        "tags": ["expansion","chipset"], "models": ["A2000","A3000"],
        "description": "Zorro card insertion crashes or DMA misbehaves. Buster arbiter or Bridgette.",
        "patterns": [r"\bbuster\b", r"zorro (?:card|crash)"],
    },
    {
        "key": "agnus-fault", "label": "Agnus DMA fault",
        "tags": ["chipset"], "models": ["A500","A2000","A3000"],
        "description": "Blitter or copper misbehaves; chip address generation suspect.",
        "patterns": [r"\bagnus\b", r"blitter (?:fail|hang)"],
    },
    {
        "key": "denise-fault", "label": "Denise video fault",
        "tags": ["video","chipset"], "models": ["A500","A2000"],
        "description": "Wrong palette, missing colour planes, copper-list corruption.",
        "patterns": [r"\bdenise\b"],
    },
    {
        "key": "paula-fault", "label": "Paula audio/IO fault",
        "tags": ["audio","io","chipset"], "models": ["A500","A1200","A2000","A4000"],
        "description": "Audio + floppy + serial originate at Paula — failures cluster.",
        "patterns": [r"\bpaula\b"],
    },
    {
        "key": "gayle-fault", "label": "Gayle IDE/PCMCIA fault",
        "tags": ["io","chipset"], "models": ["A600","A1200"],
        "description": "IDE chip select, PCMCIA pin wiggle, or watchdog reset path.",
        "patterns": [r"\bgayle\b"],
    },
    {
        "key": "ramsey-fault", "label": "Ramsey DRAM controller fault",
        "tags": ["memory","chipset"], "models": ["A3000","A4000"],
        "description": "Fast SIMM access path. Often reseat fixes; replace if not.",
        "patterns": [r"\bramsey\b"],
    },
    # ---- misc ----
    {
        "key": "overheating", "label": "Overheating / thermal shutdown",
        "tags": ["thermal","power"], "models": ["A1200","A4000"],
        "description": "Board reaches thermal limit; CPU clock skew or regulator failure.",
        "patterns": [r"overheat", r"thermal", r"too hot"],
    },
    {
        "key": "intermittent", "label": "Intermittent fault",
        "tags": ["misc"], "models": ["A500","A1200","A2000","A4000"],
        "description": "Behaviour depends on temperature, time-since-power-on, or knocking the board. Solder joint, socket continuity, or marginal chip.",
        "patterns": [r"intermittent", r"sometimes works", r"warms up"],
    },
]


def run(g: Gravel) -> None:
    print(f"symptoms: upserting {len(SYMPTOMS)} taxonomy entries")
    # Pre-compute embeddings off the descriptions.
    descs = [s["description"] for s in SYMPTOMS]
    vecs = embed_many(descs, log_every=10)
    for sym, vec in zip(SYMPTOMS, vecs):
        fields = {
            "key": sym["key"],
            "label": sym["label"],
            "description": sym["description"],
            "tags": sym["tags"],
            "models": sym["models"],
            "embedding": vec,
        }
        g.upsert_node("Symptom", fields)
        # manifests edges
        for m in sym["models"]:
            try:
                g.upsert_edge("manifests", ("Symptom", sym["key"]), ("Model", m))
            except Exception:
                pass

    # ---- regex tag Documents ----
    if not DB.exists():
        print("symptoms: knowledge.sqlite missing — skipping doc tagging")
        return

    compiled = {
        s["key"]: [re.compile(p, re.I) for p in s["patterns"]] for s in SYMPTOMS
    }
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT s.id, s.text, src.name AS source_name FROM sections s JOIN sources src ON src.id = s.source_id"
    ).fetchall()
    tagged = 0
    for row in rows:
        doc_key = f"{row['source_name']}:{row['id']}"
        for sym_key, patterns in compiled.items():
            if any(p.search(row["text"] or "") for p in patterns):
                try:
                    g.upsert_edge(
                        "mentions_symptom",
                        ("Document", doc_key),
                        ("Symptom", sym_key),
                    )
                    tagged += 1
                except Exception:
                    pass

    s = g.stats()["nodes"]
    print(
        f"symptoms: done. Symptom={s['Symptom']} mentions_symptom+={tagged} "
        f"(across {len(rows)} sections)"
    )


if __name__ == "__main__":
    run(wait_for())
