"""Thin Ollama client.

Both `chat` (for the advisor) and `embed` go through here. Configurable via
env so we can later swap in spark.hitorro.com / external endpoints without
touching the advise logic.
"""
from __future__ import annotations
import json
import os
import struct
import time
import urllib.error
import urllib.request

from .logging_config import get_logger

log = get_logger("api.llm")

OLLAMA_URL    = os.environ.get("OLLAMA_URL",    "http://127.0.0.1:11434")
EMBED_MODEL   = os.environ.get("EMBED_MODEL",   "nomic-embed-text")
CHAT_MODEL    = os.environ.get("CHAT_MODEL",    "llama3.2:latest")
log.info("LLM client configured: OLLAMA_URL=%s  EMBED_MODEL=%s  CHAT_MODEL=%s",
         OLLAMA_URL, EMBED_MODEL, CHAT_MODEL)
# llama3.2:3b is fast (a few seconds per call). For higher-quality answers
# switch to "nemotron:latest" (70B). Tests default to llama3.2 for speed.
EMBED_DIM     = 768


def embed(text: str, model: str = EMBED_MODEL) -> list[float]:
    t0 = time.perf_counter()
    body = json.dumps({"model": model, "prompt": text}).encode()
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/embeddings", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read())
    except urllib.error.URLError as e:
        log.error("embed failed: %s (url=%s)", e, OLLAMA_URL)
        raise
    vec = data.get("embedding")
    if not vec or len(vec) != EMBED_DIM:
        raise RuntimeError(f"embedding dim mismatch: got {len(vec) if vec else 0}, want {EMBED_DIM}")
    log.debug("embed model=%s len=%d  (%.0f ms)", model, len(text), (time.perf_counter()-t0)*1000)
    return vec


def chat_json(
    system: str,
    user: str,
    model: str = CHAT_MODEL,
    temperature: float = 0.1,
    timeout: int = 180,
) -> dict:
    """Send a chat request that the model is expected to answer as JSON.

    Returns the parsed JSON (or raises). We use Ollama's `format=json` to make
    the model adhere to JSON output, plus a clear instruction in the system
    prompt about the schema.
    """
    body = json.dumps({
        "model": model,
        "stream": False,
        "format": "json",
        "options": {"temperature": temperature},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
    }).encode()
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat", data=body,
        headers={"Content-Type": "application/json"},
    )
    t0 = time.perf_counter()
    log.info("chat_json model=%s url=%s prompt_chars=%d", model, OLLAMA_URL, len(user))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        # Ollama 404 means the model isn't pulled on that host.
        if e.code == 404:
            log.warning("chat_json 404: model %r not pulled on %s", model, OLLAMA_URL)
            raise RuntimeError(
                f"Model {model!r} isn't pulled on {OLLAMA_URL}. "
                f"Either wait for the pull to finish, pick a different "
                f"model from the dropdown, or run: ollama pull {model}"
            ) from e
        log.error("chat_json HTTPError %s: %s (url=%s model=%s)", e.code, e, OLLAMA_URL, model)
        raise
    except urllib.error.URLError as e:
        log.error("chat_json failed: %s (url=%s model=%s)", e, OLLAMA_URL, model)
        raise
    dt_ms = (time.perf_counter() - t0) * 1000
    content = data.get("message", {}).get("content") or ""
    log.info("chat_json done model=%s response_chars=%d (%.0f ms)",
             model, len(content), dt_ms)
    try:
        return json.loads(content)
    except json.JSONDecodeError as e:
        # Sometimes the model wraps JSON in prose; salvage the first {...} block.
        first = content.find("{")
        last  = content.rfind("}")
        if first >= 0 and last > first:
            try:
                return json.loads(content[first:last + 1])
            except json.JSONDecodeError:
                pass
        raise RuntimeError(f"LLM returned non-JSON: {content[:300]}") from e


def pack_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{EMBED_DIM}f", *vec)


def unpack_vec(b: bytes) -> list[float]:
    return list(struct.unpack(f"{EMBED_DIM}f", b))
