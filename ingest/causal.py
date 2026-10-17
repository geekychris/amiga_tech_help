"""Hand-curated causal mini-graph.

Encodes the "this kind of thing causes that kind of failure, here's
how to test, here's how to replace" chains that are scattered across
hundreds of forum posts but never structured. This is the highest-
yield input to the LLM advisor.

Schema:
  EVENTS         — root causes (battery leak, cap rot, ESD …).
  TESTS          — concrete diagnostic procedures.
  REPLACEMENTS   — concrete fixes.
  CHAINS         — list of cause-effect tuples:
                     (symptom_key, chip_keys, event_keys,
                      test_keys, replacement_keys, model_keys)
"""

from __future__ import annotations

from typing import Dict, List

from .client import Gravel, wait_for

EVENTS: List[Dict] = [
    {"key": "battery-leak", "label": "Onboard battery leak",
     "description": "The Varta NiCd clock battery leaks alkaline electrolyte across nearby tracks and pads. A2000/A3000/A4000."},
    {"key": "cap-rot", "label": "Surface-mount cap rot",
     "description": "Through-hole and SMD electrolytics dry out and leak. A1200, A4000, CD32 — and any board old enough."},
    {"key": "psu-spike", "label": "PSU spike / overvoltage",
     "description": "Failing PSU sends +12V or unregulated rail into +5V logic, taking out chipset or DRAM."},
    {"key": "esd-event", "label": "ESD event",
     "description": "Static discharge through CIA / serial / joystick port damages I/O silicon."},
    {"key": "thermal-stress", "label": "Long-term thermal stress",
     "description": "Years of A1200/A4000 running hot without ventilation degrades solder joints and electrolytics."},
    {"key": "physical-impact", "label": "Physical drop / impact",
     "description": "Drop or rough shipping cracks PGA pads or breaks SIMM/PLCC sockets."},
    {"key": "bad-mod-install", "label": "Bad modification install",
     "description": "Botched accelerator / Buster swap / Kickstart switcher creates lifted pads or shorts."},
]

TESTS: List[Dict] = [
    {"key": "test-agnus-7mhz", "label": "Scope Agnus colour-clock pin",
     "description": "Scope on Agnus colour clock pin should show clean 7.16 MHz. Distorted or absent → Agnus or its decoupling caps.",
     "equipment": ["oscilloscope"]},
    {"key": "test-paula-audio", "label": "Tone test via Paula",
     "description": "Run AudioTest from Workbench. Channels with no tone → Paula filter, LM833, or DC-block cap.",
     "equipment": ["software"]},
    {"key": "test-denise-rgb", "label": "Probe Denise RGB output",
     "description": "Scope on Denise R/G/B pins. Stuck high or low → Denise dead, video buffer R-pack open, or socket continuity.",
     "equipment": ["oscilloscope"]},
    {"key": "test-cia-keyboard", "label": "Probe CIA keyboard lines",
     "description": "Scope on CIA-A keyboard data + clock during key press. No transitions → 8520, membrane connector, or pull-ups.",
     "equipment": ["oscilloscope"]},
    {"key": "test-buster-arbiter", "label": "Buster bus arbitration test",
     "description": "Insert known-good Zorro card. If DMA hangs or BERR fires → Buster, Bridgette, or terminator chain.",
     "equipment": ["zorro-card"]},
    {"key": "test-ramsey-fastmem", "label": "Ramsey + SIMM seat test",
     "description": "Reseat SIMMs in known-good order; run AmigaTestKit fast RAM test. If still fails → Ramsey or socket continuity.",
     "equipment": ["software","simm"]},
    {"key": "test-gayle-ide", "label": "Gayle IDE bus probe",
     "description": "Scope on Gayle IDE data + control lines during boot enumeration. Floating or stuck → Gayle damage or buffer chips.",
     "equipment": ["oscilloscope"]},
    {"key": "test-diagrom", "label": "Run DiagROM",
     "description": "Boot DiagROM and inspect chip RAM, fast RAM, custom-chip register reports.",
     "equipment": ["diagrom"]},
    {"key": "test-amigatestkit", "label": "Run AmigaTestKit",
     "description": "Boot AmigaTestKit. Memory, CIA, Paula tests pinpoint the failing subsystem.",
     "equipment": ["software"]},
    {"key": "test-visual-corrosion", "label": "Visual + UV inspection for corrosion",
     "description": "Under UV light, alkaline residue fluoresces. Trace continuity across each suspect track with multimeter.",
     "equipment": ["uv-light","multimeter"]},
    {"key": "test-psu-rails", "label": "Measure +5/+12 PSU rails under load",
     "description": "Multimeter on +5V and +12V at the floppy connector. Drift > 5% or ripple > 100mV → PSU.",
     "equipment": ["multimeter"]},
    {"key": "test-rom-checksum", "label": "Verify Kickstart ROM checksum",
     "description": "Pull and image the Kickstart EPROMs; compare checksum to known release. Mismatch → bad ROM or socket.",
     "equipment": ["eprom-programmer"]},
]

REPLACEMENTS: List[Dict] = [
    {"key": "replace-fat-agnus", "label": "Socket and replace Fat Agnus",
     "description": "Desolder original Fat Agnus, fit PLCC84 socket, install known-good 8372A.",
     "part_number": "8372A"},
    {"key": "replace-paula", "label": "Replace Paula",
     "description": "Pull 48-pin DIP Paula, fit socket if not present, install known-good 8364.",
     "part_number": "8364"},
    {"key": "replace-denise", "label": "Replace Denise / Super Denise",
     "description": "DIP48; swap to a Super Denise if board is ECS-capable.",
     "part_number": "8373"},
    {"key": "replace-cia", "label": "Replace 8520 CIA",
     "description": "Both 8520 CIAs are pin-compatible. Swap to isolate which channel is failing.",
     "part_number": "8520"},
    {"key": "replace-buster", "label": "Replace Buster",
     "description": "PLCC52; socket the part if not socketed.",
     "part_number": "Buster"},
    {"key": "replace-ramsey", "label": "Replace Ramsey",
     "description": "PLCC68. Common A3000/A4000 failure path.",
     "part_number": "Ramsey"},
    {"key": "replace-gayle", "label": "Replace Gayle",
     "description": "PLCC84. Hot-air rework needed; gentle process.",
     "part_number": "Gayle"},
    {"key": "replace-battery", "label": "Remove battery, install supercap",
     "description": "Cut out the Varta. Clean alkaline residue with white vinegar; isopropyl; re-flow corroded vias.",
     "part_number": "supercap"},
    {"key": "replace-smd-caps", "label": "Recap all SMD electrolytics",
     "description": "Pull every SMD electrolytic; replace with tantalum / polymer of matching value.",
     "part_number": "kit-recap-amiga"},
    {"key": "replace-psu", "label": "Replace PSU",
     "description": "Original A500/A2000 PSUs are now elderly; modern bench PSU or aftermarket replacement.",
     "part_number": "psu-modern"},
    {"key": "replace-kickstart-rom", "label": "Burn / install correct Kickstart ROM",
     "description": "Burn 27C400 EPROMs (or use TF328) to a known-good Kickstart image.",
     "part_number": "kickstart-rom"},
]

# (symptom_key, chips, events, tests, replacements, models)
CHAINS: List[tuple] = [
    # Battery leak on A2000/A3000/A4000 destroys DMA paths → green/yellow screen.
    (
        "green-screen",
        ["8372A","BUSTER"], ["battery-leak"],
        ["test-visual-corrosion","test-diagrom","test-agnus-7mhz"],
        ["replace-battery","replace-fat-agnus"],
        ["A2000"],
    ),
    (
        "yellow-screen",
        ["RAMSEY","BUSTER","FAT_GARY"], ["battery-leak","psu-spike"],
        ["test-visual-corrosion","test-diagrom","test-ramsey-fastmem"],
        ["replace-battery","replace-ramsey"],
        ["A3000","A4000"],
    ),
    # No audio = Paula or filter cap rot
    (
        "no-audio",
        ["8364"], ["cap-rot"],
        ["test-paula-audio","test-diagrom"],
        ["replace-smd-caps","replace-paula"],
        ["A500","A1200","A2000","A4000"],
    ),
    (
        "muffled-audio",
        ["8364"], ["cap-rot"],
        ["test-paula-audio"],
        ["replace-smd-caps"],
        ["A1200","A4000"],
    ),
    # Cap rot under audio path = corrosion → garbled video too on A1200
    (
        "garbled-display",
        ["8362","8373","4203"], ["cap-rot"],
        ["test-denise-rgb","test-diagrom"],
        ["replace-smd-caps","replace-denise"],
        ["A500","A1200"],
    ),
    # Floppy ↔ Paula
    (
        "no-floppy",
        ["8364"], ["cap-rot"],
        ["test-amigatestkit"],
        ["replace-paula"],
        ["A500","A1200","A2000"],
    ),
    # Keyboard = CIA-A (8520 even)
    (
        "dead-keyboard",
        ["8520"], ["esd-event","cap-rot"],
        ["test-cia-keyboard"],
        ["replace-cia"],
        ["A500","A1200","A4000"],
    ),
    # IDE / Gayle
    (
        "no-ide",
        ["FAT_CIA"], ["cap-rot","esd-event"],
        ["test-gayle-ide"],
        ["replace-gayle","replace-smd-caps"],
        ["A600","A1200"],
    ),
    # Buster bus
    (
        "buster-fault",
        ["BUSTER","BRIDGETTE"], ["psu-spike","bad-mod-install"],
        ["test-buster-arbiter"],
        ["replace-buster"],
        ["A2000","A3000"],
    ),
    # Chipmem fault
    (
        "chipmem-fault",
        ["8372A","8375"], ["battery-leak","physical-impact"],
        ["test-diagrom","test-amigatestkit"],
        ["replace-fat-agnus"],
        ["A500","A2000","A3000"],
    ),
    # Fast RAM
    (
        "fastmem-fault",
        ["RAMSEY"], ["physical-impact","thermal-stress"],
        ["test-ramsey-fastmem","test-amigatestkit"],
        ["replace-ramsey"],
        ["A3000","A4000"],
    ),
    # Won't boot — broad chain
    (
        "no-boot",
        ["68000","68EC020","68030","68040","GARY"], ["psu-spike","cap-rot","bad-mod-install"],
        ["test-diagrom","test-rom-checksum","test-psu-rails"],
        ["replace-kickstart-rom","replace-psu"],
        ["A500","A1200","A2000","A4000"],
    ),
    # Boot loop
    (
        "boot-loop",
        ["GARY","FAT_GARY"], ["cap-rot","psu-spike"],
        ["test-psu-rails","test-diagrom"],
        ["replace-smd-caps","replace-psu"],
        ["A500","A1200","A2000"],
    ),
    # No video
    (
        "no-video",
        ["8362","8373","4203"], ["esd-event","cap-rot"],
        ["test-denise-rgb"],
        ["replace-denise"],
        ["A500","A2000","A1200"],
    ),
    # Power problems
    (
        "no-power",
        [], ["psu-spike"],
        ["test-psu-rails"],
        ["replace-psu"],
        ["A500","A2000","A4000"],
    ),
    (
        "blown-fuse",
        [], ["psu-spike"],
        ["test-psu-rails"],
        ["replace-psu"],
        ["A500","A2000"],
    ),
    # Battery leak as its own symptom path (acknowledges visible damage)
    (
        "battery-leak",
        [], ["battery-leak"],
        ["test-visual-corrosion"],
        ["replace-battery"],
        ["A2000","A3000","A4000"],
    ),
    # Cap rot as visible symptom
    (
        "cap-rot",
        [], ["cap-rot"],
        ["test-visual-corrosion"],
        ["replace-smd-caps"],
        ["A1200","A4000","CD32"],
    ),
    # Denise specifically
    (
        "denise-fault",
        ["8362","8373"], ["esd-event"],
        ["test-denise-rgb"],
        ["replace-denise"],
        ["A500","A2000"],
    ),
    # Paula specifically
    (
        "paula-fault",
        ["8364"], ["cap-rot","esd-event"],
        ["test-paula-audio"],
        ["replace-paula"],
        ["A500","A1200","A2000","A4000"],
    ),
    # Agnus specifically
    (
        "agnus-fault",
        ["8372A","8375","8370","8361"], ["battery-leak","physical-impact"],
        ["test-agnus-7mhz","test-diagrom"],
        ["replace-fat-agnus"],
        ["A500","A2000","A3000"],
    ),
    # Gayle, Ramsey direct
    (
        "gayle-fault",
        ["FAT_CIA"], ["cap-rot"],
        ["test-gayle-ide"],
        ["replace-gayle"],
        ["A600","A1200"],
    ),
    (
        "ramsey-fault",
        ["RAMSEY"], ["thermal-stress","physical-impact"],
        ["test-ramsey-fastmem"],
        ["replace-ramsey"],
        ["A3000","A4000"],
    ),
]


def run(g: Gravel) -> None:
    print(f"causal: upserting {len(EVENTS)} Events, {len(TESTS)} Tests, "
          f"{len(REPLACEMENTS)} Replacements, {len(CHAINS)} cause chains")

    for ev in EVENTS:
        g.upsert_node("Event", ev)
    for t in TESTS:
        # Test has equipment as a tag field
        g.upsert_node("Test", {
            "key": t["key"], "label": t["label"],
            "description": t["description"],
            "equipment": t.get("equipment", []),
        })
    for r in REPLACEMENTS:
        g.upsert_node("Replacement", r)

    causes = events_e = diag = repl = 0
    for sym_key, chips, events, tests, replacements, models in CHAINS:
        for chip_key in chips:
            try:
                g.upsert_edge(
                    "caused_by",
                    ("Symptom", sym_key),
                    ("Chip", chip_key),
                    {"weight": 0.8},
                )
                causes += 1
            except Exception as e:
                print(f"  warn caused_by({sym_key} -> {chip_key}): {e}")
        for ev_key in events:
            try:
                g.upsert_edge(
                    "caused_by_event",
                    ("Symptom", sym_key),
                    ("Event", ev_key),
                    {"weight": 0.9},
                )
                events_e += 1
            except Exception as e:
                print(f"  warn caused_by_event({sym_key} -> {ev_key}): {e}")
        for t_key in tests:
            try:
                g.upsert_edge(
                    "diagnosed_by",
                    ("Symptom", sym_key),
                    ("Test", t_key),
                )
                diag += 1
            except Exception as e:
                print(f"  warn diagnosed_by({sym_key} -> {t_key}): {e}")
        for r_key in replacements:
            # `replaces` is Replacement -> Chip; for chains with no chip,
            # we still want the replacement reachable. Hook each
            # replacement to every chip in the chain.
            for chip_key in chips:
                try:
                    g.upsert_edge(
                        "replaces",
                        ("Replacement", r_key),
                        ("Chip", chip_key),
                    )
                    repl += 1
                except Exception as e:
                    print(f"  warn replaces({r_key} -> {chip_key}): {e}")

    s = g.stats()["nodes"]
    print(
        f"causal: done. Event={s['Event']} Test={s['Test']} Replacement={s['Replacement']} "
        f"caused_by+={causes} caused_by_event+={events_e} diagnosed_by+={diag} replaces+={repl}"
    )


if __name__ == "__main__":
    run(wait_for())
