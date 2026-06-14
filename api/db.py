"""SQLite schema + loader for the knowledge index.

One DB file: `data/knowledge.sqlite` (kept under processed/ so it's gitignored).

Tables:
  sections           one row per (page, section)
  sections_fts       FTS5 mirror of section text + headings
  section_refdes     edge table: (section_id, refdes, count)
  section_chips      edge table: (section_id, chip, count)
  section_models     edge table: (section_id, model)
  section_pdfs       edge table: (section_id, pdf_url)
  sources            one row per crawl source (hertell, eab, ...)

Drops & rebuilds from JSONL each run. Indexing is fast (sub-second for the
hertell corpus); we'll only switch to incremental loads when corpus size
demands it.
"""
from __future__ import annotations
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "processed" / "knowledge.sqlite"
# Auth-side data — users, audit_log, llm_log, annotations, feature_flags,
# advise_feedback — lives in its own SQLite file. Keeping it separate from
# knowledge.sqlite means no corpus-rebuild script (api.db, extract.embed,
# the wiki-rebuild jobs) can touch user data. The 2026-06-14 incident,
# where api.db.build() unlinked the whole file and wiped users + audit +
# llm_log + annotations, is architecturally impossible under this split.
AUTH_DB_PATH = ROOT / "processed" / "auth.sqlite"


SCHEMA = """
DROP TABLE IF EXISTS sources;
DROP TABLE IF EXISTS sections;
DROP TABLE IF EXISTS section_refdes;
DROP TABLE IF EXISTS section_chips;
DROP TABLE IF EXISTS section_models;
DROP TABLE IF EXISTS section_pdfs;
DROP TABLE IF EXISTS sections_fts;
DROP TABLE IF EXISTS schematic_refdes;

CREATE TABLE sources (
  id        INTEGER PRIMARY KEY,
  name      TEXT UNIQUE NOT NULL,    -- 'hertell', 'eab', ...
  base_url  TEXT
);

CREATE TABLE sections (
  id           INTEGER PRIMARY KEY,
  source_id    INTEGER NOT NULL REFERENCES sources(id),
  source_url   TEXT NOT NULL,
  post_id      INTEGER,
  page_type    TEXT,
  title        TEXT,
  heading      TEXT,
  section_idx  INTEGER NOT NULL,     -- 0-based section position within page
  text         TEXT NOT NULL,
  char_count   INTEGER NOT NULL
);
CREATE INDEX idx_sections_source ON sections(source_id);
CREATE INDEX idx_sections_post   ON sections(source_id, post_id);

CREATE VIRTUAL TABLE sections_fts USING fts5(
  title, heading, text,
  content='sections', content_rowid='id',
  tokenize='porter unicode61'
);

CREATE TABLE section_refdes (
  section_id INTEGER NOT NULL REFERENCES sections(id),
  refdes     TEXT NOT NULL,
  cnt        INTEGER NOT NULL,
  PRIMARY KEY (section_id, refdes)
);
CREATE INDEX idx_refdes ON section_refdes(refdes);

CREATE TABLE section_chips (
  section_id INTEGER NOT NULL REFERENCES sections(id),
  chip       TEXT NOT NULL,
  cnt        INTEGER NOT NULL,
  PRIMARY KEY (section_id, chip)
);
CREATE INDEX idx_chips ON section_chips(chip);

CREATE TABLE section_models (
  section_id INTEGER NOT NULL REFERENCES sections(id),
  model      TEXT NOT NULL,
  PRIMARY KEY (section_id, model)
);
CREATE INDEX idx_models ON section_models(model);

CREATE TABLE section_pdfs (
  section_id INTEGER NOT NULL REFERENCES sections(id),
  pdf_url    TEXT NOT NULL,
  PRIMARY KEY (section_id, pdf_url)
);

-- Ground truth: refdes that appear in an AmigaWiki schematic PDF.
-- Used to validate forum-extracted refdes (filters out F12 = keyboard key,
-- R1200 = Hertell's "ReAmiga 1200" shorthand, etc).
CREATE TABLE schematic_refdes (
  model    TEXT NOT NULL,    -- 'A4000', 'A500', ...
  refdes   TEXT NOT NULL,    -- 'U175', 'C443', ...
  pdf_file TEXT NOT NULL,
  PRIMARY KEY (model, refdes, pdf_file)
);
CREATE INDEX idx_schem_refdes_model  ON schematic_refdes(model, refdes);
CREATE INDEX idx_schem_refdes_refdes ON schematic_refdes(refdes);
"""


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _ensure_dir() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def connect_auth(db_path: Path = AUTH_DB_PATH) -> sqlite3.Connection:
    """Open the auth-side SQLite (users / audit_log / llm_log /
    annotations / feature_flags / advise_feedback). Caller closes."""
    AUTH_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def build(
    jsonl_paths: dict[str, Path],
    db_path: Path = DB_PATH,
    schematic_refdes_path: Path | None = None,
) -> dict:
    """(Re)build the knowledge DB from per-source JSONL files.

    jsonl_paths: {source_name: jsonl_path}, e.g. {'hertell': Path(...)}
    schematic_refdes_path: processed/schematic_refdes.json (optional).
    """
    _ensure_dir()
    # Belt-and-suspenders: take a backup snapshot of every processed/*.sqlite
    # BEFORE we touch the file. Even though the in-place rebuild below is
    # supposed to preserve aux tables (see comment further down), one bug
    # is enough to lose users/audit/llm_log/annotations forever — and we
    # already had one. The snapshot covers the next bug too.
    if db_path.exists():
        try:
            from . import db_backup
            db_backup.snapshot(stamp="pre-rebuild")
        except Exception as e:
            # Don't refuse to rebuild because the backup couldn't write
            # — print and continue; the in-place rebuild is still safe.
            print(f"  warning: pre-rebuild snapshot failed: {e}")
    # The SCHEMA below `DROP TABLE IF EXISTS` each corpus table and
    # recreates it — that's idempotent and SAFE for the aux tables
    # (users, audit_log, llm_log, annotations, feature_flags,
    # advise_feedback, section_embeddings) which are NOT in SCHEMA and
    # are created lazily by auth/llm_log/annotations/feedback modules.
    # Earlier this function unlinked the whole file, which nuked those
    # aux tables on every rebuild — see CHANGELOG / docs/data-pipeline.md.
    conn = connect(db_path)
    conn.executescript(SCHEMA)

    counts = {"sources": 0, "sections": 0, "refdes": 0, "chips": 0,
              "models": 0, "pdfs": 0, "schem_refdes": 0}

    # 1) Load schematic ground truth (optional).
    if schematic_refdes_path is not None and schematic_refdes_path.exists():
        with conn:
            schem = json.loads(schematic_refdes_path.read_text())
            for pdf_fn, info in schem.get("by_pdf", {}).items():
                model = info.get("model")
                if not model:
                    continue
                for rd in info.get("refdes", []):
                    conn.execute(
                        "INSERT OR IGNORE INTO schematic_refdes "
                        "(model, refdes, pdf_file) VALUES (?,?,?)",
                        (model, rd, pdf_fn))
                    counts["schem_refdes"] += 1

    with conn:
        for source_name, jsonl_path in jsonl_paths.items():
            if not jsonl_path.exists():
                continue
            cur = conn.execute(
                "INSERT INTO sources (name, base_url) VALUES (?, ?)",
                (source_name, _base_url_for(source_name)),
            )
            source_id = cur.lastrowid
            counts["sources"] += 1

            for line in jsonl_path.read_text(encoding="utf-8").splitlines():
                page = json.loads(line)
                title = page.get("title") or ""
                post_id = page.get("post_id")
                page_type = page.get("page_type") or ""
                source_url = page.get("source_url") or ""

                for idx, sec in enumerate(page.get("sections", [])):
                    text = sec.get("text") or ""
                    heading = sec.get("heading") or ""
                    # For YouTube sections we deep-link each section to the
                    # exact moment in the video by appending &t=<sec>s.
                    sec_url = source_url
                    start_sec = sec.get("start_sec")
                    if page_type == "youtube" and start_sec is not None:
                        glue = "&" if "?" in sec_url else "?"
                        sec_url = f"{sec_url}{glue}t={int(start_sec)}s"
                    cur = conn.execute(
                        """INSERT INTO sections
                            (source_id, source_url, post_id, page_type,
                             title, heading, section_idx, text, char_count)
                           VALUES (?,?,?,?,?,?,?,?,?)""",
                        (source_id, sec_url, post_id, page_type,
                         title, heading, idx, text, len(text)),
                    )
                    sid = cur.lastrowid
                    counts["sections"] += 1

                    # FTS5
                    conn.execute(
                        "INSERT INTO sections_fts (rowid, title, heading, text) "
                        "VALUES (?, ?, ?, ?)",
                        (sid, title, heading, text),
                    )

                    for k, v in (sec.get("refdes") or {}).items():
                        conn.execute(
                            "INSERT INTO section_refdes (section_id, refdes, cnt) "
                            "VALUES (?,?,?)", (sid, k, v))
                        counts["refdes"] += 1
                    for k, v in (sec.get("custom_chips") or {}).items():
                        conn.execute(
                            "INSERT INTO section_chips (section_id, chip, cnt) "
                            "VALUES (?,?,?)", (sid, k, v))
                        counts["chips"] += 1
                    for m in (sec.get("models") or []):
                        conn.execute(
                            "INSERT OR IGNORE INTO section_models (section_id, model) "
                            "VALUES (?,?)", (sid, m))
                        counts["models"] += 1
                    for pdf in (sec.get("linked_pdfs") or []):
                        conn.execute(
                            "INSERT OR IGNORE INTO section_pdfs (section_id, pdf_url) "
                            "VALUES (?,?)", (sid, pdf))
                        counts["pdfs"] += 1

    conn.close()
    return counts


def _base_url_for(source: str) -> str:
    return {
        "hertell":   "https://wordpress.hertell.nu/",
        "amigawiki": "https://www.amigawiki.org/",
        "eab":       "https://eab.abime.net/",
        "youtube":   "https://www.youtube.com/",
    }.get(source, "")


if __name__ == "__main__":
    import sys
    counts = build(
        {
            "hertell": ROOT / "processed" / "hertell" / "posts.jsonl",
            "eab":     ROOT / "processed" / "eab"     / "posts.jsonl",
            "youtube": ROOT / "processed" / "youtube" / "posts.jsonl",
        },
        schematic_refdes_path=ROOT / "processed" / "schematic_refdes.json",
    )
    print(f"built {DB_PATH}")
    for k, v in counts.items():
        print(f"  {k:<12} {v}")
