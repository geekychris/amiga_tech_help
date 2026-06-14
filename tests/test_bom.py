"""Unit tests for extract.bom.

Mechanical parser tests — no network, no SQLite, no LLM. Fixtures are
tiny snippets of KiCad sexpr written inline so the test file is
self-contained.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from extract import bom


# ----- KiCad 6+ schematic parsing --------------------------------------------

KICAD6_SCH_SIMPLE = """
(kicad_sch (version 20231120) (generator eeschema)

  (symbol (lib_id "Device:C") (at 100 50 0) (unit 1) (in_bom yes) (on_board yes)
    (property "Reference" "C901" (at 100 45 0) (effects (font (size 1.27 1.27))))
    (property "Value"     "100nF" (at 100 55 0) (effects (font (size 1.27 1.27))))
    (property "Footprint" "Capacitor_SMD:C_0805_2012Metric"
              (at 100 60 0) (effects (font (size 1.27 1.27))))
  )

  (symbol (lib_id "MCU:MC68000") (at 200 100 0)
    (property "Reference" "U175" (at 200 95 0))
    (property "Value"     "MC68000FN16" (at 200 105 0))
    (property "Footprint" "Package_LCC:PLCC-68" (at 200 110 0))
  )
)
"""

KICAD6_SCH_NO_VALUE = """
(kicad_sch
  (symbol
    (property "Reference" "TP1" (at 0 0 0))
    (property "Value"     "" (at 0 0 0))
  )
)
"""

KICAD6_SCH_POWER_HIDDEN = """
(kicad_sch
  (symbol (lib_id "power:GND")
    (property "Reference" "#PWR01" (at 0 0 0))
    (property "Value"     "GND" (at 0 0 0))
  )
  (symbol (lib_id "Device:R")
    (property "Reference" "R207" (at 0 0 0))
    (property "Value"     "47" (at 0 0 0))
    (property "Footprint" "R_0805" (at 0 0 0))
  )
)
"""


def test_parses_kicad6_property_block():
    out = bom.parse_schematic(KICAD6_SCH_SIMPLE)
    assert set(out.keys()) == {"C901", "U175"}
    assert out["C901"] == {
        "value":     "100nF",
        "footprint": "Capacitor_SMD:C_0805_2012Metric",
    }
    assert out["U175"] == {
        "value":     "MC68000FN16",
        "footprint": "Package_LCC:PLCC-68",
    }


def test_kicad6_missing_value_yields_empty_string():
    out = bom.parse_schematic(KICAD6_SCH_NO_VALUE)
    assert "TP1" in out
    assert out["TP1"]["value"] == ""
    assert out["TP1"]["footprint"] == ""


def test_kicad6_skips_power_pseudo_refdes():
    """#PWR01 / #GND / etc. are pseudo-refdes for power pins. Drop them."""
    out = bom.parse_schematic(KICAD6_SCH_POWER_HIDDEN)
    assert "R207" in out
    assert not any(k.startswith("#") for k in out)


# ----- Legacy KiCad 5 schematic parsing --------------------------------------

KICAD5_SCH = """\
EESchema Schematic File Version 4
...
$Comp
L MCU:MC68000 U1
U 1 1 5F123456
P 4000 3500
F 0 "U1" H 4000 5400 50  0000 C CNN
F 1 "Paula" H 4000 5300 50  0000 C CNN
F 2 "Package_LCC:PLCC-68" H 4000 5200 50  0000 C CNN
F 3 "" H 4000 3500 50  0000 C CNN
$EndComp
$Comp
L Device:C C443
U 1 1 5F654321
P 2000 1500
F 0 "C443" H 2050 1600 50  0000 C CNN
F 1 "47pF" H 2050 1400 50  0000 C CNN
$EndComp
"""


def test_parses_kicad5_legacy_comp():
    out = bom.parse_schematic(KICAD5_SCH)
    assert "U1" in out
    assert out["U1"] == {"value": "Paula", "footprint": "Package_LCC:PLCC-68"}
    # C443 has no F 2 line — footprint stays empty.
    assert out["C443"] == {"value": "47pF", "footprint": ""}


# ----- PCB parsing -----------------------------------------------------------

KICAD_PCB_FRAGMENT = """
(kicad_pcb (version 20241229) (generator pcbnew)
  (footprint "Capacitor_SMD:C_0805_2012Metric"
    (at 100 50 0)
    (property "Reference" "C901" (at 0 0))
    (property "Value"     "100nF" (at 0 0))
  )
  (footprint "TestPoint:TestPoint_Pad_D1.0mm"
    (at 30 30 0)
    (property "Reference" "TP1" (at 0 0))
    (property "Value"     "VCC" (at 0 0))
  )
)
"""


def test_parses_pcb_footprint_block():
    out = bom.parse_pcb(KICAD_PCB_FRAGMENT)
    assert set(out) == {"C901", "TP1"}
    assert out["C901"]["footprint"] == "Capacitor_SMD:C_0805_2012Metric"
    assert out["TP1"]["value"] == "VCC"
    assert out["TP1"]["footprint"] == "TestPoint:TestPoint_Pad_D1.0mm"


# KiCad 6 (version ≤ 20221018) stores reference + value as fp_text fields,
# not as (property ...) blocks. amiga2000-rev6.2 is this shape.
KICAD_PCB_LEGACY_FP_TEXT = """
(kicad_pcb (version 20221018)
  (footprint "Package_DIP:DIP-40" locked (layer "F.Cu")
    (at 100 50)
    (fp_text reference "U175" (at 0 0) (layer "F.SilkS"))
    (fp_text value "MC68000" (at 0 0) (layer "F.Fab"))
  )
  (footprint "Resistor_THT:R" locked (layer "F.Cu")
    (at 200 100)
    (fp_text reference "R230" (at 0 0) (layer "F.SilkS"))
    (fp_text value "360" (at 0 0) (layer "F.Fab"))
  )
)
"""


def test_parses_kicad6_legacy_fp_text_in_pcb():
    """KiCad 6 (≤ 2022-10) writes (fp_text reference "...") not (property
    "Reference" "..."). parse_pcb must fall back."""
    out = bom.parse_pcb(KICAD_PCB_LEGACY_FP_TEXT)
    assert set(out) == {"U175", "R230"}
    assert out["U175"]["value"] == "MC68000"
    assert out["U175"]["footprint"] == "Package_DIP:DIP-40"
    assert out["R230"]["value"] == "360"
    assert out["R230"]["footprint"] == "Resistor_THT:R"


# ----- Merge semantics -------------------------------------------------------

def test_merge_schematic_first_pcb_fills_footprint():
    """Schematic missing footprint, PCB supplies it."""
    target: dict[str, dict] = {}
    sch = {"C901": {"value": "100nF", "footprint": ""}}
    pcb = {"C901": {"value": "100nF", "footprint": "C_0805"}}
    bom.merge_into(target, sch, sheet="audio", source="sch")
    bom.merge_into(target, pcb, sheet=None,   source="pcb")
    assert target["C901"] == {
        "value":     "100nF",
        "footprint": "C_0805",          # filled in from PCB
        "sheet":     "audio",           # kept from initial schematic merge
        "source":    "sch",             # primary source label kept
    }


def test_merge_pcb_only_refdes_added_with_pcb_source():
    """A refdes that only appears in the PCB (e.g. a hand-placed test point)
    still gets added to the BOM, marked source='pcb'."""
    target: dict[str, dict] = {}
    pcb = {"TP1": {"value": "VCC", "footprint": "TestPoint"}}
    bom.merge_into(target, pcb, sheet=None, source="pcb")
    assert target["TP1"]["source"] == "pcb"
    assert target["TP1"]["sheet"] is None


def test_merge_does_not_clobber_existing_value():
    """Schematic-supplied value wins over an empty PCB value."""
    target = {"R1": {"value": "47Ω", "footprint": "R_0805",
                     "sheet": "audio", "source": "sch"}}
    bom.merge_into(target, {"R1": {"value": "", "footprint": "R_0805"}},
                   sheet=None, source="pcb")
    assert target["R1"]["value"] == "47Ω"


# ----- HTTP endpoints -------------------------------------------------------

@pytest.fixture
def client_with_bom(tmp_path, monkeypatch):
    """A TestClient that points server._load_bom() at a fixture file
    and bypasses the auth middleware by stubbing _get_current_user.

    Avoids touching real processed/bom.json — keeps the test hermetic.
    """
    from api import server as srv

    fixture = tmp_path / "bom.json"
    fixture.write_text(json.dumps({
        "ramixx500": {
            "C901": {"value": "100nF", "footprint": "C_0805",
                     "sheet": "audio", "source": "sch"},
            "U175": {"value": "MC68000FN16", "footprint": "PLCC68",
                     "sheet": "cpu", "source": "sch"},
        },
    }))

    monkeypatch.setattr(srv, "_load_bom",
                        lambda: json.loads(fixture.read_text()))
    # Bypass the auth gate: every request looks like a logged-in admin.
    # _get_current_user is what the middleware consults.
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "test-admin",
                                     "is_admin": True, "is_active": True})

    return TestClient(srv.app)


def test_bom_board_returns_full_dict(client_with_bom):
    r = client_with_bom.get("/api/bom/ramixx500")
    assert r.status_code == 200
    d = r.json()
    assert d["board"] == "ramixx500"
    assert d["count"] == 2
    assert set(d["refdes"]) == {"C901", "U175"}


def test_bom_board_404_for_unknown_board(client_with_bom):
    r = client_with_bom.get("/api/bom/no-such-board")
    assert r.status_code == 404


def test_bom_refdes_returns_one_entry(client_with_bom):
    r = client_with_bom.get("/api/bom/ramixx500/C901")
    assert r.status_code == 200
    d = r.json()
    assert d["board"] == "ramixx500"
    assert d["refdes"] == "C901"
    assert d["value"] == "100nF"
    assert d["footprint"] == "C_0805"
    assert d["sheet"] == "audio"
    assert d["source"] == "sch"


def test_bom_refdes_404_for_unknown_refdes(client_with_bom):
    r = client_with_bom.get("/api/bom/ramixx500/XYZ99")
    assert r.status_code == 404


def test_bom_refdes_is_case_insensitive(client_with_bom):
    r = client_with_bom.get("/api/bom/ramixx500/u175")
    assert r.status_code == 200
    assert r.json()["refdes"] == "U175"


def test_bom_returns_404_for_unknown_board_via_refdes(client_with_bom):
    r = client_with_bom.get("/api/bom/no-such-board/C901")
    assert r.status_code == 404
