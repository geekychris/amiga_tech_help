"""Run every ingest module in order.

Idempotent: re-running just upserts. Embeddings are cached on disk
so the long stage (Ollama) is one-shot.
"""

from __future__ import annotations

import time

from .client import wait_for
from . import models, chips, kicad, documents, symptoms, causal


def main() -> None:
    g = wait_for()
    t0 = time.time()
    print("== models ==")
    models.run(g)
    print("== chips ==")
    chips.run(g)
    print("== kicad ==")
    kicad.run(g)
    print("== documents ==")
    documents.run(g)
    print("== symptoms ==")
    symptoms.run(g)
    print("== causal ==")
    causal.run(g)
    print(f"== done in {time.time()-t0:.1f}s ==")
    s = g.stats()["nodes"]
    print("final node counts:")
    for k, v in sorted(s.items(), key=lambda kv: -kv[1]):
        if v:
            print(f"  {k:12s} {v}")


if __name__ == "__main__":
    main()
