"""Least-squares affine fit + apply for board-photo overlays.

The board-photo registration problem: given N >= 3 anchor pairs of the
form (source_x, source_y, target_x, target_y), find the 6 parameters
(a, b, c, d, e, f) that minimise the sum of squared residuals when

    target_x = a*source_x + b*source_y + c
    target_y = d*source_x + e*source_y + f

"Source" = the canonical board coordinate system (mm in the KiCad case,
pixel-coords-in-the-SVG-render for NetScope). "Target" = pixel coords in
the uploaded photo.

Three anchors give a unique solution (6 equations, 6 unknowns). Four+
anchors are over-determined and solved by least squares via the normal
equations, which is fine here — the system is 6x6 and well-conditioned
as long as the anchors aren't collinear or coincident.

Pure-Python on purpose: no numpy / scipy in the runtime image dep set,
and the solver is small enough to be transparent.

Module API:
    fit_affine(anchors)        -> (a, b, c, d, e, f)
    apply_affine(m, (x, y))    -> (tx, ty)
    invert_affine(m)           -> the matrix that maps target back to source
    residuals(m, anchors)      -> {"per_anchor": [...], "rms": float, "max": float}
"""
from __future__ import annotations
import math
from typing import Sequence, Tuple

Matrix = Tuple[float, float, float, float, float, float]
Anchor = Tuple[float, float, float, float]   # (sx, sy, tx, ty)


class DegenerateAnchorsError(ValueError):
    """Raised when the anchors don't constrain a unique affine — e.g. all
    three lie on a line, or two are coincident. The admin UI surfaces
    this as a friendly "add another non-collinear anchor" error."""


# ---- 6x6 linear solver (pure Python) ---------------------------------------

def _gauss_solve(A: list[list[float]], b: list[float]) -> list[float]:
    """Solve A x = b with Gauss-Jordan + partial pivoting.

    Both A (NxN) and b (N) are mutated in place. Returns x as a new list.
    Raises ZeroDivisionError if A is singular (we map that to
    DegenerateAnchorsError upstream).
    """
    n = len(A)
    # Augment.
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        # Partial pivot: swap in the row with the largest |M[r][col]|.
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            raise ZeroDivisionError(f"singular system at col {col}")
        M[col], M[piv] = M[piv], M[col]
        pv = M[col][col]
        # Normalise pivot row.
        M[col] = [v / pv for v in M[col]]
        # Eliminate the column in every other row.
        for r in range(n):
            if r == col:
                continue
            f = M[r][col]
            if f == 0.0:
                continue
            M[r] = [M[r][k] - f * M[col][k] for k in range(n + 1)]
    return [M[i][n] for i in range(n)]


# ---- public API -----------------------------------------------------------

def fit_affine(anchors: Sequence[Anchor]) -> Matrix:
    """Return (a, b, c, d, e, f) for the least-squares affine fit.

    Each anchor is (source_x, source_y, target_x, target_y).
    """
    if len(anchors) < 3:
        raise ValueError("need at least 3 anchors for an affine fit")

    # Build the design matrix. Each anchor contributes 2 rows:
    #   [sx, sy, 1,  0,  0, 0] * [a b c d e f]^T = tx
    #   [ 0,  0, 0, sx, sy, 1] * [a b c d e f]^T = ty
    M: list[list[float]] = []
    y: list[float] = []
    for sx, sy, tx, ty in anchors:
        M.append([sx, sy, 1.0, 0.0, 0.0, 0.0]); y.append(tx)
        M.append([0.0, 0.0, 0.0, sx, sy, 1.0]); y.append(ty)

    # Normal equations: (M^T M) x = M^T y.
    n = len(M)
    cols = 6
    A = [[0.0] * cols for _ in range(cols)]
    rhs = [0.0] * cols
    for i in range(n):
        for j in range(cols):
            if M[i][j] == 0.0:
                continue
            for k in range(cols):
                A[j][k] += M[i][j] * M[i][k]
            rhs[j] += M[i][j] * y[i]
    try:
        sol = _gauss_solve(A, rhs)
    except ZeroDivisionError as e:
        raise DegenerateAnchorsError(
            "anchors are collinear or coincident — please add a third "
            "anchor that's off the line"
        ) from e
    return (sol[0], sol[1], sol[2], sol[3], sol[4], sol[5])


def apply_affine(m: Matrix, pt: Tuple[float, float]) -> Tuple[float, float]:
    """Map a source point through the affine to its target."""
    a, b, c, d, e, f = m
    x, y = pt
    return (a * x + b * y + c, d * x + e * y + f)


def invert_affine(m: Matrix) -> Matrix:
    """Return the inverse affine: maps target points back to source.

    Useful for "where on the board is the user clicking?" — invert once
    on the frontend and apply per-click.
    """
    a, b, c, d, e, f = m
    det = a * e - b * d
    if abs(det) < 1e-15:
        raise DegenerateAnchorsError("affine has zero determinant — non-invertible")
    inv_det = 1.0 / det
    # The 2D affine inverse:
    #   M = [[a b c]   inv = [[ e/det  -b/det  (b*f - c*e)/det]
    #        [d e f]]         [-d/det   a/det  (c*d - a*f)/det]]
    ia =  e * inv_det
    ib = -b * inv_det
    ic =  (b * f - c * e) * inv_det
    id_ = -d * inv_det
    ie =  a * inv_det
    if_ =  (c * d - a * f) * inv_det
    return (ia, ib, ic, id_, ie, if_)


def residuals(m: Matrix, anchors: Sequence[Anchor]) -> dict:
    """Per-anchor (dx, dy) residuals + rms + max-magnitude summary, in
    target-pixel units. The admin UI shows max as a "fit quality" cue."""
    per: list[dict] = []
    sq_sum = 0.0
    max_mag = 0.0
    for sx, sy, tx, ty in anchors:
        px, py = apply_affine(m, (sx, sy))
        dx = px - tx
        dy = py - ty
        mag = math.hypot(dx, dy)
        sq_sum += dx * dx + dy * dy
        max_mag = max(max_mag, mag)
        per.append({"sx": sx, "sy": sy, "tx": tx, "ty": ty,
                    "dx": round(dx, 3), "dy": round(dy, 3),
                    "err_px": round(mag, 3)})
    rms = math.sqrt(sq_sum / len(anchors)) if anchors else 0.0
    return {"per_anchor": per, "rms_px": round(rms, 3),
            "max_px": round(max_mag, 3), "n": len(anchors)}
