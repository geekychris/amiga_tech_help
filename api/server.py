"""FastAPI server for the Amiga knowledge base.

Endpoints:
    GET /api/stats                          corpus summary
    GET /api/search?q=...&limit=20          FTS5 keyword search
    GET /api/issues?refdes=U175&model=A4000 structured lookup by chip/refdes/model
    GET /api/issues?chip=Paula              ditto by custom-chip name
    GET /api/section/{id}                   full text of a section

Also serves /viewer/, /kicad/, /raw/ as static files so the same origin
hosts the UI and the API (no CORS needed).

Run:
    uvicorn api.server:app --reload --port 8765
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional

import time

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from .db import connect, DB_PATH
from .advise import advise
from .logging_config import get_logger

log = get_logger("api.server")

ROOT = Path(__file__).resolve().parent.parent

app = FastAPI(title="amiga-knowledge", version="0.1")


@app.middleware("http")
async def request_logger(request: Request, call_next):
    """Log each request: method, path, query, status, duration. Skips static
    assets to keep the log readable when the viewer pulls SVGs.
    """
    t0 = time.perf_counter()
    path = request.url.path
    # Skip noisy static fetches — we still log /api/* and /viewer/*.html.
    skip = path.startswith(("/kicad/_svg_cache/", "/raw/"))
    skip = skip or path.endswith((".svg", ".png", ".jpg", ".css", ".js", ".ico"))
    response = await call_next(request)
    if not skip:
        dt_ms = (time.perf_counter() - t0) * 1000
        q = ("?" + request.url.query) if request.url.query else ""
        log.info("%s %s%s -> %d  (%.0f ms)",
                 request.method, path, q, response.status_code, dt_ms)
    return response


def _section_row_to_dict(r) -> dict:
    return {
        "id": r["id"],
        "source_url": r["source_url"],
        "post_id": r["post_id"],
        "title": r["title"],
        "heading": r["heading"],
        "section_idx": r["section_idx"],
        "char_count": r["char_count"],
    }


def _refdes_for_sections(conn, section_ids: list[int]) -> dict[int, dict]:
    """Return {section_id: {refdes: [...], chips: [...], models: [...]}}
    so the UI can render clickable pills inside each result card.
    """
    if not section_ids:
        return {}
    placeholders = ",".join("?" * len(section_ids))
    out: dict[int, dict] = {sid: {"refdes": [], "chips": [], "models": []} for sid in section_ids}
    for r in conn.execute(
        f"SELECT section_id, refdes, cnt FROM section_refdes "
        f"WHERE section_id IN ({placeholders}) ORDER BY cnt DESC",
        section_ids,
    ):
        out[r["section_id"]]["refdes"].append({"refdes": r["refdes"], "cnt": r["cnt"]})
    for r in conn.execute(
        f"SELECT section_id, chip, cnt FROM section_chips "
        f"WHERE section_id IN ({placeholders}) ORDER BY cnt DESC",
        section_ids,
    ):
        out[r["section_id"]]["chips"].append({"chip": r["chip"], "cnt": r["cnt"]})
    for r in conn.execute(
        f"SELECT section_id, model FROM section_models "
        f"WHERE section_id IN ({placeholders})",
        section_ids,
    ):
        out[r["section_id"]]["models"].append(r["model"])
    return out


@app.get("/api/stats")
def stats() -> dict:
    if not DB_PATH.exists():
        raise HTTPException(503, "knowledge DB not built — run `python -m api.db`")
    c = connect()
    out = {
        "sources":       c.execute("SELECT COUNT(*) FROM sources").fetchone()[0],
        "sections":      c.execute("SELECT COUNT(*) FROM sections").fetchone()[0],
        "unique_refdes": c.execute("SELECT COUNT(DISTINCT refdes) FROM section_refdes").fetchone()[0],
        "unique_chips":  c.execute("SELECT COUNT(DISTINCT chip) FROM section_chips").fetchone()[0],
        "unique_models": c.execute("SELECT COUNT(DISTINCT model) FROM section_models").fetchone()[0],
    }
    # top_refdes is annotated with how many schematic PDFs contain the
    # token. A token that appears in 0 schematics is almost certainly a
    # false positive (F12 = WinUAE key, R1200 = ReAmiga shorthand).
    out["top_refdes"] = [
        {"refdes": r["refdes"], "n": r["n"],
         "schematics": r["schem_count"],
         "validated": bool(r["schem_count"])}
        for r in c.execute(
            """
            SELECT sr.refdes,
                   SUM(sr.cnt) AS n,
                   (SELECT COUNT(DISTINCT pdf_file)
                    FROM schematic_refdes WHERE refdes = sr.refdes) AS schem_count
            FROM section_refdes sr
            GROUP BY sr.refdes
            ORDER BY n DESC
            LIMIT 25
            """
        )
    ]
    out["top_chips"] = [
        {"chip": r["chip"], "n": r["n"]}
        for r in c.execute(
            "SELECT chip, SUM(cnt) AS n FROM section_chips "
            "GROUP BY chip ORDER BY n DESC LIMIT 15"
        )
    ]
    out["models"] = [
        {"model": r["model"], "n": r["n"]}
        for r in c.execute(
            "SELECT model, COUNT(*) AS n FROM section_models "
            "GROUP BY model ORDER BY n DESC"
        )
    ]
    return out


@app.get("/api/search")
def search(
    q: str = Query(..., min_length=2, description="FTS5 query string"),
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    c = connect()
    rows = c.execute(
        """
        SELECT s.*,
               snippet(sections_fts, 2, '<mark>', '</mark>', '…', 18) AS snippet,
               rank
        FROM sections_fts
        JOIN sections s ON s.id = sections_fts.rowid
        WHERE sections_fts MATCH ?
        ORDER BY rank
        LIMIT ?
        """,
        (q, limit),
    ).fetchall()
    ids = [r["id"] for r in rows]
    extras = _refdes_for_sections(c, ids)
    return {
        "query": q,
        "count": len(rows),
        "results": [
            {**_section_row_to_dict(r),
             "snippet": r["snippet"], "rank": r["rank"],
             **extras.get(r["id"], {})}
            for r in rows
        ],
    }


@app.get("/api/issues")
def issues(
    refdes: Optional[str] = None,
    chip: Optional[str] = None,
    model: Optional[str] = None,
    limit: int = Query(20, ge=1, le=100),
) -> dict:
    """Return sections matching any combination of refdes/chip/model filters.

    All filters are AND-ed. Ranking is by (refdes count + chip count) desc,
    then by section char_count desc as a tie-breaker — longer sections tend
    to be substantive guides, short ones tend to be passing mentions.
    """
    if not (refdes or chip or model):
        raise HTTPException(400, "supply at least one of refdes, chip, model")

    where: list[str] = []
    params: list[object] = []
    score_terms: list[str] = []

    # WHERE clauses (params bind to these in order).
    if refdes:
        where.append(
            "EXISTS (SELECT 1 FROM section_refdes WHERE section_id = s.id AND refdes = ?)"
        )
        params.append(refdes.upper())
    if chip:
        where.append(
            "EXISTS (SELECT 1 FROM section_chips WHERE section_id = s.id AND chip = ?)"
        )
        params.append(chip)
    if model:
        where.append(
            "EXISTS (SELECT 1 FROM section_models WHERE section_id = s.id AND model = ?)"
        )
        params.append(model.upper())

    # Score subqueries (params bind first, before WHERE).
    if refdes:
        score_terms.append(
            "COALESCE((SELECT cnt FROM section_refdes WHERE section_id = s.id AND refdes = ?), 0)"
        )
    if chip:
        score_terms.append(
            "COALESCE((SELECT cnt FROM section_chips WHERE section_id = s.id AND chip = ?), 0)"
        )

    score_sql = (" + ".join(score_terms) if score_terms else "1")
    # The score subqueries appear in SELECT; their parameters bind first, then
    # the WHERE parameters, then limit.
    select_params: list[object] = []
    if refdes:
        select_params.append(refdes.upper())
    if chip:
        select_params.append(chip)

    sql = f"""
        SELECT s.*, ({score_sql}) AS score
        FROM sections s
        WHERE {' AND '.join(where)}
        ORDER BY score DESC, s.char_count DESC
        LIMIT ?
    """
    c = connect()
    rows = c.execute(sql, (*select_params, *params, limit)).fetchall()

    # Schematic validation for the refdes (if any) against the model (if any).
    refdes_validation = None
    if refdes:
        rd_u = refdes.upper()
        if model:
            hit = c.execute(
                "SELECT 1 FROM schematic_refdes WHERE model = ? AND refdes = ? LIMIT 1",
                (model.upper(), rd_u),
            ).fetchone()
            in_models = [model.upper()] if hit else []
        else:
            in_models = [r["model"] for r in c.execute(
                "SELECT DISTINCT model FROM schematic_refdes WHERE refdes = ? "
                "ORDER BY model", (rd_u,)
            )]
        refdes_validation = {
            "refdes": rd_u,
            "in_schematics_for_models": in_models,
            "validated": bool(in_models),
        }

    ids = [r["id"] for r in rows]
    extras = _refdes_for_sections(c, ids)
    return {
        "filters": {"refdes": refdes, "chip": chip, "model": model},
        "validation": refdes_validation,
        "count": len(rows),
        "results": [
            {**_section_row_to_dict(r), "score": r["score"],
             **extras.get(r["id"], {})}
            for r in rows
        ],
    }


@app.get("/api/llm/health")
def llm_health() -> dict:
    """Probe the configured Ollama backend; report config + reachability.

    Lets the UI surface "spark.hitorro.local · nemotron · OK" so the user
    can verify which model is actually in use without reading server logs.
    """
    import json as _json
    import urllib.error as _ue
    import urllib.request as _ur
    from .llm import OLLAMA_URL, EMBED_MODEL, CHAT_MODEL

    out = {
        "ollama_url": OLLAMA_URL,
        "embed_model": EMBED_MODEL,
        "chat_model":  CHAT_MODEL,
        "reachable":   False,
        "models":      [],
        "error":       None,
    }
    try:
        req = _ur.Request(f"{OLLAMA_URL}/api/tags")
        with _ur.urlopen(req, timeout=5) as r:
            data = _json.loads(r.read())
        out["reachable"] = True
        out["models"] = sorted({m["name"] for m in data.get("models", [])})
    except _ue.URLError as e:
        out["error"] = str(e)
    except Exception as e:
        out["error"] = f"{type(e).__name__}: {e}"
    log.info("llm_health url=%s reachable=%s models=%d",
             OLLAMA_URL, out["reachable"], len(out["models"]))
    return out


_pdf_pages_cache: Optional[dict] = None
_kicad_sheets_cache: Optional[dict] = None


def _load_pdf_pages() -> dict:
    global _pdf_pages_cache
    if _pdf_pages_cache is not None:
        return _pdf_pages_cache
    from pathlib import Path
    import json as _json
    p = Path(__file__).resolve().parent.parent / "processed" / "schematic_pages.json"
    _pdf_pages_cache = _json.loads(p.read_text()) if p.exists() else {"by_model": {}}
    return _pdf_pages_cache


def _load_kicad_sheets() -> dict:
    global _kicad_sheets_cache
    if _kicad_sheets_cache is not None:
        return _kicad_sheets_cache
    from pathlib import Path
    import json as _json
    p = Path(__file__).resolve().parent.parent / "processed" / "kicad_sheets.json"
    _kicad_sheets_cache = _json.loads(p.read_text()) if p.exists() else {}
    return _kicad_sheets_cache


@app.get("/api/schematic-pages")
def schematic_pages(
    refdes: str,
    model: Optional[str] = None,
    board: Optional[str] = None,
) -> dict:
    """Resolve a refdes to (a) AmigaWiki PDF pages and (b) KiCad SVG sheets.

    - `model` scopes the PDF lookup (e.g. only A4000 schematics).
    - `board` scopes the KiCad sheet lookup to a specific cloned repo dir
      (e.g. `amiga2000-rev6.2`). When omitted, returns matches across all
      indexed boards so the UI can let the user pick.

    Response shape:
      {
        "refdes": "U200",
        "pdf_matches":   [{pdf, page, model}, ...],
        "kicad_matches": [{board, sheet_name, sheet_path, svg_path, model}, ...],
        # Back-compat: the old shape's `matches` field aliases pdf_matches.
        "matches":       [...]
      }
    """
    if not refdes:
        raise HTTPException(400, "refdes is required")
    rd = refdes.upper()

    # --- PDF index
    pdf_data = _load_pdf_pages()
    by_model = pdf_data.get("by_model", {})
    pdf_matches: list[dict] = []
    if model:
        m = model.upper()
        for hit in (by_model.get(m, {}).get(rd) or []):
            pdf_matches.append({**hit, "model": m})
    else:
        for m, refmap in by_model.items():
            for hit in (refmap.get(rd) or []):
                pdf_matches.append({**hit, "model": m})

    # --- KiCad sheet index
    kicad_data = _load_kicad_sheets()
    kicad_matches: list[dict] = []
    if board:
        for hit in (kicad_data.get(board, {}).get(rd) or []):
            kicad_matches.append({**hit, "board": board})
    else:
        for b, refmap in kicad_data.items():
            # If a model filter is supplied, drop boards that don't match it.
            for hit in (refmap.get(rd) or []):
                if model and (hit.get("model") or "").upper() != model.upper():
                    continue
                kicad_matches.append({**hit, "board": b})

    return {
        "refdes":        rd,
        "pdf_matches":   pdf_matches,
        "kicad_matches": kicad_matches,
        # Back-compat alias for callers from the previous API shape.
        "matches":       pdf_matches,
    }


@app.get("/api/boards")
def list_boards() -> dict:
    """Manifest of every cloneable/renderable board for the model picker."""
    import json
    from pathlib import Path
    inv_path = Path(__file__).resolve().parent.parent / "kicad" / "_inventory.json"
    if not inv_path.exists():
        return {"boards": []}
    inv = json.loads(inv_path.read_text())
    out = []
    for b in inv["boards"]:
        kicanvas = any(p.get("kicanvas") for p in b.get("pcbs", []))
        svg_ok = any(p.get("kicad_cli_svg") for p in b.get("pcbs", []))
        out.append({
            "dir":       b["dir"],
            "model":     b.get("model"),
            "label":     b.get("label"),
            "kicanvas":  kicanvas,
            "svg":      svg_ok and not kicanvas,
            "pcb":       (b["pcbs"][0]["name"] if b.get("pcbs") else None),
        })
    return {"boards": out}


@app.get("/api/board-sheets/{board_dir}")
def board_sheets(board_dir: str) -> dict:
    """For a given board: list every KiCad schematic sheet and the
    {chip_name → {refdes, sheet, svg, value}} mapping.

    The chip mapping reads from the index built by extract.kicad_sheets,
    which inspects the (property "Value" ...) on each placed symbol. So
    "Paula" on A2000 resolves to U200 — the actual Paula chip — and the
    UI can deep-link to that part on the sheet, not just open the sheet.

    When a chip appears on multiple sheets (e.g. A600 references Paula on
    both its top-level Amiga600.sch and detail Sheet4.sch), we pick the
    most-specific sheet using these heuristics:
      1) Sheet name matches the chip name (case-insensitive)
      2) Sheet name is NOT the top-level project sheet
      3) Otherwise the first hit
    """
    import json as _json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "kicad_sheets.json"
    if not p.exists():
        return {"board": board_dir, "sheets": [], "by_chip": {}}
    data = _json.loads(p.read_text())
    board_data = data.get(board_dir, {})
    by_refdes = board_data.get("by_refdes", {})
    by_chip_raw = board_data.get("by_chip", {})

    # Build the sheet roster from the refdes index (dedupe).
    seen_sheets: dict[str, dict] = {}
    for hits in by_refdes.values():
        for hit in hits:
            name = hit.get("sheet_name")
            if not name or name in seen_sheets:
                continue
            seen_sheets[name] = {
                "sheet_name": name,
                "sheet_path": hit.get("sheet_path"),
                "svg_path":   hit.get("svg_path"),
            }

    # Pick the best sheet per chip (see heuristics in docstring).
    def best_hit(chip: str, hits: list[dict]) -> dict:
        if not hits:
            return {}
        chip_lc = chip.lower().replace(" ", "")
        for h in hits:
            sn = (h.get("sheet_name") or "").lower().replace(" ", "")
            if chip_lc and chip_lc in sn:
                return h
        # 2: avoid the top-level sheet (named like the board dir or project).
        top_candidates = {board_dir.lower(), board_dir.replace("-", "").lower()}
        for h in hits:
            sn = (h.get("sheet_name") or "").lower()
            if sn not in top_candidates and not sn.endswith("project"):
                return h
        return hits[0]

    by_chip: dict[str, dict] = {}
    for chip, hits in by_chip_raw.items():
        h = best_hit(chip, hits)
        if not h:
            continue
        by_chip[chip] = {
            "refdes":     h.get("refdes"),
            "sheet_name": h.get("sheet_name"),
            "sheet_path": h.get("sheet_path"),
            "svg_path":   h.get("svg_path"),
            "value":      h.get("value"),
        }

    return {
        "board":   board_dir,
        "sheets":  sorted(seen_sheets.values(), key=lambda s: s["sheet_name"]),
        "by_chip": by_chip,
    }


@app.get("/api/board-positions/{board_dir}")
def board_positions(board_dir: str) -> dict:
    """Return {viewbox, refdes:{x_mm,y_mm}} for one board, used by the
    viewer to pan-to-refdes."""
    import json
    from pathlib import Path
    p = Path(__file__).resolve().parent.parent / "processed" / "board_positions.json"
    if not p.exists():
        raise HTTPException(503, "board_positions.json missing — run extract.board_positions")
    data = json.loads(p.read_text())
    if board_dir not in data:
        raise HTTPException(404, f"no positions for {board_dir}")
    return data[board_dir]


@app.get("/api/refdes/{refdes}")
def lookup_refdes(refdes: str) -> dict:
    """Cross-source view of a single refdes:
       - which schematic PDFs / models contain it
       - how many forum-extracted mentions, in which sections
    """
    rd = refdes.upper()
    c = connect()
    schematics = [
        {"model": r["model"], "pdf_file": r["pdf_file"]}
        for r in c.execute(
            "SELECT model, pdf_file FROM schematic_refdes WHERE refdes = ? "
            "ORDER BY model, pdf_file", (rd,)
        )
    ]
    forum_mentions = c.execute(
        "SELECT COUNT(*) AS n, SUM(cnt) AS total_cnt "
        "FROM section_refdes WHERE refdes = ?", (rd,)
    ).fetchone()
    sections = [
        {**_section_row_to_dict(r), "cnt": r["cnt"]}
        for r in c.execute(
            """
            SELECT s.*, sr.cnt
            FROM section_refdes sr JOIN sections s ON s.id = sr.section_id
            WHERE sr.refdes = ?
            ORDER BY sr.cnt DESC, s.char_count DESC
            LIMIT 20
            """, (rd,)
        )
    ]
    return {
        "refdes": rd,
        "validated": bool(schematics),
        "schematic_models": sorted({s["model"] for s in schematics}),
        "schematic_pdfs":   schematics,
        "forum_section_count": forum_mentions["n"] or 0,
        "forum_total_count":   forum_mentions["total_cnt"] or 0,
        "sections": sections,
    }


@app.get("/api/section/{section_id}")
def get_section(section_id: int) -> dict:
    c = connect()
    r = c.execute(
        "SELECT * FROM sections WHERE id = ?", (section_id,)
    ).fetchone()
    if r is None:
        raise HTTPException(404, "section not found")

    refdes = [
        {"refdes": x["refdes"], "cnt": x["cnt"]}
        for x in c.execute(
            "SELECT refdes, cnt FROM section_refdes WHERE section_id = ? "
            "ORDER BY cnt DESC", (section_id,)
        )
    ]
    chips = [
        {"chip": x["chip"], "cnt": x["cnt"]}
        for x in c.execute(
            "SELECT chip, cnt FROM section_chips WHERE section_id = ? "
            "ORDER BY cnt DESC", (section_id,)
        )
    ]
    models = [
        x["model"] for x in c.execute(
            "SELECT model FROM section_models WHERE section_id = ?", (section_id,)
        )
    ]
    pdfs = [
        x["pdf_url"] for x in c.execute(
            "SELECT pdf_url FROM section_pdfs WHERE section_id = ?", (section_id,)
        )
    ]
    return {
        **_section_row_to_dict(r),
        "text": r["text"],
        "refdes": refdes,
        "custom_chips": chips,
        "models": models,
        "linked_pdfs": pdfs,
    }


class AdviseBody(BaseModel):
    query: str
    model: Optional[str] = None
    chat_model: Optional[str] = None
    k_retrieve: int = 6


@app.post("/api/advise")
def post_advise(body: AdviseBody) -> dict:
    """Symptom-to-checks: hybrid retrieval + local LLM with jump-targets.

    Body: {"query": "my amiga shows a yellow screen", "model": "A4000"?, "chat_model": "nemotron:latest"?}
    Returns the LLM's structured advice (see api/advise.py for schema).
    """
    if not body.query or len(body.query) < 3:
        raise HTTPException(400, "query is required (min 3 chars)")
    return advise(
        body.query,
        model_override=body.model,
        chat_model=body.chat_model,
        k_retrieve=body.k_retrieve,
    )


@app.get("/api/advise")
def get_advise(
    q: str = Query(..., min_length=3),
    model: Optional[str] = None,
    chat_model: Optional[str] = None,
    k_retrieve: int = 6,
) -> dict:
    """GET convenience wrapper for browser-based testing."""
    return advise(q, model_override=model, chat_model=chat_model, k_retrieve=k_retrieve)


# ---- static mounts ---------------------------------------------------------
# Order matters: /api/* is defined above, so the SPA-style mounts below are
# fine to live at /viewer, /kicad, /raw.

app.mount("/viewer", StaticFiles(directory=ROOT / "viewer", html=True), name="viewer")
app.mount("/kicad",  StaticFiles(directory=ROOT / "kicad"),  name="kicad")
app.mount("/raw",    StaticFiles(directory=ROOT / "raw"),    name="raw")


@app.get("/")
def root() -> RedirectResponse:
    return RedirectResponse("/viewer/")
