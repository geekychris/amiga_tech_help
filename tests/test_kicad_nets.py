"""Unit tests for extract.kicad_nets + the /api/net + /api/connected endpoints
+ advise()'s net-context prompt augmentation."""
from __future__ import annotations
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from extract import kicad_nets


# ----- Parser ---------------------------------------------------------------

PCB_FRAGMENT = """
(kicad_pcb (version 20241229)
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (net 3 "AUDIO_L")

  (footprint "Package_DIP:DIP-40_W15.24mm"
    (property "Reference" "U400" (at 0 0))
    (pad "1"  thru_hole circle (at 0 0) (net 3 "AUDIO_L"))
    (pad "2"  thru_hole circle (at 0 0) (net 0 ""))
    (pad "3"  thru_hole circle (at 0 0) (net 1 "VCC"))
    (pad "40" thru_hole circle (at 0 0) (net 2 "GND"))
  )

  (footprint "Capacitor_SMD:C_0805"
    (property "Reference" "C443" (at 0 0))
    (pad "1" smd rect (at 0 0) (net 3 "AUDIO_L"))
    (pad "2" smd rect (at 0 0) (net 2 "GND"))
  )

  (footprint "Resistor_SMD:R_0805"
    (property "Reference" "R207" (at 0 0))
    (pad "1" smd rect (at 0 0) (net 3 "AUDIO_L"))
    (pad "2" smd rect (at 0 0) (net 2 "GND"))
  )

  (footprint "TestPoint:TestPoint"
    (property "Reference" "#PWR01" (at 0 0))
    (pad "1" smd rect (at 0 0) (net 1 "VCC"))
  )
)
"""


def test_parses_pcb_into_nets_and_by_refdes():
    rec = kicad_nets.parse_pcb(PCB_FRAGMENT)
    assert set(rec["by_refdes"]) == {"U400", "C443", "R207"}
    assert rec["by_refdes"]["U400"] == {
        "1": "AUDIO_L", "3": "VCC", "40": "GND",  # pad 2 is on net 0 ("") — dropped
    }
    assert "AUDIO_L" in rec["nets"]
    assert len(rec["nets"]["AUDIO_L"]) == 3   # U400 pin 1, C443 pin 1, R207 pin 1


def test_drops_empty_named_net_zero():
    rec = kicad_nets.parse_pcb(PCB_FRAGMENT)
    # No empty-string net key in either map.
    assert "" not in rec["nets"]
    # Pad 2 on U400 was net 0 ("") → not in U400's pad-map.
    assert "2" not in rec["by_refdes"]["U400"]


def test_skips_pseudo_power_refdes():
    rec = kicad_nets.parse_pcb(PCB_FRAGMENT)
    # `#PWR01` is a pseudo-refdes for power flags — drop.
    assert "#PWR01" not in rec["by_refdes"]


# KiCad 6 (≤ 20221018) used (fp_text reference "...") instead of
# (property "Reference" "..."). amiga2000-rev6.2 is this shape.
PCB_FRAGMENT_LEGACY_REF = """
(kicad_pcb (version 20221018)
  (net 0 "")
  (net 1 "GND")
  (net 7 "7MHZ")

  (footprint "Package:DIP-40" locked (layer "F.Cu")
    (at 100 50)
    (fp_text reference "U175" (at 0 0) (layer "F.SilkS"))
    (fp_text value "MC68000" (at 0 0) (layer "F.Fab"))
    (pad "1" thru_hole circle (at 0 0)
      (net 7 "7MHZ"))
    (pad "20" thru_hole circle (at 0 0)
      (net 1 "GND"))
  )
)
"""


def test_legacy_fp_text_reference_form_parses():
    """KiCad 6 (≤ 2022-10) writes (fp_text reference "U175"...) not the
    modern (property "Reference" "U175"...). The parser must handle both."""
    rec = kicad_nets.parse_pcb(PCB_FRAGMENT_LEGACY_REF)
    assert "U175" in rec["by_refdes"]
    assert rec["by_refdes"]["U175"] == {"1": "7MHZ", "20": "GND"}
    assert rec["nets"]["7MHZ"] == [{"refdes": "U175", "pad": "1"}]


# ----- HTTP endpoints --------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    """TestClient backed by a fake nets.json fixture."""
    fixture = tmp_path / "nets.json"
    fixture.write_text(json.dumps({
        "ramixx500": {
            "pcb_file": "kicad/ramixx500/Raemixx500.kicad_pcb",
            "nets": {
                "AUDIO_L": [
                    {"refdes": "U400", "pad": "1"},
                    {"refdes": "C443", "pad": "1"},
                    {"refdes": "R207", "pad": "1"},
                ],
                "VCC": [
                    {"refdes": "U400", "pad": "3"},
                ],
            },
            "by_refdes": {
                "U400": {"1": "AUDIO_L", "3": "VCC"},
                "C443": {"1": "AUDIO_L"},
                "R207": {"1": "AUDIO_L"},
            },
        },
    }))

    from api import server as srv
    monkeypatch.setattr(srv, "_load_nets",
                        lambda: json.loads(fixture.read_text()))
    monkeypatch.setattr(srv, "_get_current_user",
                        lambda req: {"id": 1, "username": "tester",
                                     "is_admin": True, "is_active": True})
    return TestClient(srv.app)


def test_api_net_lists_members(client):
    r = client.get("/api/net/ramixx500/AUDIO_L")
    assert r.status_code == 200
    d = r.json()
    assert d["count"] == 3
    refdes = {m["refdes"] for m in d["members"]}
    assert refdes == {"U400", "C443", "R207"}


def test_api_net_404_for_unknown(client):
    assert client.get("/api/net/ramixx500/BOGUS").status_code == 404
    assert client.get("/api/net/no-board/AUDIO_L").status_code == 404


def test_api_connected_returns_pinout_plus_neighbours(client):
    r = client.get("/api/connected/ramixx500/U400")
    assert r.status_code == 200
    d = r.json()
    assert d["pin_count"] == 2
    pins = {p["pad"]: p for p in d["pins"]}
    assert pins["1"]["net"] == "AUDIO_L"
    # connects_to should list C443 and R207, NOT U400 itself.
    cnames = {m["refdes"] for m in pins["1"]["connects_to"]}
    assert cnames == {"C443", "R207"}


def test_api_connected_case_insensitive(client):
    a = client.get("/api/connected/ramixx500/u400").json()
    b = client.get("/api/connected/ramixx500/U400").json()
    assert a["refdes"] == b["refdes"] == "U400"


def test_api_connected_404_for_unknown_refdes(client):
    assert client.get("/api/connected/ramixx500/ZZZ99").status_code == 404


# ----- advise() prompt augmentation -----------------------------------------

def test_refdes_in_query_extracts_up_to_ceiling():
    from api.advise import _refdes_in_query
    out = _refdes_in_query("U400 doesn't drive R207, U175 might be dead too. Also C443.", ceiling=3)
    assert out == ["U400", "R207", "U175"]


def test_refdes_in_query_uppercases_and_dedups():
    from api.advise import _refdes_in_query
    out = _refdes_in_query("u400 and U400 and Q123", ceiling=5)
    assert out == ["U400", "Q123"]


def test_net_context_for_model_with_nets_available(monkeypatch):
    """When the inferred model maps to a board we have nets for, the
    helper should return human-readable connectivity lines."""
    from api import advise as advise_mod

    monkeypatch.setattr(advise_mod, "_load_nets_db", lambda: {
        "ramixx500": {
            "pcb_file": "kicad/ramixx500/Raemixx500.kicad_pcb",
            "nets": {
                "AUDIO_L": [
                    {"refdes": "U400", "pad": "1"},
                    {"refdes": "C443", "pad": "1"},
                    {"refdes": "R207", "pad": "1"},
                ],
            },
            "by_refdes": {"U400": {"1": "AUDIO_L"}},
        },
    })
    monkeypatch.setattr(advise_mod, "_load_inventory", lambda: {
        "boards": [{"dir": "ramixx500", "model": "A500+"}],
    })

    lines = advise_mod._net_context_for("A500+", ["U400"])
    assert lines, "expected at least one net context line for U400"
    joined = " ".join(lines)
    assert "U400 pin 1 → AUDIO_L" in joined
    assert "C443 pin 1" in joined
    assert "R207 pin 1" in joined


def test_net_context_skips_when_loader_returns_empty(monkeypatch):
    from api import advise as advise_mod
    monkeypatch.setattr(advise_mod, "_load_nets_db", lambda: {})
    monkeypatch.setattr(advise_mod, "_load_inventory", lambda: {})
    assert advise_mod._net_context_for("A500", ["U400"]) == []


def test_net_context_for_unknown_model_empty():
    from api.advise import _net_context_for
    assert _net_context_for("ZZZZ", ["U400"]) == []


def test_net_context_for_empty_refdes_list():
    from api.advise import _net_context_for
    assert _net_context_for("A500", []) == []
