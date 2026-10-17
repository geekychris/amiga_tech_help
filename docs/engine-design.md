# Gravel — a graph + retrieval engine

This is the design for an embedded, schema-driven, multi-modal retrieval
engine that BoingTrace will be the first consumer of. The engine is
domain-neutral: BoingTrace contributes a TOML schema and ingestion
adapters, but the engine knows nothing about Amigas.

Status (2026-06-25):

- **M1–M3** implemented at `../../gravel` (separate repo, dual MIT/Apache).
  50 unit + integration tests pass.
- **M4 (HTTP server)** done: `gravel-server` (axum) exposes
  `/v1/query`, `/v1/upsert-node`, `/v1/upsert-edge`, `/v1/neighbors`,
  `/v1/schema`, `/v1/stats`. Reverse-proxied from BoingTrace at
  `/api/admin/gravel/*` behind `is_admin`.
- **M5 (ingest adapters)** done: `amiga_knowledge/ingest/` populates
  the graph from the existing structured artefacts. End-state node
  counts: Model 9, Chip 22, RefdesSlot ~2900, Net ~2900,
  Document 352, Symptom 29, Event 7, Test 12, Replacement 11.
- **M6 (causal mini-graph)** done: 23 hand-curated cause chains
  encode the highest-yield Amiga failure modes.
- **M7 (graph viewer)** done: reusable Cytoscape-based UI in
  `gravel-server/static/`, mirrored into BoingTrace at
  `viewer/admin-graph.html` behind admin auth.
- **HNSW** still deferred to v0.2 — current vector registry is
  brute-force in-memory behind the same public API HNSW will keep.
- **PyO3 binding** also deferred — the HTTP client suffices for the
  Python side of BoingTrace; PyO3 is a v0.2 performance optimisation.

---

## 1. Goals

- **First-class typed nodes** with rich multi-fielded metadata (text,
  keyword, tag, scalar, vector, ref, opaque JSON).
- **First-class typed edges** with their own properties (weight,
  evidence, timestamp), queryable in their own right.
- **Four composable search modes** in one query: FTS (BM25), vector
  (HNSW kNN), structured (predicates over fields), traversal (typed
  multi-hop).
- **Declared score fusion** — the engine owns hybrid ranking, not the
  caller.
- **Strict schema** — writes that don't match the declared types are
  rejected. Schema drives index creation.
- **Embedded first** (PyO3, in-process) with an HTTP server available
  for non-Python consumers.
- **Domain-neutral** — same engine can host an Amiga repair graph, a
  movie graph, a research-papers graph. Schema is the only knob.

## 2. Non-goals (for v0)

- Distributed storage. Single-node embedded.
- ACID multi-statement transactions across nodes + indexes. We get
  redb's transaction story for the graph; index updates are eventually
  consistent within ~milliseconds.
- A bespoke query language. JSON predicates only. Cypher / SPARQL /
  GraphQL front-ends can sit on top later.
- A web UI. The engine ships with `gravel` (CLI) + `gravel-py` (Python)
  + `gravel-server` (HTTP). UI is the consumer's problem.

## 3. Stack

| Concern | Pick | Notes |
|---|---|---|
| Language | Rust 2024 edition | |
| Graph storage | redb | embedded, ACID, no daemon |
| FTS index | Tantivy | one index per `(node_type, text_field)` |
| Vector index | hnsw-rs | one index per `(node_type, vector_field)` |
| Serialization | rmp (msgpack) | node/edge records |
| HTTP server | axum | optional crate, off by default |
| Python binding | PyO3 + maturin | published as `gravel-py` |
| Schema | TOML | declarative, reloadable on open |

## 4. Repo layout

```
gravel/                       new repo (separate from amiga_knowledge)
├── Cargo.toml                  workspace
├── crates/
│   ├── gravel-core/            storage, indexes, schema enforcement
│   ├── gravel-query/           JSON DSL parser + planner + executor
│   ├── gravel-cli/             gravel command-line tool
│   ├── gravel-server/          axum HTTP server (feature-gated)
│   └── gravel-py/              PyO3 binding (maturin build)
├── schemas/                  example schemas
│   ├── movies.toml
│   └── papers.toml
└── docs/
    ├── README.md
    ├── schema.md
    ├── query-dsl.md
    └── architecture.md
```

BoingTrace stays where it is. Its schema lives in
`amiga_knowledge/schema/boingtrace.toml`, and the existing `extract/*`
and `api/*` modules import `gravel-py`.

## 5. Schema format

TOML, validated at engine open. Reloading is a separate operation that
must verify backward-compatibility (additive only for v0).

```toml
[engine]
name    = "boingtrace"
version = "0.1.0"

# ---------------- node types ----------------

[[node_types]]
name = "Chip"
[node_types.fields]
key       = { kind = "keyword", required = true, unique = true }
label     = { kind = "text",    required = true }
aliases   = { kind = "tag" }                          # multi-valued keyword
package   = { kind = "keyword" }
pinout    = { kind = "json" }                         # opaque blob, no index
embedding = { kind = "vector", dim = 768, metric = "cosine" }

[[node_types]]
name = "RefdesSlot"
[node_types.fields]
key      = { kind = "keyword", required = true, unique = true }   # "A2000:U500"
board    = { kind = "keyword", required = true }
refdes   = { kind = "keyword", required = true }
sheet    = { kind = "keyword" }
x_mm     = { kind = "float" }
y_mm     = { kind = "float" }

[[node_types]]
name = "Symptom"
[node_types.fields]
key         = { kind = "keyword", required = true, unique = true }
label       = { kind = "text",    required = true }
description = { kind = "text" }
models      = { kind = "tag" }
embedding   = { kind = "vector", dim = 768, metric = "cosine" }

# ---------------- edge types ----------------

[[edge_types]]
name = "located_at"
from = "RefdesSlot"
to   = "Chip"
[edge_types.properties]
confidence = { kind = "float" }
source     = { kind = "keyword" }       # 'kicad' | 'pdf-ocr' | 'manual'

[[edge_types]]
name = "caused_by"
from = "Symptom"
to   = "Chip"                            # or "Event", via union below
[edge_types.properties]
weight       = { kind = "float" }
evidence_ref = { kind = "ref" }          # points at a Document node
```

Field kinds:

| Kind | Indexed as | Notes |
|---|---|---|
| `keyword` | exact (hash), can be `unique` | reject duplicates on insert |
| `text` | Tantivy FTS | BM25 ranking |
| `tag` | per-value inverted | multi-valued; supports `contains` |
| `int`, `float`, `datetime` | B-tree | range predicates |
| `bool` | hash | |
| `vector` | HNSW per `(type, field)` | `dim`, `metric` required |
| `ref` | hash (target node_id) | typed reference to another node |
| `json` | none | opaque blob, retrieve-only |

Strictness:

- Required fields must be present on write — `EngineError::MissingField`.
- Unknown fields rejected — `EngineError::UnknownField`. (Use `json` for
  free-form payload.)
- Unique fields enforce uniqueness inside their type — `EngineError::Duplicate`.
- Type mismatches rejected — `EngineError::TypeMismatch`.

## 6. Storage layout (redb)

Tables inside one redb file:

```
nodes_by_id          NodeId           -> NodeRecord (msgpack)
nodes_by_key         (TypeId, Key)    -> NodeId
edges_by_id          EdgeId           -> EdgeRecord (msgpack)
edges_out            (NodeId, EdgeTy) -> Vec<EdgeId>
edges_in             (NodeId, EdgeTy) -> Vec<EdgeId>
type_meta            TypeId           -> TypeSchema snapshot
counters             "node" | "edge"  -> u64
schema_version       ()               -> u32
```

`NodeRecord` and `EdgeRecord` are msgpack-encoded. Field values inside
them are typed at the schema level, untyped inside the blob.

Tantivy and HNSW live in sibling directories next to the redb file:

```
store/
├── graph.redb
├── fts/
│   ├── Chip.label/                  Tantivy index
│   ├── Symptom.label/
│   └── Symptom.description/
└── hnsw/
    ├── Chip.embedding.hnsw
    └── Symptom.embedding.hnsw
```

Write path: redb transaction commits first → index updates fire on a
write-behind queue. A boot-time consistency check rebuilds any index
older than the redb's `schema_version`.

## 7. Query DSL

Single JSON document. All clauses optional except `select`. Order
described below is the planner's order; callers don't need to order
fields.

```json
{
  "select": "Symptom",
  "where": {
    "models.contains": "A2000",
    "tags.contains":   "video"
  },
  "text": {
    "field": "description",
    "q":     "green screen after battery",
    "boost": 1.0
  },
  "vector": {
    "field": "embedding",
    "q_vec": [0.123, 0.456, "..."],
    "k":     20
  },
  "traverse": {
    "from":      "$matches",
    "edges":     ["caused_by", "diagnosed_by", "replaces"],
    "direction": "out",
    "max_depth": 3,
    "collect":   "nodes"
  },
  "fuse": {
    "text":   0.4,
    "vector": 0.6,
    "boost": [
      { "if": { "models.contains": "$scope" }, "by": 0.1 }
    ]
  },
  "limit":  10,
  "offset": 0,
  "params": { "$scope": "A2000" }
}
```

Planner phases:

1. **Filter** — apply `where` to produce a candidate set (uses keyword /
   tag / scalar indexes; if multiple predicates, intersect).
2. **Score** — run `text` (BM25) and `vector` (kNN with the candidate
   set as pre-filter) in parallel; merge by `fuse`.
3. **Boost** — apply `fuse.boost` rules.
4. **Traverse** (optional) — starting from `$matches`, walk edges,
   collect either `nodes` or `paths`.
5. **Page** — apply `limit` / `offset`.

`$matches` and `$params` are positional references. The query parser
substitutes them before execution; this keeps the DSL fully JSON
(no embedded scripting language).

Edge-side queries:

```json
{
  "select_edge": "caused_by",
  "where": { "weight.gte": 0.5 },
  "from":  { "type": "Symptom", "key": "green-screen-A2000" }
}
```

## 8. Python API

`gravel-py` exposes a small surface:

```python
import gravel

# open / create
eng = gravel.open("./store", schema="schemas/boingtrace.toml")

# upsert
chip_id = eng.upsert_node("Chip", {
    "key": "8372A",
    "label": "Fat Agnus",
    "aliases": ["8372", "Agnus"],
    "package": "PLCC84",
    "embedding": vec768,
})

eng.upsert_edge(
    "located_at",
    from_=("RefdesSlot", "A2000:U500"),
    to=("Chip", "8372A"),
    props={"confidence": 1.0, "source": "kicad"},
)

# bulk
with eng.batch() as b:
    for row in rows:
        b.upsert_node("Symptom", row)
# commits + indexes on __exit__

# query
hits = eng.query({
    "select": "Symptom",
    "text":   {"field": "description", "q": "green screen battery"},
    "vector": {"field": "embedding", "q_vec": vec, "k": 20},
    "fuse":   {"text": 0.4, "vector": 0.6},
    "limit":  10,
})
for h in hits:
    print(h.node.key, h.score, h.node.fields["label"])

# traverse standalone
graph = eng.traverse(
    start=[("Symptom", "green-screen-A2000")],
    edges=["caused_by", "diagnosed_by", "replaces"],
    max_depth=3,
)
```

Bulk ingest goes through `batch()`, which holds the redb write
transaction open and flushes index updates on commit. Expected
throughput at v0: ~50k node upserts/sec for small nodes without
embeddings, ~5k/sec with 768-D embeddings (HNSW insert is the bottleneck).

## 9. HTTP server (deferred to v0.2)

Same JSON DSL over POST. Schema:

```
POST /v1/query              body: query JSON                 -> hits
POST /v1/nodes/:type        body: fields                     -> node id
PATCH /v1/nodes/:type/:key  body: partial fields             -> node id
POST /v1/edges/:type        body: {from, to, props}          -> edge id
POST /v1/traverse           body: traverse JSON              -> graph
GET  /v1/schema             ->                                  current schema
GET  /v1/stats              ->                                  counts per type
```

Off by default. Built with `cargo build --features server`.

## 10. BoingTrace domain schema

Concrete `schema/boingtrace.toml` to be written when the engine is
ready:

### Node types

| Type | Purpose | Identity |
|---|---|---|
| `Model` | A2000, A4000, etc. | `key=A2000` |
| `Chip` | Fat Agnus, Paula | `key=8372A` |
| `RefdesSlot` | physical position on a board | `key=A2000:U500` |
| `Net` | electrical net | `key=A2000:LEFT_AUDIO` |
| `Symptom` | green screen, no audio, no boot | `key=green-screen` |
| `Test` | "scope pin 84 of Fat Agnus for 7.16 MHz" | `key=sha1(text)` |
| `Replacement` | "pull-and-socket Agnus" | `key=replace-agnus` |
| `Document` | one section / one PDF page / one forum post | `key=src:url:section_idx` |
| `Event` | battery-leak, cap-rot, ESD-event | `key=battery-leak` |

### Edge types

| Kind | From | To | Notes |
|---|---|---|---|
| `located_at` | RefdesSlot | Chip | which chip lives in that slot |
| `connected_via` | RefdesSlot | Net | one edge per pin attachment |
| `manifests` | Symptom | Model | which models exhibit this |
| `caused_by` | Symptom | Chip / Event | with `weight`, `evidence_ref` |
| `diagnosed_by` | Symptom | Test | suggested diagnostic |
| `replaces` | Replacement | Chip | "this replacement targets that chip" |
| `mentions` | Document | any | crawled-corpus citation |
| `applies_to` | Document | Model | model scope of a document |

The example question — "Why does an A2000 show a green screen after
replacing the battery?" — becomes:

```json
{
  "select": "Symptom",
  "where":  { "models.contains": "A2000", "tags.contains": "video" },
  "text":   { "field": "description", "q": "green screen battery" },
  "vector": { "field": "embedding", "q_vec": "...", "k": 20 },
  "traverse": {
    "from": "$matches",
    "edges": ["caused_by", "diagnosed_by", "replaces"],
    "max_depth": 3,
    "collect": "paths"
  },
  "fuse": { "text": 0.4, "vector": 0.6 }
}
```

Top symptom node → walk `caused_by` to `Event(battery-leak)` and
`Chip(8372A)` → `diagnosed_by` to specific tests → `replaces` to
replacement chips. The LLM gets a structured graph fragment as
context, not a flat list of paragraphs.

## 11. Cutover plan in BoingTrace

Both backends ship side-by-side throughout. `RETRIEVE_BACKEND` env var
switches the advisor between them. Engine starts as shadow, ends as
primary.

| Phase | What lands | SQLite role | Engine role |
|---|---|---|---|
| 0 | engine MVP (storage + text + vector + structured + traverse + PyO3) | — | — |
| 1 | shadow ingest: `extract/*` writes to engine alongside SQLite | canonical | mirror |
| 2 | shadow read: `advise.py` queries both, logs diffs | canonical | comparison |
| 3 | primary read: env var flips, validator unchanged | fallback | canonical |
| 4 | new corpora (service manuals, datasheets, ROM docs) ingested only to engine; causal graph lives only in engine | retiring | canonical + extended |
| 5 | HTTP server enabled, MCP server wraps it | retiring | canonical, multi-client |

SQLite never goes away entirely — logs, auth, feature flags, audit,
llm_log, advise_feedback, annotations stay there. Only the corpus +
entity graph moves.

## 12. What lives where after cutover

```
amiga_knowledge/
├── schema/boingtrace.toml         engine schema
├── extract/
│   ├── ingest_corpus.py             Sections + edges → Document nodes
│   ├── ingest_kicad.py              kicad_*.json → RefdesSlot/Net/Chip
│   ├── ingest_symptoms.py           symptom taxonomy → Symptom nodes
│   └── ingest_causal.py             curated cause chains → caused_by edges
├── api/
│   ├── advise.py                    one engine query + validator
│   ├── server.py                    same endpoints
│   └── llm.py
├── processed/
│   ├── store/                       NEW: engine data dir
│   └── (existing SQLite + JSON files retire here)
└── ...
```

## 13. Test strategy

`gravel`:

- Unit per crate. Storage round-trips, schema strictness, planner phase
  ordering, fuse arithmetic.
- Property tests: any valid query plan returns the same hits set
  regardless of clause order in the JSON.
- Fixture corpora: a 100-node movie graph and a 200-node BoingTrace
  fixture (boards + chips + symptoms + sample documents).

BoingTrace:

- Existing `tests/test_advise.py` is the model — run it under both
  backends in phase 2 and assert equivalence (top-k overlap ≥ threshold).
- New: `tests/test_engine_ingest.py` for each ingest adapter.
- New: `tests/test_causal_graph.py` for the "green screen after
  battery" composed query.

## 14. Open items

- **Edge directionality default**. Most queries want bidirectional
  traversal. v0 plan: `direction = "out" | "in" | "both"`, default
  `"both"`. Tagged on each `traverse` call.
- **Vector pre-filter cost**. HNSW with strict pre-filter can degrade
  badly when the filter is narrow. Plan: if pre-filter selectivity
  < 1%, run filter post-hoc and oversample (`k * 5`).
- **Schema evolution**. v0 supports additive only (new node types, new
  fields, new edge types). Destructive migrations need a versioned
  migration story we'll design when we hit it.
- **Embedded write concurrency**. redb supports one writer + many
  readers. For BoingTrace's ingest-then-serve workload that's fine.
  Multi-writer is a v1+ concern (probably "switch to LMDB or a
  log-structured backend").
- **Crash recovery for indexes**. Tantivy and HNSW each have their own
  durability stories. Plan: on open, compare engine's `schema_version`
  to each index's recorded version; rebuild any index that's stale.
  Acceptable cost at our corpus size (low-thousands of nodes per index).

## 15. Milestones

- **M1** (engine v0): schema parser, redb storage, structured queries,
  Tantivy text, JSON DSL, PyO3 binding. End-state: can stand up a
  movies graph with FTS.
- **M2**: HNSW vector indexes + fuse stage. End-state: hybrid retrieval
  matches the existing BoingTrace SQLite advisor on the test corpus.
- **M3**: edge types + traversal. End-state: causal-graph queries
  return paths.
- **M4** (BoingTrace shadow): ingest adapters; shadow read against
  SQLite. End-state: parity logged, no user-visible change.
- **M5** (BoingTrace primary): env var flip. End-state: engine canonical.
- **M6**: new corpora ingested + causal graph curated.
- **M7**: HTTP server + MCP.
