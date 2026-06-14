# Retrieval

Three search modes share the same `sections` corpus:

| Mode | Endpoint | Backed by | When to use |
|------|----------|-----------|-------------|
| **Keyword (FTS5)** | `/api/search`, `/api/filter` (`q=...`) | `sections_fts` virtual table | precise phrases, refdes/chip names |
| **Semantic** | `/api/semantic` | `section_embeddings` blob + Python cosine | natural-language symptom phrases |
| **Hybrid** | `advise()` retrieval (`api/advise.py:hybrid_retrieve`) | both + a 60/40 blend + model boost | symptom-to-checks advisor |

There's also the structured **filter** endpoint `/api/filter` which
combines optional FTS5 with refdes / chip / model / source ANDs and
returns facet counts across the full filtered set. It's what powers the
unified Search tab.

## Storage

### `sections` table

```sql
CREATE TABLE sections (
  id           INTEGER PRIMARY KEY,
  source_id    INTEGER NOT NULL REFERENCES sources(id),
  source_url   TEXT NOT NULL,
  post_id      INTEGER,
  page_type    TEXT,
  title        TEXT,
  heading      TEXT,
  section_idx  INTEGER NOT NULL,
  text         TEXT NOT NULL,
  char_count   INTEGER NOT NULL
);
```

One row per `Section` in a `Page`. `section_idx` is the 0-based position
within the page, so re-loads keep deterministic ordering. The four edge
tables `section_refdes`, `section_chips`, `section_models`,
`section_pdfs` carry `(section_id, value[, cnt])`.

### `sections_fts` (FTS5)

```sql
CREATE VIRTUAL TABLE sections_fts USING fts5(
  title, heading, text,
  content='sections', content_rowid='id',
  tokenize='porter unicode61'
);
```

External-content FTS5: `sections_fts` doesn't store its own copy of the
text; it sits on top of `sections` keyed by rowid. The `porter` stemmer
is what makes "boots" find sections that say "booting".

FTS5 query syntax is exposed verbatim. Users can write
`paula NEAR/5 audio`, `"yellow screen"`, or `refdes:U175` (the last
isn't FTS5 — it goes through `/api/filter`'s structured `refdes=`
param, see below).

### `section_embeddings` table

```sql
CREATE TABLE section_embeddings (
  section_id INTEGER PRIMARY KEY REFERENCES sections(id),
  model      TEXT NOT NULL,
  vec        BLOB NOT NULL    -- 768 little-endian floats
);
```

`extract.embed` populates this; the model is `nomic-embed-text` (Ollama
default), dim 768. Cosine similarity is computed in Python at query
time:

```python
def _cosine(a, b):
    s = sum(x*y for x, y in zip(a, b))
    na = sqrt(sum(x*x for x in a))
    nb = sqrt(sum(y*y for y in b))
    return s / (na*nb) if na and nb else 0.0
```

For ~10 k sections this is around 50 ms. The
[sqlite-vec migration](roadmap.md#feature-6--sqlite-vec-semantic-store)
replaces this with an ANN index when the corpus gets bigger.

### `schematic_refdes` ground truth

```sql
CREATE TABLE schematic_refdes (
  model    TEXT NOT NULL,
  refdes   TEXT NOT NULL,
  pdf_file TEXT NOT NULL,
  PRIMARY KEY (model, refdes, pdf_file)
);
```

Built by `extract.pdf_refdes`. The advise() pipeline reads this to
validate LLM-suggested refdes — see "advise" section below.

## Endpoints

### `/api/search` — pure FTS5

Simple FTS5 query against `sections_fts`. Returns rank-ordered hits
with `snippet(sections_fts, 2, '<mark>', '</mark>', '…', 18)` for
highlighted excerpts.

### `/api/semantic` — pure cosine

Embed the query with `nomic-embed-text`, scan `section_embeddings`,
return top-K by cosine. Optional `model=A4000` to scope to sections
tagged with that model.

### `/api/filter` — structured + FTS5 + facets

The workhorse for the unified Search tab. Combines:

- `refdes=U175,U176` — comma-list OR within the field
- `chip=Paula,Lisa` — same
- `model=A4000,A3000` — same
- `source=hertell,eab` — same (see [sources.md](sources.md))
- `q=yellow+screen` — optional FTS5
- `min_chars=`, `max_chars=`
- `sort=score|chars|title|recent`

Across fields the filters are AND-ed. `score` is the sum of refdes-cnt
+ chip-cnt for the matched filters, so a section that mentions U175
five times outranks a section that mentions it once.

Facets are computed across the **full filtered set**, not just the
page:

```json
"facets": {
  "refdes":  [{"refdes": "U175", "n": 12}, ...],
  "chips":   [{"chip":   "Paula","n": 18}, ...],
  "models":  [{"model":  "A4000","n": 41}, ...],
  "sources": [{"source": "youtube","n":102},
              {"source": "eab",    "n": 55},
              {"source": "hertell","n": 23}]
}
```

The frontend renders each facet as clickable pills that extend the
inline filter (`refdes:U175 → refdes:U175,U176`).

The source facet is derived via a SQL CASE expression (see
`api/server.py:_source_case_sql`):

```sql
CASE
  WHEN s.source_url LIKE '%youtube.com%' THEN 'youtube'
  WHEN s.source_url LIKE '%hertell%'     THEN 'hertell'
  WHEN s.source_url LIKE '%eab.abime%'   THEN 'eab'
  WHEN s.source_url LIKE '%amigawiki%'   THEN 'amigawiki'
  ELSE 'other'
END
```

Hard-coded mapping; one line per new crawler — see
[extending.md](extending.md).

## Hybrid retrieval (used by `advise()`)

The advisor's retrieval is **not** any of the three endpoints above —
it's a dedicated function `api.advise.hybrid_retrieve` that blends
keyword + semantic + a model boost in one pass:

```
sem_score   = cosine(query_embedding, section_embedding)
kw_score    = 1 / (1 + (-fts_rank) * 0.05)          # normalised 0..1
combined    = 0.6 * sem_score + 0.4 * kw_score
if inferred_model and section is tagged with that model:
    combined += 0.10                                # model boost
return top k_retrieve sections by combined score
```

The blend ratio is empirical: 60/40 toward semantic gives natural-
language queries the upper hand without losing exact-phrase precision.
The +0.1 model boost is enough to push a same-model section above an
otherwise-tied cross-model section, without overriding a much-stronger
hit on another model.

`hybrid_retrieve` enriches each returned section with the refdes / chip
/ model edge data so the advise() prompt can be built without extra
queries.

## `advise()` prompt + JSON schema

`api/advise.py` is the symptom-to-checks advisor. Pipeline:

1. `infer_model(query)` — first KNOWN_MODEL_PATTERN match in the query
   text, or `None`.
2. `hybrid_retrieve(conn, query, model=model, k=k_retrieve)`.
3. Build the user prompt:

   ```
   Symptom: <query>
   Inferred model: A4000
   Ground-truth refdes for A4000: U101, U200, U300, ... (up to 120 most relevant)
   Available schematic PDFs: A4000_Rb.pdf

   Corpus excerpts (each is one section from a repair guide):

   [1] section_id=12 title="Amiga 4000 yellow screen on boot" heading="…"
       refdes=['U175', 'C443'] chips=['Paula'] models=['A4000']
       excerpt: <up to 600 chars>

   [2] section_id=34 …
   ```

4. `llm.chat_json(SYSTEM_PROMPT, user_prompt, model=chat_model)` with
   `format=json`, `temperature=0.1`.
5. Validate the response:
   - drop `jump_targets[].value` whose kind is `refdes` but the value
     isn't in `valid_refdes`
   - on each `checks[]`, drop `refdes` not in `valid_refdes`
     (move to `refdes_unvalidated` so admins can see)
6. Project enriched sections into `resp["sources"]`.
7. Write a row into `llm_log` with full prompt + response + token
   counts + 3 timing buckets.

The system prompt asks for a single JSON object:

```json
{
  "model":   "A4000" | "A2000" | ... | null,
  "summary": "<one sentence root cause>",
  "reasoning": "<2-4 sentence paragraph explaining overall thinking,
                citing excerpt [N] form>",
  "checks": [
    {
      "step":      "imperative instruction",
      "refdes":    "U175"   | null,
      "chip":      "Paula"  | null,
      "why":       "<one or two sentences explaining WHY this is suspect.
                    Cite excerpt id like '[3]' when corpus-backed,
                    otherwise state the electrical role>",
      "schematic": "A4000_Rb.pdf" | null,
      "section_ids": [<integers — corpus section_ids backing this check>]
    }
  ],
  "jump_targets": [
    {"kind": "refdes",  "value": "U175", "model": "A4000"},
    {"kind": "pdf",     "value": "A4000_Rb.pdf"},
    {"kind": "section", "value": <section_id>}
  ]
}
```

The `why` field is non-optional. The prompt enforces:

> A check with an empty or vacuous `why` is worse than no check at all.

This is what guarantees that the Ask AI UI can render a "why are we
checking U175" tooltip for every suggestion, even when the suggestion
comes purely from circuit knowledge rather than a corpus citation.

## Telemetry — `llm_log`

Every advise() call (success or error) writes a row:

| Column | What |
|--------|------|
| `ts` | unix seconds |
| `user_id`, `username`, `ip`, `page` | from the request |
| `endpoint` | `'advise'` (one column for future endpoint types) |
| `chat_model` | the model actually used |
| `embed_model` | nomic-embed-text |
| `scope_model` | inferred Amiga model (`A4000`, etc.) |
| `query` | raw user query |
| `system_prompt`, `user_prompt` | full text sent to Ollama |
| `retrieved_section_ids` | JSON array of `[id, id, ...]` |
| `prompt_chars`, `response_chars` | |
| `prompt_tokens`, `response_tokens` | from Ollama's `prompt_eval_count` / `eval_count` |
| `retrieve_ms`, `llm_ms`, `total_ms` | per-stage timings |
| `response_summary` | LLM's `summary` field, capped at 1 000 chars |
| `response_full` | raw model output (full JSON string) |
| `error` | error message on failure path |

Admin endpoints:

- `GET /api/admin/llm-log?limit=&user_id=` — recent calls (lightweight
  projection)
- `GET /api/admin/llm-log/stats?since_hours=24` — model breakdown +
  token totals + error count
- `GET /api/admin/llm-log/{id}` — full detail incl. prompt + response

UI lives in `viewer/admin.html` under the "LLM log" tab.

## Tuning knobs

| Lever | Effect |
|-------|--------|
| `k_retrieve` (default 6) | how many sections enter the LLM prompt |
| `0.6 / 0.4` blend | sem vs kw weight in hybrid score |
| `+0.10` model boost | how aggressively to prefer same-model sections |
| `excerpt[:600]` cap | per-section text included in prompt |
| `valid_refdes[:120]` | how many ground-truth refdes go into the prompt |
| `temperature=0.1` | LLM creativity vs determinism |
| `nomic-embed-text` dim 768 | embedding model |

None of these are exposed at the API level today — adjust in
`api/advise.py` if you need to tune.

## Failure modes & their fixes

| Symptom | Cause | Fix |
|---------|-------|-----|
| `LLM returned non-JSON` | model couldn't comply with `format=json` | switch `CHAT_MODEL` to one that supports JSON mode (`nemotron`, `llama3.1+`); the fallback `{}` parser tries to extract braces from the raw content |
| All checks ungrounded | `schematic_refdes` empty | run `extract.pdf_refdes` |
| Refdes hallucinations frequent | model isn't reading the ground-truth list | bump `valid_refdes[:120]` cap; switch to a stronger model |
| Semantic results irrelevant | embedding cache stale | drop `section_embeddings` and re-run `extract.embed` |
| FTS5 syntax errors | user query has unbalanced quote | `/api/search` and `/api/filter`'s `q=` are passed as-is; the unified Search tab quotes user input client-side; bare endpoints may 500 on bad syntax — wrap in try/except if you expose them publicly |
| `403 Forbidden` on `/api/admin/llm-log` | not logged in as admin | grant via the admin page or `auth.set_admin(user_id, True)` |
