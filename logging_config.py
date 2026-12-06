"""Structured JSON logging configuration for RiskOps pipeline and web API."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sys
from typing import Any


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON objects for log aggregators."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("run_id", "job_id", "user", "role", "endpoint", "status_code", "duration_ms"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_json_logging(level: str = "INFO") -> logging.Logger:
    """Configure root logger with structured JSON formatting."""
    root = logging.getLogger("risk_validation")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        root.addHandler(handler)
    root.propagate = False
    return root
