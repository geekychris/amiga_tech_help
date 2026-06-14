"""Symptom-to-checks advisor.

Pipeline:
  1) Hybrid retrieve: FTS5 keyword search + semantic (cosine) search over
     section embeddings. Top-K from each, deduped + scored.
  2) Build a compact prompt with the retrieved sections (truncated) and
     known schematic refdes for the inferred model.
  3) Call the local LLM with `format=json` and a tight schema.
  4) Return {summary, checks[], jump_targets[], sources[]}.

The schema is intentionally simple so a 3B model can hit it reliably. The
70B nemotron will fill it with much higher-quality reasoning, but we want a
useful response from either.
"""
from __future__ import annotations
import math
import re
import sqlite3
from typing import Optional

from .db import connect
from .llm import embed, chat_json, unpack_vec
from .logging_config import get_logger

log = get_logger("api.advise")


# Models we know the corpus covers. Each entry is (canonical_code, regex). The
# regex tolerates both the compact form ("A4000") and the colloquial form
# ("Amiga 4000") that users actually type. More-specific patterns first so
# "A4000T" matches before "A4000" etc.
import re as _re
KNOWN_MODEL_PATTERNS = [
    ("A4000T",  _re.compile(r"\bA4000T\b|\bAmiga\s*4000\s*T\b",  _re.IGNORECASE)),
    ("A4000CR", _re.compile(r"\bA4000CR\b|\bAmiga\s*4000\s*CR\b",_re.IGNORECASE)),
    ("A4000",   _re.compile(r"\bA4000\b|\bAmiga\s*4000\b",       _re.IGNORECASE)),
    ("A3000T",  _re.compile(r"\bA3000T\b|\bAmiga\s*3000\s*T\b",  _re.IGNORECASE)),
    ("A3000",   _re.compile(r"\bA3000\b|\bAmiga\s*3000\b",       _re.IGNORECASE)),
    ("A2000",   _re.compile(r"\bA2000\b|\bAmiga\s*2000\b",       _re.IGNORECASE)),
    ("A1200",   _re.compile(r"\bA1200\b|\bAmiga\s*1200\b",       _re.IGNORECASE)),
    ("A1000",   _re.compile(r"\bA1000\b|\bAmiga\s*1000\b",       _re.IGNORECASE)),
    ("A600",    _re.compile(r"\bA600\b|\bAmiga\s*600\b",         _re.IGNORECASE)),
    ("A500+",   _re.compile(r"\bA500\+|\bAmiga\s*500\s*\+",      _re.IGNORECASE)),
    ("A500",    _re.compile(r"\bA500\b|\bAmiga\s*500\b",         _re.IGNORECASE)),
    ("CD32",    _re.compile(r"\bCD32\b",                          _re.IGNORECASE)),
]
KNOWN_MODELS = [m for m, _ in KNOWN_MODEL_PATTERNS]


def infer_model(q: str) -> Optional[str]:
    """Find the first KNOWN_MODELS code present in the query.

    Handles both compact ("A1200") and colloquial ("Amiga 1200") forms.
    """
    for code, pat in KNOWN_MODEL_PATTERNS:
        if pat.search(q):
            return code
    return None


# ---- retrieval -------------------------------------------------------------

def _cosine(a: list[float], b: list[float]) -> float:
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return s / (na * nb)


def hybrid_retrieve(
    conn: sqlite3.Connection,
    q: str,
    model: Optional[str] = None,
    k: int = 8,
) -> list[dict]:
    """Return up to k unique sections with combined keyword+semantic score."""
    # --- semantic
    try:
        qvec = embed(q[:6000])
    except Exception:
        qvec = None

    sem_hits: dict[int, float] = {}
    if qvec is not None:
        for r in conn.execute(
            "SELECT section_id, vec FROM section_embeddings"
        ):
            v = unpack_vec(r["vec"])
            sem_hits[r["section_id"]] = _cosine(qvec, v)

    # --- keyword (FTS5)
    # The user's query may include phrases like `"yellow screen"` already;
    # we don't try to be clever about FTS5 syntax, just escape ".
    safe = q.replace('"', " ")
    kw_hits: dict[int, float] = {}
    try:
        for r in conn.execute(
            """
            SELECT sections_fts.rowid AS rowid, rank
            FROM sections_fts WHERE sections_fts MATCH ?
            ORDER BY rank LIMIT 30
            """,
            (safe,),
        ):
            # SQLite FTS5 returns negative ranks (lower = better). Normalize to
            # 0..1 where 1 = best. The exact scale doesn't matter — just
            # something monotonic to blend with cosine.
            kw_hits[r["rowid"]] = max(0.0, min(1.0, 1.0 / (1.0 + (-r["rank"]) * 0.05)))
    except sqlite3.OperationalError:
        # FTS5 syntax error on the query — skip keyword hits gracefully.
        pass

    # --- merge
    all_ids = set(sem_hits) | set(kw_hits)
    scored = []
    for sid in all_ids:
        s = 0.6 * sem_hits.get(sid, 0.0) + 0.4 * kw_hits.get(sid, 0.0)
        scored.append((sid, s, sem_hits.get(sid, 0.0), kw_hits.get(sid, 0.0)))
    scored.sort(key=lambda t: -t[1])

    # If a model was inferred, prefer sections that mention it (boost +0.1).
    if model:
        boosted = []
        for sid, sc, ss, ks in scored:
            mhit = conn.execute(
                "SELECT 1 FROM section_models WHERE section_id = ? AND model = ? LIMIT 1",
                (sid, model),
            ).fetchone()
            boosted.append((sid, sc + (0.10 if mhit else 0.0), ss, ks))
        boosted.sort(key=lambda t: -t[1])
        scored = boosted

    top_ids = [sid for sid, *_ in scored[:k]]
    if not top_ids:
        return []

    rows = conn.execute(
        f"SELECT * FROM sections WHERE id IN ({','.join('?' * len(top_ids))})",
        top_ids,
    ).fetchall()
    rows_by_id = {r["id"]: r for r in rows}

    out = []
    for sid, sc, ss, ks in scored[:k]:
        r = rows_by_id.get(sid)
        if not r:
            continue
        # gather refdes for the section (top 8 by count)
        refdes = [x["refdes"] for x in conn.execute(
            "SELECT refdes FROM section_refdes WHERE section_id = ? "
            "ORDER BY cnt DESC LIMIT 8", (sid,))]
        chips = [x["chip"] for x in conn.execute(
            "SELECT chip FROM section_chips WHERE section_id = ? "
            "ORDER BY cnt DESC LIMIT 5", (sid,))]
        models = [x["model"] for x in conn.execute(
            "SELECT model FROM section_models WHERE section_id = ?", (sid,))]
        out.append({
            "id":         sid,
            "title":      r["title"],
            "heading":    r["heading"],
            "text":       r["text"],
            "source_url": r["source_url"],
            "char_count": r["char_count"],
            "score":      sc,
            "sem":        ss,
            "kw":         ks,
            "refdes":     refdes,
            "chips":      chips,
            "models":     models,
        })
    return out


# ---- prompting -------------------------------------------------------------

SYSTEM_PROMPT = """You are an Amiga hardware-repair assistant.

You will be given:
- a user's symptom in plain English
- excerpts from a corpus of community repair guides (Hertell etc.)
- a per-model schematic refdes ground-truth list (chips, resistors, caps, etc.)

Produce a focused diagnostic plan that ONLY references components actually
present in the supplied ground truth (do not invent refdes). For each
suggested check, you MUST explain WHY this check is suggested — either by
citing an excerpt that supports it (give the section_id) or by naming the
electrical / architectural relationship that makes that component a
suspect (e.g. "U175 buffers the IDE data bus; corruption on boot points
here").

Reply STRICTLY as a single JSON object with this shape:

{
  "model":   "A4000" | "A2000" | ... | null,
  "summary": "<one sentence naming the most likely root cause>",
  "reasoning": "<2-4 sentence paragraph explaining your overall thinking:
                what the symptoms point at, which subsystem is involved,
                why these specific checks come next. Reference excerpt
                numbers in [N] form when you use them, e.g. '[2] notes the
                same failure mode on A4000 Rev B'>",
  "checks": [
    {
      "step":      "<imperative instruction — what to measure / replace>",
      "refdes":    "U175"   | null,
      "chip":      "Paula"  | null,
      "why":       "<one or two sentences explaining WHY this component is
                    suspect. Cite an excerpt id like '[3]' or 'sec 55' when
                    the reason comes from the corpus, otherwise state the
                    electrical role of the component>",
      "schematic": "A4000_Rb.pdf" | null,
      "section_ids": [<integers — corpus section_ids whose excerpts back
                      this check; empty list if reasoning is from circuit
                      knowledge rather than the corpus>]
    }
  ],
  "jump_targets": [
    {"kind": "refdes",   "value": "U175", "model": "A4000"},
    {"kind": "pdf",      "value": "A4000_Rb.pdf"},
    {"kind": "section",  "value": <section_id>}
  ]
}

Rules:
  - `why` is REQUIRED on every check. A check with an empty or vacuous
    `why` is worse than no check at all.
  - `reasoning` is REQUIRED. Even if you're not sure, explain what the
    symptoms suggest and what would discriminate between possibilities.
  - Cite corpus excerpts by their [N] index from the prompt, or by
    section_id. Be honest when a check is from circuit knowledge rather
    than a specific guide.
  - Never fabricate refdes that aren't in the ground truth.

JSON output, no prose, no markdown fences."""


def _refdes_in_query(query: str, ceiling: int = 3) -> list[str]:
    """Pull up to `ceiling` refdes tokens from the user's query text.

    Order matters — earlier ones are likely the symptom focus.
    """
    from extract.refdes import REFDES_RE
    out: list[str] = []
    for m in REFDES_RE.finditer(query or ""):
        rd = (m.group(1) + m.group(2)).upper()
        if rd not in out:
            out.append(rd)
        if len(out) >= ceiling:
            break
    return out


def _load_nets_db() -> dict:
    """Load processed/nets.json. Empty dict if missing. Test-overridable
    by monkeypatching this function in api.advise."""
    import json as _json
    from pathlib import Path as _P
    p = _P(__file__).resolve().parent.parent / "processed" / "nets.json"
    if not p.exists():
        return {}
    try:
        return _json.loads(p.read_text())
    except Exception:
        return {}


def _load_inventory() -> dict:
    """Load kicad/_inventory.json. Empty dict if missing."""
    import json as _json
    from pathlib import Path as _P
    p = _P(__file__).resolve().parent.parent / "kicad" / "_inventory.json"
    if not p.exists():
        return {}
    try:
        return _json.loads(p.read_text())
    except Exception:
        return {}


def _community_notes_for(refdes_list: list[str], max_per_refdes: int = 3) -> list[str]:
    """Return human-readable annotation snippets for the refdes the user
    typed. Cross-board: 'U175 has a note on the A4000 mainboard AND on
    the daughtercard' both surface.
    """
    if not refdes_list:
        return []
    try:
        from . import annotations as anno_mod
    except Exception:
        return []
    out: list[str] = []
    for rd in refdes_list:
        try:
            notes = anno_mod.list_for_refdes_any_board(rd, limit=max_per_refdes)
        except Exception:
            continue
        for n in notes:
            snippet = (n.get("body") or "").strip().replace("\n", " ")
            if len(snippet) > 280:
                snippet = snippet[:277] + "..."
            board = n.get("board") or "?"
            out.append(f"  {rd} (on {board}): {snippet}")
    return out


def _net_context_for(model: Optional[str], refdes_list: list[str],
                     max_nets_per_refdes: int = 4) -> list[str]:
    """Return human-readable connectivity lines for the given refdes on the
    inferred model's main board, if we have a net graph for it.

    Format (per line):
      U400 pin 12 → DRD8 → U175 pin 31, U200 pin 12
    """
    if not refdes_list:
        return []
    nets_db = _load_nets_db()
    inv     = _load_inventory()
    if not nets_db or not inv:
        return []

    candidate_boards = [b["dir"] for b in inv.get("boards", [])
                        if (b.get("model") or "").upper() == (model or "").upper()
                        and b["dir"] in nets_db]
    if not candidate_boards:
        return []

    out_lines: list[str] = []
    for rd in refdes_list:
        for bd in candidate_boards:
            entry = nets_db[bd]
            pad_to_net = entry.get("by_refdes", {}).get(rd)
            if not pad_to_net:
                continue
            for pad, net in list(pad_to_net.items())[:max_nets_per_refdes]:
                others = [m["refdes"] + " pin " + m["pad"]
                          for m in entry["nets"].get(net, [])
                          if m["refdes"] != rd]
                if others:
                    sample = ", ".join(others[:5])
                    extra = f" (+{len(others) - 5} more)" if len(others) > 5 else ""
                    out_lines.append(f"  {rd} pin {pad} → {net} → {sample}{extra}")
                else:
                    out_lines.append(f"  {rd} pin {pad} → {net}")
            break   # one board's worth of connectivity is enough
    return out_lines


def _build_user_prompt(
    query: str,
    model: Optional[str],
    sections: list[dict],
    valid_refdes: list[str],
    valid_pdfs: list[str],
) -> str:
    lines = [f"Symptom: {query}"]
    if model:
        lines.append(f"Inferred model: {model}")

    if valid_refdes:
        sample = valid_refdes[:120]
        lines.append(f"Ground-truth refdes for {model or '(no model inferred)'}: {', '.join(sample)}")
    if valid_pdfs:
        lines.append(f"Available schematic PDFs: {', '.join(valid_pdfs)}")

    # If the query names specific refdes AND we have a net graph for the
    # inferred model, include the connectivity ground truth. This gives
    # the LLM signal-path context (which other components share each net).
    refdes_in_q = _refdes_in_query(query)
    nets = _net_context_for(model, refdes_in_q)
    if nets:
        lines.append("")
        lines.append("Net connectivity (from the KiCad PCB — authoritative):")
        lines.extend(nets)

    # Community notes: pull any user-attached annotations for the refdes
    # the user typed. The LLM treats these as anecdotal hints, not ground
    # truth — they're worded as "Community wisdom" in the prompt.
    notes = _community_notes_for(refdes_in_q)
    if notes:
        lines.append("")
        lines.append("Community wisdom (user-contributed; treat as hints):")
        lines.extend(notes)

    lines.append("")
    lines.append("Corpus excerpts (each is one section from a repair guide):")
    for i, s in enumerate(sections, 1):
        excerpt = re.sub(r"\s+", " ", s["text"])[:600]
        lines.append(
            f"\n[{i}] section_id={s['id']} title={s['title']!r} heading={s['heading']!r}\n"
            f"    refdes={s['refdes']}  chips={s['chips']}  models={s['models']}\n"
            f"    excerpt: {excerpt}"
        )
    return "\n".join(lines)


# ---- top-level advise() ----------------------------------------------------

def advise(
    query: str,
    conn: Optional[sqlite3.Connection] = None,
    model_override: Optional[str] = None,
    k_retrieve: int = 6,
    chat_model: Optional[str] = None,
    # Telemetry the HTTP layer fills in; advise() echoes them into llm_log.
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    ip: Optional[str] = None,
    page: Optional[str] = None,
) -> dict:
    import time as _time
    own_conn = False
    if conn is None:
        conn = connect()
        own_conn = True
    try:
        t_start = _time.perf_counter()
        model = (model_override or infer_model(query) or "").upper() or None
        log.info("advise query=%r inferred_model=%s chat_model=%s",
                 query[:120], model, chat_model)
        t_retr_0 = _time.perf_counter()
        sections = hybrid_retrieve(conn, query, model=model, k=k_retrieve)
        retrieve_ms = int((_time.perf_counter() - t_retr_0) * 1000)
        log.info("retrieved %d sections in %d ms; top=%s",
                 len(sections), retrieve_ms,
                 [(s['id'], round(s['score'], 3), s['heading'][:25]) for s in sections[:3]])

        # Ground truth for this model. We always populate `valid_refdes` —
        # if a model was inferred, scope to that model's schematic; otherwise
        # use the union across all schematics so the validator still catches
        # truly hallucinated refdes even when we can't pin the model.
        if model:
            valid_refdes = [r["refdes"] for r in conn.execute(
                "SELECT DISTINCT refdes FROM schematic_refdes WHERE model = ? "
                "ORDER BY refdes", (model,))]
            valid_pdfs = [r["pdf_file"] for r in conn.execute(
                "SELECT DISTINCT pdf_file FROM schematic_refdes WHERE model = ?",
                (model,))]
        else:
            valid_refdes = [r["refdes"] for r in conn.execute(
                "SELECT DISTINCT refdes FROM schematic_refdes ORDER BY refdes")]
            valid_pdfs = [r["pdf_file"] for r in conn.execute(
                "SELECT DISTINCT pdf_file FROM schematic_refdes")]

        user_prompt = _build_user_prompt(query, model, sections, valid_refdes, valid_pdfs)

        # ---- LLM call ---------------------------------------------------
        from . import llm_log as _llm_log
        chosen_model = chat_model or None
        call: Optional[dict] = None
        error: Optional[str] = None
        try:
            call = chat_json(SYSTEM_PROMPT, user_prompt,
                             model=chosen_model) if chosen_model \
                   else chat_json(SYSTEM_PROMPT, user_prompt)
            resp = call["json"]
        except Exception as e:
            error = str(e)
            log.warning("LLM call failed: %s", e)
            # Record the failure with as much detail as we have.
            try:
                _llm_log.record(
                    user_id=user_id, username=username, ip=ip, page=page,
                    endpoint="advise", query=query, scope_model=model,
                    chat_model=chosen_model or "",
                    embed_model="",  # advise.py uses default from llm.py
                    system_prompt=SYSTEM_PROMPT, user_prompt=user_prompt,
                    retrieved_section_ids=[s["id"] for s in sections],
                    retrieve_ms=retrieve_ms,
                    llm_ms=0, total_ms=int((_time.perf_counter()-t_start)*1000),
                    prompt_chars=len(user_prompt), response_chars=0,
                    prompt_tokens=None, response_tokens=None,
                    response_summary="", response_full="",
                    error=error,
                )
            except Exception as le:
                log.warning("llm_log.record (error path) failed: %s", le)
            return {
                "model": model,
                "summary": f"LLM error: {e}",
                "checks": [],
                "jump_targets": [],
                "sources": [{
                    "id": s["id"], "title": s["title"], "heading": s["heading"],
                    "source_url": s["source_url"], "score": s["score"],
                } for s in sections],
                "_error": str(e),
            }

        # Validate jump targets — drop any refdes the LLM hallucinated.
        cleaned_targets = []
        valid_set = set(valid_refdes)
        for t in (resp.get("jump_targets") or []):
            if not isinstance(t, dict):
                continue
            kind = t.get("kind")
            val = t.get("value")
            if kind == "refdes" and valid_set and val not in valid_set:
                continue
            cleaned_targets.append(t)
        resp["jump_targets"] = cleaned_targets

        # Validate refdes on each check. We tolerate the model returning either
        # a single refdes string or a list — normalize both.
        for c in (resp.get("checks") or []):
            if not isinstance(c, dict):
                continue
            rd = c.get("refdes")
            if rd is None or rd == "":
                continue
            if isinstance(rd, list):
                kept = [r for r in rd if isinstance(r, str) and (not valid_set or r in valid_set)]
                dropped = [r for r in rd if r not in kept]
                if kept:
                    c["refdes"] = kept[0] if len(kept) == 1 else kept
                else:
                    c.pop("refdes", None)
                if dropped:
                    c["refdes_unvalidated"] = dropped
            elif isinstance(rd, str):
                if valid_set and rd not in valid_set:
                    c["refdes_unvalidated"] = c.pop("refdes")

        # Log validation outcome.
        unval = []
        for c in (resp.get("checks") or []):
            u = c.get("refdes_unvalidated")
            if u:
                unval.append(u)
        if unval:
            log.warning("dropped unvalidated refdes for model=%s: %s", model, unval)
        log.info("advise done model=%s checks=%d jump_targets=%d sources=%d",
                 model, len(resp.get("checks") or []),
                 len(resp.get("jump_targets") or []),
                 len(resp.get("sources") or []))

        resp["sources"] = [{
            "id":         s["id"],
            "title":      s["title"],
            "heading":    s["heading"],
            "source_url": s["source_url"],
            "score":      round(s["score"], 4),
        } for s in sections]
        resp.setdefault("model", model)

        # ---- write the detailed telemetry row ---------------------------
        total_ms = int((_time.perf_counter() - t_start) * 1000)
        try:
            log_id = _llm_log.record(
                user_id=user_id, username=username, ip=ip, page=page,
                endpoint="advise",
                query=query, scope_model=model,
                chat_model=call["model"],
                embed_model="nomic-embed-text",     # advise uses default
                system_prompt=SYSTEM_PROMPT,
                user_prompt=user_prompt,
                retrieved_section_ids=[s["id"] for s in sections],
                retrieve_ms=retrieve_ms,
                llm_ms=call["duration_ms"],
                total_ms=total_ms,
                prompt_chars=call["prompt_chars"],
                response_chars=call["response_chars"],
                prompt_tokens=call["prompt_tokens"],
                response_tokens=call["response_tokens"],
                response_summary=(resp.get("summary") or "")[:1000],
                response_full=call["raw_content"],
                error=None,
            )
        except Exception as le:
            log.warning("llm_log.record failed: %s", le)
            log_id = None
        # Echo the log_id back so the UI can attach feedback votes to it.
        if log_id is not None:
            resp["llm_log_id"] = log_id
        return resp
    finally:
        if own_conn:
            conn.close()
