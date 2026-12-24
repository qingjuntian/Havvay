"""Structured logging helpers for the agent execution trace."""

import json
import logging
import os
import re
import sys
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from threading import Lock
from typing import Any


request_id_context: ContextVar[str | None] = ContextVar(
    "agent_request_id", default=None
)
model_stage_context: ContextVar[str] = ContextVar(
    "agent_model_stage", default="answer"
)
_configuration_lock = Lock()
_configured = False

_SECRET_KEY = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"
    r"password|authorization|credential|cookie|private[_-]?key)(?:$|[_-])",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT = re.compile(
    r"""(?i)["']?\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"""
    r"""password|authorization|credential|cookie)\b["']?\s*[:=]\s*"""
    r"""["']?(?:bearer\s+)?[^\s,;\"']+"""
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_JWT = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)
_PROVIDER_KEY = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{20,})\b")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)


def is_development() -> bool:
    return os.getenv("AGENT_ENVIRONMENT", "").strip().lower() == "development"


def redact(value: Any, key: str = "") -> Any:
    normalized_key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    if _SECRET_KEY.search(normalized_key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): redact(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _PRIVATE_KEY.sub("[REDACTED]", value)
        value = _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)
        value = _BEARER.sub("Bearer [REDACTED]", value)
        value = _JWT.sub("[REDACTED]", value)
        return _PROVIDER_KEY.sub("[REDACTED]", value)
    return value


def content_fields(name: str, value: Any) -> dict[str, Any]:
    """Return full redacted content only in development, metadata otherwise."""
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    fields = {
        f"{name}_available": value is not None,
        f"{name}_chars": len(serialized),
    }
    if is_development():
        fields[name] = redact(value)
    return fields


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", {})
        if not isinstance(fields, dict):
            fields = {}
        payload = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": "agent-starter",
            "environment": os.getenv("AGENT_ENVIRONMENT", "production"),
            "event": getattr(record, "event", "application.log"),
        }
        request_id = fields.get("request_id") or request_id_context.get()
        if request_id:
            payload["request_id"] = request_id
        payload.update(redact(fields))
        if record.exc_info:
            exception_type, _, tb = record.exc_info
            payload["exception_type"] = (
                exception_type.__name__ if exception_type else "Exception"
            )
            if tb is not None:
                payload["stack_trace"] = "".join(traceback.format_tb(tb)).rstrip()
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging() -> None:
    global _configured
    with _configuration_lock:
        if _configured:
            return
        level = os.getenv("AGENT_LOG_LEVEL", os.getenv("LOG_LEVEL", "INFO")).upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Invalid AGENT_LOG_LEVEL: {level}")
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        logger = logging.getLogger("agent_starter")
        logger.handlers = [handler]
        logger.setLevel(level)
        logger.propagate = False
        _configured = True


def log_event(
    level: int,
    event: str,
    *,
    exc_info: Any = None,
    **fields: Any,
) -> None:
    request_id = request_id_context.get()
    if request_id:
        fields.setdefault("request_id", request_id)
    logging.getLogger("agent_starter").log(
        level,
        event,
        exc_info=exc_info,
        extra={"event": event, "fields": redact(fields)},
    )
