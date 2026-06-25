"""Run the worked-example query end-to-end against the populated graph.

  Q: Why does an Amiga 2000 show a green screen after replacing the battery?

Expected:
  - top Symptom hit: `green-screen`
  - traversal touches `8372A`, `battery-leak`, `test-visual-corrosion`,
    `replace-battery`, `replace-fat-agnus`.
"""

from __future__ import annotations

import json

from .client import wait_for
from .embed import embed


QUESTION = (
    "Why does an Amiga 2000 show a green screen after replacing the battery? "
    "The board boots to solid green and never shows the Workbench hand."
)


def main() -> None:
    g = wait_for()

    print("Q:", QUESTION)
    print()

    q_vec = embed(QUESTION)

    query = {
        "select": "Symptom",
        "where":  { "tags.contains": "video", "models.contains": "A2000" },
        "text":   { "field": "description", "q": "green screen battery boot" },
        "vector": { "field": "embedding", "q_vec": q_vec, "k": 20 },
        "traverse": {
            "from":      "$matches",
            "edges":     ["caused_by", "caused_by_event", "diagnosed_by", "replaces"],
            "direction": "both",
            "max_depth": 2,
            "collect":   "nodes",
        },
        "fuse":   { "text": 0.4, "vector": 0.6, "structured": 0.2 },
        "limit":  5,
    }
    r = g.query(query)

    print("Top symptom hits:")
    for h in r["hits"]:
        f = h["node"]["fields"]
        print(f"  {h['score']:.3f}  {f.get('key')}  — {f.get('label')}")

    print()
    print("Traversal reachable nodes:")
    if r.get("traversal"):
        for nid in r["traversal"]["nodes"]:
            try:
                n = g.get_node(nid)
                t = g.schema()["node_types"][n["type_id"]]["name"]
                key = n["fields"].get("key", f"#{nid}")
                label = n["fields"].get("label") or n["fields"].get("title")
                print(f"  [{t:12s}] {key}  — {label}")
            except Exception as e:
                print(f"  [error fetching {nid}]: {e}")


if __name__ == "__main__":
    main()
