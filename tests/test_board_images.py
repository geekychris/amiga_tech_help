"""Tests for the board-photo registration backend."""
from __future__ import annotations
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _make_png_bytes(w: int = 32, h: int = 16) -> bytes:
    """Return a real PNG of the given dimensions so Pillow can read width/height."""
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=(64, 64, 80)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Hermetic auth.sqlite + photo root."""
    from api import db as db_mod, board_images as mod

    db = tmp_path / "auth.sqlite"
    monkeypatch.setattr(db_mod, "AUTH_DB_PATH", db)
    def fc():
        c = sqlite3.connect(db); c.row_factory = sqlite3.Row; return c
    monkeypatch.setattr(db_mod, "connect_auth", fc)
    monkeypatch.setattr(mod, "connect_auth", fc)
    photo_root = tmp_path / "photos"
    monkeypatch.setattr(mod, "PHOTO_ROOT", photo_root)
    mod.ensure_schema()
    return mod, photo_root


def test_save_image_writes_file_and_row(env):
    mod, photo_root = env
    rec = mod.save_image(board_dir="ramixx500",
                         filename="top.png",
                         body=_make_png_bytes(120, 80),
                         label="Top, dim lighting")
    assert rec["board_dir"] == "ramixx500"
    assert rec["filename"] == "top.png"
    assert rec["width_px"] == 120
    assert rec["height_px"] == 80
    assert rec["label"] == "Top, dim lighting"
    assert rec["anchors"] == []
    assert rec["transform"] is None
    assert (photo_root / "ramixx500" / "top.png").is_file()
    assert rec["url"].endswith("/board-photos/ramixx500/top.png")


def test_save_image_dedups_filename(env):
    mod, photo_root = env
    a = mod.save_image(board_dir="ramixx500", filename="top.png",
                       body=_make_png_bytes())
    b = mod.save_image(board_dir="ramixx500", filename="top.png",
                       body=_make_png_bytes())
    assert a["filename"] == "top.png"
    assert b["filename"] == "top-2.png"
    assert (photo_root / "ramixx500" / "top-2.png").is_file()


def test_save_image_strips_path_traversal(env):
    mod, photo_root = env
    rec = mod.save_image(board_dir="ramixx500",
                         filename="../../sneaky.png",
                         body=_make_png_bytes())
    # The leading "../" components are stripped — file lands in the board's
    # dir, no parent escape.
    assert "/" not in rec["filename"]
    assert (photo_root / "ramixx500" / rec["filename"]).is_file()


def test_list_for_board(env):
    mod, _ = env
    mod.save_image(board_dir="ramixx500", filename="a.png", body=_make_png_bytes())
    mod.save_image(board_dir="ramixx500", filename="b.png", body=_make_png_bytes())
    mod.save_image(board_dir="reamiga-3000", filename="c.png", body=_make_png_bytes())
    rs = mod.list_for_board("ramixx500")
    assert {r["filename"] for r in rs} == {"a.png", "b.png"}
    assert mod.list_for_board("nope") == []


def test_save_calibration_fits_affine(env):
    mod, _ = env
    rec = mod.save_image(board_dir="ramixx500", filename="t.png",
                          body=_make_png_bytes())
    # Three anchors: source = (mm), target = (px). Scale ×10, translate (50, 100).
    anchors = [
        {"refdes": "U1", "sx": 0.0,  "sy": 0.0,  "tx": 50.0,  "ty": 100.0},
        {"refdes": "U2", "sx": 10.0, "sy": 0.0,  "tx": 150.0, "ty": 100.0},
        {"refdes": "U3", "sx": 0.0,  "sy": 10.0, "tx": 50.0,  "ty": 200.0},
    ]
    out = mod.save_calibration(rec["id"], anchors)
    assert isinstance(out["transform"], list)
    assert len(out["transform"]) == 6
    # (a,b,c,d,e,f) ≈ (10, 0, 50, 0, 10, 100)
    a, b, c, d, e, f = out["transform"]
    assert a == pytest.approx(10.0)
    assert c == pytest.approx(50.0)
    assert e == pytest.approx(10.0)
    assert f == pytest.approx(100.0)
    # An exact fit → RMS is ~0.
    assert out["rms_px"] == pytest.approx(0.0, abs=1e-6)
    # Anchors stored intact.
    assert len(out["anchors"]) == 3
    assert out["anchors"][0]["refdes"] == "U1"


def test_save_calibration_rejects_under_3_anchors(env):
    mod, _ = env
    rec = mod.save_image(board_dir="ramixx500", filename="t.png",
                          body=_make_png_bytes())
    with pytest.raises(ValueError):
        mod.save_calibration(rec["id"], [
            {"refdes": "U1", "sx": 0, "sy": 0, "tx": 0, "ty": 0},
            {"refdes": "U2", "sx": 1, "sy": 0, "tx": 1, "ty": 0},
        ])


def test_save_calibration_collinear_raises_friendly(env):
    """Collinear anchors trigger DegenerateAnchorsError in the math
    layer; CRUD bubbles it as a ValueError so the endpoint can 400."""
    mod, _ = env
    rec = mod.save_image(board_dir="ramixx500", filename="t.png",
                          body=_make_png_bytes())
    from extract.affine import DegenerateAnchorsError
    with pytest.raises(DegenerateAnchorsError):
        mod.save_calibration(rec["id"], [
            {"refdes": "U1", "sx": 0, "sy": 0, "tx": 0, "ty": 0},
            {"refdes": "U2", "sx": 1, "sy": 0, "tx": 1, "ty": 0},
            {"refdes": "U3", "sx": 2, "sy": 0, "tx": 2, "ty": 0},
        ])


def test_delete_removes_row_and_file(env):
    mod, photo_root = env
    rec = mod.save_image(board_dir="ramixx500", filename="t.png",
                          body=_make_png_bytes())
    path = photo_root / "ramixx500" / "t.png"
    assert path.exists()
    mod.delete(rec["id"])
    assert mod.get_one(rec["id"]) is None
    assert not path.exists()


def test_delete_unknown_raises(env):
    mod, _ = env
    with pytest.raises(LookupError):
        mod.delete(9999)
