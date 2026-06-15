"""Tests for the affine fit / apply / invert / residuals utilities."""
from __future__ import annotations
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from extract import affine


# ---- fit_affine -----------------------------------------------------------

def test_identity_fit():
    """Identity map: source==target → matrix should be (1,0,0, 0,1,0)."""
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (1.0, 0.0, 1.0, 0.0),
               (0.0, 1.0, 0.0, 1.0)]
    m = affine.fit_affine(anchors)
    assert m[0] == pytest.approx(1.0, abs=1e-9)
    assert m[1] == pytest.approx(0.0, abs=1e-9)
    assert m[2] == pytest.approx(0.0, abs=1e-9)
    assert m[3] == pytest.approx(0.0, abs=1e-9)
    assert m[4] == pytest.approx(1.0, abs=1e-9)
    assert m[5] == pytest.approx(0.0, abs=1e-9)


def test_scale_and_translate():
    """Source in mm, target in pixels: scale ×10, translate by (50, 100)."""
    anchors = [(0.0, 0.0, 50.0, 100.0),
               (10.0, 0.0, 150.0, 100.0),
               (0.0, 10.0, 50.0, 200.0)]
    m = affine.fit_affine(anchors)
    # a=10, b=0, c=50, d=0, e=10, f=100
    assert m[0] == pytest.approx(10.0)
    assert m[1] == pytest.approx(0.0)
    assert m[2] == pytest.approx(50.0)
    assert m[3] == pytest.approx(0.0)
    assert m[4] == pytest.approx(10.0)
    assert m[5] == pytest.approx(100.0)


def test_rotated_fit():
    """45° CCW rotation around origin: (1,0)→(cos45,sin45)."""
    c45 = math.cos(math.pi / 4)
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (1.0, 0.0, c45, c45),
               (0.0, 1.0, -c45, c45)]
    m = affine.fit_affine(anchors)
    assert m[0] == pytest.approx(c45, abs=1e-9)
    assert m[1] == pytest.approx(-c45, abs=1e-9)
    assert m[3] == pytest.approx(c45, abs=1e-9)
    assert m[4] == pytest.approx(c45, abs=1e-9)


def test_overdetermined_fit_finds_least_squares():
    """4+ anchors where one is slightly off: result should minimise total
    squared error, not pass through any single point exactly."""
    perfect = [(0.0, 0.0, 50.0, 100.0),
               (10.0, 0.0, 150.0, 100.0),
               (0.0, 10.0, 50.0, 200.0)]
    # Add a 4th anchor that violates the same transform by (+5, -5).
    noisy = perfect + [(10.0, 10.0, 155.0, 195.0)]
    m = affine.fit_affine(noisy)
    res = affine.residuals(m, noisy)
    # The least-squares fit shouldn't pass through any point exactly.
    assert res["max_px"] > 0.0
    # But the rms should be a small fraction of the noise we injected.
    assert res["rms_px"] < 5.0


def test_collinear_anchors_raise():
    """Three points on a horizontal line — affine is under-determined."""
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (1.0, 0.0, 1.0, 0.0),
               (2.0, 0.0, 2.0, 0.0)]
    with pytest.raises(affine.DegenerateAnchorsError):
        affine.fit_affine(anchors)


def test_coincident_anchors_raise():
    """Two of the three anchors are at the same source point."""
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (1.0, 0.0, 1.0, 0.0),
               (1.0, 0.0, 1.0, 0.0)]
    with pytest.raises(affine.DegenerateAnchorsError):
        affine.fit_affine(anchors)


def test_too_few_anchors_raises():
    with pytest.raises(ValueError):
        affine.fit_affine([(0.0, 0.0, 0.0, 0.0)])
    with pytest.raises(ValueError):
        affine.fit_affine([(0.0, 0.0, 0.0, 0.0), (1.0, 0.0, 1.0, 0.0)])


# ---- apply_affine ---------------------------------------------------------

def test_apply_identity():
    m = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    assert affine.apply_affine(m, (5.0, 7.0)) == (5.0, 7.0)


def test_apply_scale_translate():
    m = (10.0, 0.0, 50.0, 0.0, 10.0, 100.0)
    assert affine.apply_affine(m, (3.0, 4.0)) == (80.0, 140.0)


# ---- invert_affine --------------------------------------------------------

def test_invert_roundtrip():
    m = (10.0, 0.5, 50.0, -0.5, 10.0, 100.0)
    inv = affine.invert_affine(m)
    for pt in [(0.0, 0.0), (3.0, 4.0), (-7.5, 1.25)]:
        fwd = affine.apply_affine(m, pt)
        back = affine.apply_affine(inv, fwd)
        assert back[0] == pytest.approx(pt[0], abs=1e-9)
        assert back[1] == pytest.approx(pt[1], abs=1e-9)


def test_invert_zero_det_raises():
    # Zero determinant matrix (rows linearly dependent).
    m = (1.0, 0.0, 0.0, 2.0, 0.0, 0.0)
    with pytest.raises(affine.DegenerateAnchorsError):
        affine.invert_affine(m)


# ---- residuals ------------------------------------------------------------

def test_residuals_zero_on_exact_fit():
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (1.0, 0.0, 1.0, 0.0),
               (0.0, 1.0, 0.0, 1.0)]
    m = affine.fit_affine(anchors)
    res = affine.residuals(m, anchors)
    assert res["rms_px"] == pytest.approx(0.0, abs=1e-9)
    assert res["max_px"] == pytest.approx(0.0, abs=1e-9)
    assert res["n"] == 3


def test_residuals_summary_includes_per_anchor():
    anchors = [(0.0, 0.0, 0.0, 0.0),
               (10.0, 0.0, 100.0, 0.0),
               (0.0, 10.0, 0.0, 100.0),
               (10.0, 10.0, 90.0, 110.0)]  # off by (-10, +10)
    m = affine.fit_affine(anchors)
    res = affine.residuals(m, anchors)
    assert "per_anchor" in res
    assert len(res["per_anchor"]) == 4
    assert all("err_px" in p for p in res["per_anchor"])
