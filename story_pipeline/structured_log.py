"""Shared JSON structured logger for all story_pipeline engines and CLI runners."""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

_LOGGER = logging.getLogger("automation-pipeline")
if not _LOGGER.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(_handler)
    _LOGGER.setLevel(logging.INFO)
    _LOGGER.propagate = False


def get_logger() -> logging.Logger:
    return _LOGGER


def log_pipeline_event(level: str, event: str, **fields: Any) -> None:
    payload = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "level": level.lower(),
        "service": "automation-video-pipeline",
        "event": event,
        **{k: v for k, v in fields.items() if v is not None},
    }
    line = json.dumps(payload, default=str)
    if level.lower() in ("warn", "warning"):
        _LOGGER.warning(line)
    elif level.lower() == "error":
        _LOGGER.error(line)
    else:
        _LOGGER.info(line)


def log_recoverable_error(scope: str, exc: BaseException) -> None:
    """Record recoverable pipeline/cleanup exceptions instead of failing silently."""
    log_pipeline_event("warn", "recoverable_exception", scope=scope, error=f"{type(exc).__name__}: {exc}")


def log_print(*parts: Any) -> None:
    """Structured replacement for console print calls across pipeline runners."""
    msg = " ".join(str(p) for p in parts)
    lower = msg.lower()
    level = "error" if ("❌" in msg or "error" in lower or "failed" in lower) else (
        "warn" if ("⚠" in msg or "warn" in lower) else "info"
    )
    log_pipeline_event(level, "pipeline_output", message=msg)
