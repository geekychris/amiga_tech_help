"""Centralised logging for the API and CLI.

Logs go to BOTH stderr (so `uvicorn` shows them inline) AND `logs/api.log`
in append mode (so we can read history later when diagnosing). One log per
process; rotation is not configured yet — we'll add it when the file grows.

Usage from app modules:
    from .logging_config import get_logger
    log = get_logger(__name__)
    log.info("doing X with %s", value)
"""
from __future__ import annotations
import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "api.log"

_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
_FORMAT = "%(asctime)s %(levelname)-5s %(name)-22s %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False


def configure() -> None:
    """Idempotent global logging setup."""
    global _configured
    if _configured:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(_LEVEL)

    fmt = logging.Formatter(_FORMAT, datefmt=_DATEFMT)

    # File handler — append, never truncate.
    fh = logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8")
    fh.setLevel(_LEVEL)
    fh.setFormatter(fmt)

    # Stream handler — to stderr so uvicorn shows it.
    sh = logging.StreamHandler(sys.stderr)
    sh.setLevel(_LEVEL)
    sh.setFormatter(fmt)

    # Avoid double-adding (e.g. when uvicorn reloads us).
    if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == str(LOG_FILE)
               for h in root.handlers):
        root.addHandler(fh)
    if not any(isinstance(h, logging.StreamHandler) and h is not fh for h in root.handlers):
        root.addHandler(sh)

    # Tame the noisier 3rd-party loggers.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)  # we have our own middleware

    _configured = True
    logging.getLogger("api.boot").info(
        "logging configured (level=%s, file=%s)", _LEVEL, LOG_FILE
    )


def get_logger(name: str) -> logging.Logger:
    configure()
    return logging.getLogger(name)
