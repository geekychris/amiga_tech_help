"""Board-photo registration: upload + calibrate real board photos.

Stored in the auth-side SQLite so the data persists across corpus
rebuilds (the same protection that already covers users + audit_log).
Photo files themselves land on the filesystem under
`raw/board_photos/<board_dir>/<filename>` — small enough to bind-mount
on mp2, large enough that we don't want them in the DB.

Calibration: each row stores up to N anchor points (refdes name + click
location on the photo), and the fitted (a,b,c,d,e,f) affine matrix that
maps board-coordinate refdes positions onto the photo. Viewer reads the
matrix back via /api/board-images/{board}/{id}.
"""
from __future__ import annotations
import json
import sqlite3
import time
from pathlib import Path
from typing import Optional

from .db import connect_auth
from .logging_config import get_logger
from extract import affine as affine_mod

log = get_logger("api.board_images")


ROOT = Path(__file__).resolve().parent.parent
PHOTO_ROOT = ROOT / "raw" / "board_photos"


def ensure_schema() -> None:
    conn = connect_auth()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS board_images (
        id           INTEGER PRIMARY KEY,
        board_dir    TEXT NOT NULL,
        filename     TEXT NOT NULL,
        label        TEXT,
        width_px     INTEGER,
        height_px    INTEGER,
        uploaded_at  INTEGER NOT NULL,
        uploaded_by  INTEGER,
        -- Calibration: JSON list of {refdes, sx, sy, tx, ty} anchors.
        -- sx/sy are the board-coordinate location of the refdes (looked up
        -- at calibration time from board_positions.json / parts.json);
        -- tx/ty are the pixel-on-photo click. Empty until the admin
        -- registers ≥3 anchors. Once registered, `transform` carries the
        -- fitted (a,b,c,d,e,f) tuple as a JSON list.
        anchors      TEXT NOT NULL DEFAULT '[]',
        transform    TEXT,
        rms_px       REAL,
        max_px       REAL,
        notes        TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_board_images_board
        ON board_images(board_dir);
    """)
    conn.commit()


def _row_to_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    # Parse the JSON-stored fields for the caller's convenience.
    try: d["anchors"] = json.loads(d.get("anchors") or "[]")
    except Exception: d["anchors"] = []
    if d.get("transform"):
        try: d["transform"] = json.loads(d["transform"])
        except Exception: d["transform"] = None
    # Public URL the viewer can hit.
    d["url"] = f"/board-photos/{d['board_dir']}/{d['filename']}"
    return d


def save_image(*, board_dir: str, filename: str, body: bytes,
               label: Optional[str] = None,
               uploaded_by: Optional[int] = None) -> dict:
    """Save the bytes to disk and a metadata row to auth.sqlite.

    Returns the new record. `filename` is what we'll store on disk
    verbatim — the caller is responsible for sanitisation (we strip
    path separators here as a belt-and-suspenders guard)."""
    safe_fn = Path(filename).name      # drop any directory traversal
    if not safe_fn or safe_fn.startswith("."):
        raise ValueError("invalid filename")
    dest_dir = PHOTO_ROOT / board_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / safe_fn
    # Refuse overwriting by appending -N if needed.
    if dest.exists():
        stem, suf = dest.stem, dest.suffix
        i = 2
        while True:
            cand = dest_dir / f"{stem}-{i}{suf}"
            if not cand.exists():
                dest = cand
                safe_fn = cand.name
                break
            i += 1
    dest.write_bytes(body)

    # Pillow is in the runtime deps for PDF rendering; reuse it here to
    # capture width/height. Failing softly because we still want the row
    # written even if Pillow can't read the file (admin can fill in later).
    w, h = 0, 0
    try:
        from PIL import Image
        with Image.open(dest) as im:
            w, h = im.size
    except Exception as e:
        log.warning("could not read dimensions of %s: %s", dest, e)

    conn = connect_auth()
    cur = conn.execute(
        "INSERT INTO board_images "
        "(board_dir, filename, label, width_px, height_px, "
        " uploaded_at, uploaded_by) "
        "VALUES (?,?,?,?,?,?,?)",
        (board_dir, safe_fn, label or safe_fn, w, h,
         int(time.time()), uploaded_by)
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM board_images WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return _row_to_dict(row)


def list_for_board(board_dir: str) -> list[dict]:
    rows = connect_auth().execute(
        "SELECT * FROM board_images WHERE board_dir = ? ORDER BY id DESC",
        (board_dir,)
    )
    return [_row_to_dict(r) for r in rows]


def get_one(image_id: int) -> Optional[dict]:
    row = connect_auth().execute(
        "SELECT * FROM board_images WHERE id = ?", (image_id,)
    ).fetchone()
    return _row_to_dict(row) if row else None


def save_calibration(image_id: int, anchors: list[dict],
                     notes: Optional[str] = None) -> dict:
    """Persist the anchor list, fit an affine, store it + residuals.

    Each anchor must have keys: refdes, sx, sy, tx, ty.
    """
    if len(anchors) < 3:
        raise ValueError("need at least 3 anchors")
    # Coerce to floats, drop any anchor missing a coord.
    coerced: list[dict] = []
    pts: list[tuple[float, float, float, float]] = []
    for a in anchors:
        try:
            sx = float(a["sx"]); sy = float(a["sy"])
            tx = float(a["tx"]); ty = float(a["ty"])
        except (KeyError, TypeError, ValueError):
            continue
        coerced.append({"refdes": str(a.get("refdes") or ""),
                        "sx": sx, "sy": sy, "tx": tx, "ty": ty})
        pts.append((sx, sy, tx, ty))
    if len(pts) < 3:
        raise ValueError("need at least 3 valid anchors with sx/sy/tx/ty")

    m = affine_mod.fit_affine(pts)        # raises DegenerateAnchorsError
    res = affine_mod.residuals(m, pts)

    conn = connect_auth()
    conn.execute(
        "UPDATE board_images SET anchors = ?, transform = ?, "
        "                         rms_px = ?, max_px = ?, notes = ? "
        "WHERE id = ?",
        (json.dumps(coerced), json.dumps(list(m)),
         res["rms_px"], res["max_px"], notes, image_id)
    )
    conn.commit()
    return get_one(image_id) or {}


def delete(image_id: int) -> None:
    row = connect_auth().execute(
        "SELECT board_dir, filename FROM board_images WHERE id = ?",
        (image_id,)).fetchone()
    if row is None:
        raise LookupError("not found")
    conn = connect_auth()
    conn.execute("DELETE FROM board_images WHERE id = ?", (image_id,))
    conn.commit()
    # Best-effort file unlink (don't block on missing files).
    try:
        (PHOTO_ROOT / row["board_dir"] / row["filename"]).unlink(missing_ok=True)
    except Exception as e:
        log.warning("could not unlink photo file: %s", e)
