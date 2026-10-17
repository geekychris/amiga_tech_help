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
from typing import Optional

from .logging_config import get_logger

log = get_logger("api.llm")

OLLAMA_URL    = os.environ.get("OLLAMA_URL",    "http://127.0.0.1:11434")
EMBED_MODEL   = os.environ.get("EMBED_MODEL",   "nomic-embed-text")
CHAT_MODEL    = os.environ.get("CHAT_MODEL",    "llama3.2:latest")
# Per-request timeouts. Defaults are generous because the prod Ollama
# (spark.local) is GPU-contended with the user's own llama-server holding
# a 1M-context model — individual chat calls can take several minutes
# under load. Override via env if you're running a dedicated Ollama on
# loopback.
EMBED_TIMEOUT_S = int(os.environ.get("OLLAMA_EMBED_TIMEOUT_S", "180"))
CHAT_TIMEOUT_S  = int(os.environ.get("OLLAMA_CHAT_TIMEOUT_S",  "600"))
log.info("LLM client configured: OLLAMA_URL=%s  EMBED_MODEL=%s  CHAT_MODEL=%s  "
         "embed_timeout=%ds  chat_timeout=%ds",
         OLLAMA_URL, EMBED_MODEL, CHAT_MODEL, EMBED_TIMEOUT_S, CHAT_TIMEOUT_S)
# llama3.2:3b is fast (a few seconds per call). For higher-quality answers
# switch to "nemotron:latest" (70B). Tests default to llama3.2 for speed.
EMBED_DIM     = 768


def reachability_error(timeout: float = 2.0) -> Optional[str]:
    """Fast preflight for Ollama. Returns None if the backend responds to
    /api/tags within `timeout` seconds; otherwise returns a short
    user-facing error string. Used by /api/advise to short-circuit with a
    fast 503 when spark is off, instead of blocking on CHAT_TIMEOUT_S."""
    try:
        req = urllib.request.Request(f"{OLLAMA_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(1)
        return None
    except urllib.error.URLError as e:
        return f"{OLLAMA_URL} unreachable ({e.reason})"
    except Exception as e:
        return f"{OLLAMA_URL}: {type(e).__name__}"


def embed(text: str, model: str = EMBED_MODEL) -> list[float]:
    t0 = time.perf_counter()
    body = json.dumps({"model": model, "prompt": text}).encode()
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/embeddings", data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=EMBED_TIMEOUT_S) as r:
            data = json.loads(r.read())
    except urllib.error.URLError as e:
        log.error("embed failed: %s (url=%s timeout=%ds)",
                  e, OLLAMA_URL, EMBED_TIMEOUT_S)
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
    timeout: Optional[int] = None,
) -> dict:
    """Send a chat request expected to come back as JSON.

    Returns a dict:
      {
        "json":             <parsed model output>,
        "raw_content":      <raw string content for logging>,
        "model":            <model id used>,
        "url":              <ollama endpoint>,
        "duration_ms":      <wall-clock>,
        "prompt_chars":     <chars sent in user-role content>,
        "response_chars":   <chars returned>,
        "prompt_tokens":    <from ollama's prompt_eval_count, may be None>,
        "response_tokens":  <from ollama's eval_count, may be None>,
        "load_ms":          <model load time reported by ollama>,
        "eval_ms":          <token generation time>,
        "prompt_eval_ms":   <prompt processing time>,
      }
    Raises RuntimeError / urllib exceptions on failure (callers can log the
    failure with the same telemetry shape).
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
    effective_timeout = timeout if timeout is not None else CHAT_TIMEOUT_S
    log.info("chat_json model=%s url=%s prompt_chars=%d timeout=%ds",
             model, OLLAMA_URL, len(user), effective_timeout)
    try:
        with urllib.request.urlopen(req, timeout=effective_timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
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
    dt_ms = int((time.perf_counter() - t0) * 1000)
    content = data.get("message", {}).get("content") or ""
    log.info("chat_json done model=%s response_chars=%d (%.0f ms) prompt_tokens=%s eval_tokens=%s",
             model, len(content), dt_ms,
             data.get("prompt_eval_count"), data.get("eval_count"))
    parsed = None
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        first = content.find("{")
        last  = content.rfind("}")
        if first >= 0 and last > first:
            try: parsed = json.loads(content[first:last + 1])
            except json.JSONDecodeError: pass
    out = {
        "json":            parsed,
        "raw_content":     content,
        "model":           model,
        "url":             OLLAMA_URL,
        "duration_ms":     dt_ms,
        "prompt_chars":    len(user),
        "response_chars":  len(content),
        "prompt_tokens":   data.get("prompt_eval_count"),
        "response_tokens": data.get("eval_count"),
        # Ollama reports nanoseconds for these — convert to ms.
        "load_ms":         (data.get("load_duration") or 0) // 1_000_000,
        "eval_ms":         (data.get("eval_duration") or 0) // 1_000_000,
        "prompt_eval_ms":  (data.get("prompt_eval_duration") or 0) // 1_000_000,
    }
    if parsed is None:
        raise RuntimeError(f"LLM returned non-JSON: {content[:300]}")
    return out


def pack_vec(vec: list[float]) -> bytes:
    return struct.pack(f"{EMBED_DIM}f", *vec)


def unpack_vec(b: bytes) -> list[float]:
    return list(struct.unpack(f"{EMBED_DIM}f", b))
