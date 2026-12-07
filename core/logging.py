"""Structured logging with secret redaction.

Log records are emitted as JSON lines so they can be shipped/grepped, and every
string that flows through is scrubbed for credentials.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional
from core.fsutil import ensure_dir

REDACT_PATTERNS = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "sk-<redacted>"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{16,}"), r"\1<redacted>"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*)\S+"), r"\1<redacted>"),
    (re.compile(r"(?i)(cookie\s*[:=]\s*)[^\s;]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)\S+"), r"\1<redacted>"),
    (re.compile(r"(?i)(token\s*[:=]\s*)[A-Za-z0-9._\-]{12,}"), r"\1<redacted>"),
    (re.compile(r"(?i)(password\s*[:=]\s*)\S+"), r"\1<redacted>"),
    (re.compile(r"agt1-[A-Za-z0-9_\-]{10,}"), "agt1-<redacted>"),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), "<jwt-redacted>"),
]

SENSITIVE_KEYS = {
    "password", "passwd", "secret", "token", "access_token", "refresh_token",
    "api_key", "apikey", "cookie", "cookies", "authorization", "auth",
    "session_token", "ticket", "credential", "credentials", "private_key",
}


def redact(text: Any) -> Any:
    if not isinstance(text, str):
        return text
    out = text
    for pat, repl in REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_dict(obj: Any, _depth: int = 0) -> Any:
    if _depth > 6:
        return "<deep>"
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in SENSITIVE_KEYS:
                out[k] = "<redacted>"
            else:
                out[k] = redact_dict(v, _depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact_dict(v, _depth + 1) for v in obj]
    if isinstance(obj, str):
        return redact(obj)
    return obj


def summarize(text: Optional[str], limit: int = 300) -> str:
    """Short, redacted digest of a payload for logs."""
    if not text:
        return ""
    clean = redact(text).replace("\n", "\\n")
    if len(clean) <= limit:
        return clean
    return clean[:limit] + f"...<+{len(clean) - limit} chars>"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
        }
        extra = getattr(record, "ctx", None)
        if isinstance(extra, dict):
            payload.update(redact_dict(extra))
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))[:2000]
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO", log_dir: Optional[str] = None, name: str = "dual-ai") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(JsonFormatter())
    logger.addHandler(sh)

    if log_dir:
        ensure_dir(log_dir)
        fh = logging.FileHandler(os.path.join(log_dir, "app.jsonl"), encoding="utf-8")
        fh.setFormatter(JsonFormatter())
        logger.addHandler(fh)
    return logger


def get_logger(name: str = "dual-ai") -> logging.Logger:
    return logging.getLogger(name)


def log_event(logger: logging.Logger, msg: str, level: int = logging.INFO, **ctx: Any) -> None:
    """Log with a structured context dict (redacted automatically)."""
    logger.log(level, msg, extra={"ctx": ctx})
