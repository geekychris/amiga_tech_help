"""Thin Ollama embedding wrapper, with disk cache."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import List

import requests

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
CACHE_DIR = Path(
    os.environ.get("GRAVEL_EMBED_CACHE", "processed/embeddings_cache")
)


def embed(text: str) -> List[float]:
    """Return a normalised embedding vector for `text`.

    Cached on disk by sha1(model + text). Cheap to re-run an ingest.
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1((EMBED_MODEL + "\x00" + text).encode("utf-8")).hexdigest()
    p = CACHE_DIR / (h + ".json")
    if p.exists():
        return json.loads(p.read_text())["v"]

    body = {"model": EMBED_MODEL, "prompt": text}
    r = requests.post(f"{OLLAMA_URL}/api/embeddings", json=body, timeout=60)
    r.raise_for_status()
    vec = r.json()["embedding"]
    p.write_text(json.dumps({"v": vec}))
    return vec


def embed_many(texts: List[str], log_every: int = 50) -> List[List[float]]:
    out = []
    t0 = time.time()
    for i, t in enumerate(texts):
        out.append(embed(t))
        if (i + 1) % log_every == 0:
            print(
                f"  embedded {i+1}/{len(texts)} ({(time.time()-t0)/(i+1):.2f} s/each)",
                flush=True,
            )
    return out
