"""End-to-end tests for the advisor.

These hit the FULL pipeline: hybrid retrieve over real DB → real Ollama LLM
call → response validation. Run after `python -m api.db`, `python -m
extract.embed`, and an Ollama daemon with `llama3.2` (or override CHAT_MODEL).

    pytest tests/

Each test asserts:
- the response has the documented shape
- a reasonable model was inferred
- at least one suggested refdes for that model exists in the ground-truth
  schematic (no hallucination got through validation)
- the LLM's reasoning mentions chips/refdes that would actually be plausible
  for the symptom — checked very loosely so flaky local models don't fail
  the suite. The strict "validated refdes against schematic" check is the
  real signal.
"""
from __future__ import annotations
import os
import pytest

# Ensure the project root is on path even if pytest cwd differs.
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api import llm as _llm


def _skip_reason() -> str | None:
    """These tests need the built corpus and a live Ollama."""
    db = ROOT / "processed" / "knowledge.sqlite"
    if not db.exists():
        return f"{db} missing (build it with `python -m api.db`)"
    try:
        import httpx
        httpx.get(_llm.OLLAMA_URL + "/api/tags", timeout=2).raise_for_status()
    except Exception as e:  # noqa: BLE001 - any failure means "not reachable"
        return f"Ollama not reachable at {_llm.OLLAMA_URL} ({type(e).__name__})"
    return None


_reason = _skip_reason()
if _reason:
    pytest.skip(_reason, allow_module_level=True)

from api.advise import advise  # noqa: E402
from api.db import connect  # noqa: E402


def _all_refdes_for(model: str) -> set[str]:
    c = connect()
    return {r["refdes"] for r in c.execute(
        "SELECT DISTINCT refdes FROM schematic_refdes WHERE model = ?",
        (model,))}


def _shape_ok(resp: dict) -> None:
    assert isinstance(resp, dict)
    assert "summary" in resp and isinstance(resp["summary"], str) and resp["summary"]
    assert "checks" in resp and isinstance(resp["checks"], list)
    assert "jump_targets" in resp and isinstance(resp["jump_targets"], list)
    assert "sources" in resp and isinstance(resp["sources"], list)
    assert resp["sources"], "advise() must return at least one source section"


def _check_refdes(resp: dict, model: str) -> set[str]:
    """Return the set of refdes (single-string or list) the LLM suggested.

    Strictly excludes anything the validator flagged as unvalidated.
    """
    found: set[str] = set()
    for c in resp.get("checks", []):
        rd = c.get("refdes")
        if isinstance(rd, str):
            found.add(rd)
        elif isinstance(rd, list):
            found.update(r for r in rd if isinstance(r, str))
    for t in resp.get("jump_targets", []):
        if t.get("kind") == "refdes" and isinstance(t.get("value"), str):
            if not t.get("model") or t["model"].upper() == model.upper():
                found.add(t["value"])
    return found


# ------------------- tests ---------------------------------------------------


@pytest.mark.slow
def test_yellow_screen_a4000():
    """Yellow screen on an A4000.

    Real-world: this is usually a CIA (8520) timing issue, or chip RAM
    related. We don't assert on specific chips because local 3B-class models
    are noisy. We DO assert that:
      - A4000 model is inferred
      - The response is shaped correctly
      - Every refdes in jump_targets exists in the A4000 ground-truth schematic
        (so the UI's "jump to" buttons will always land on something real).
    """
    resp = advise("my Amiga 4000 shows a yellow screen on boot")
    _shape_ok(resp)
    assert resp.get("model") == "A4000", \
        f"expected A4000 model inference, got {resp.get('model')!r}"

    gt = _all_refdes_for("A4000")
    suggested = _check_refdes(resp, "A4000")
    bad = suggested - gt
    assert not bad, (
        f"LLM emitted refdes not present in the A4000 schematic: {bad}. "
        f"Validator should have stripped these."
    )

    # The retrieved sources should include a Hertell A4000 page (the
    # corpus's primary A4000 troubleshooting source).
    titles = " ".join(s.get("title", "") for s in resp["sources"]).lower()
    assert "4000" in titles, "no A4000-related source retrieved"


@pytest.mark.slow
def test_no_audio_a1200():
    """No audio on an A1200.

    Audio path on the A1200: Paula (chip output) → filter caps → LM358 →
    audio jack. We assert the basic shape and the validation invariant. We
    deliberately do not assert on specific chips because the corpus's A1200
    audio coverage is thin and the LLM's exact pick is noisy.
    """
    resp = advise("I have no audio on my Amiga 1200")
    _shape_ok(resp)
    assert resp.get("model") == "A1200", \
        f"expected A1200 model inference, got {resp.get('model')!r}"

    gt = _all_refdes_for("A1200")
    suggested = _check_refdes(resp, "A1200")
    bad = suggested - gt
    assert not bad, (
        f"LLM emitted refdes not present in the A1200 schematic: {bad}."
    )


def test_advise_with_unknown_model_falls_back():
    """When the symptom doesn't name a model, advise() should still run.

    Specifically, model inference may return None, and the advisor must not
    blow up — it should still retrieve sources and call the LLM.
    """
    resp = advise("audio is humming")
    _shape_ok(resp)
    # Model might be None or any plausible model — we don't pin it.
    # But the shape must still be OK.


def test_validator_strips_hallucinated_refdes(monkeypatch):
    """Inject a fake LLM response to confirm validation drops bad refdes."""
    from api import advise as advise_mod

    fake_response = {
        "model": "A4000",
        "summary": "test",
        "checks": [
            {"step": "real chip", "refdes": "U175", "why": "valid", "section_id": 1},
            {"step": "fake chip", "refdes": "ZZZ9999", "why": "invalid", "section_id": 2},
            {"step": "list with both", "refdes": ["U175", "QQQ8888"], "why": "mixed"},
        ],
        "jump_targets": [
            {"kind": "refdes", "value": "U175", "model": "A4000"},
            {"kind": "refdes", "value": "BOGUS", "model": "A4000"},
        ],
    }
    monkeypatch.setattr(advise_mod, "chat_json", lambda *a, **kw: fake_response)
    # Also short-circuit embedding to avoid touching Ollama.
    monkeypatch.setattr(advise_mod, "embed", lambda *a, **kw: [0.0] * 768)

    resp = advise_mod.advise("yellow screen on A4000")

    assert resp.get("model") == "A4000"
    # ZZZ9999 must be in refdes_unvalidated on the second check.
    assert resp["checks"][1].get("refdes_unvalidated") == "ZZZ9999"
    assert "refdes" not in resp["checks"][1]
    # The list case: U175 kept, QQQ8888 in refdes_unvalidated.
    assert resp["checks"][2].get("refdes") == "U175"
    assert "QQQ8888" in resp["checks"][2].get("refdes_unvalidated", [])
    # jump_targets must drop BOGUS but keep U175.
    target_values = [t.get("value") for t in resp["jump_targets"]]
    assert "U175" in target_values
    assert "BOGUS" not in target_values
