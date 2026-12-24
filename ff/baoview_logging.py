"""Structured, privacy-conscious application logging."""

import contextvars
import json
import logging
import os
import re
import sys
import threading
import traceback
from datetime import datetime, timezone


request_id = contextvars.ContextVar("request_id", default=None)
logger = logging.getLogger("baoview")
_configured = False
_configuration_lock = threading.Lock()
_secret_key = re.compile(
    r"(?:^|[_-])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"
    r"password|authorization|credential|cookie|private[_-]?key)(?:$|[_-])",
    re.IGNORECASE,
)
_secret_assignment = re.compile(
    r"""(?i)["']?\b(api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|"""
    r"""password|authorization|credential|cookie)\b["']?\s*[:=]\s*"""
    r"""["']?(?:bearer\s+)?[^\s,;\"']+"""
)
_bearer = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_jwt = re.compile(
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)
_provider_key = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{20,})\b"
)
_private_key = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)


def redact(value, key=""):
    normalized_key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    if _secret_key.search(normalized_key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(name): redact(item, str(name)) for name, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        value = _private_key.sub("[REDACTED]", value)
        value = _secret_assignment.sub(lambda match: f"{match.group(1)}=[REDACTED]", value)
        value = _bearer.sub("Bearer [REDACTED]", value)
        value = _jwt.sub("[REDACTED]", value)
        return _provider_key.sub("[REDACTED]", value)
    return value


def content_fields(name, value):
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    fields = {
        f"{name}_available": value is not None,
        f"{name}_chars": len(serialized),
    }
    if os.getenv("AGENT_ENVIRONMENT", "").strip().lower() == "development":
        fields[name] = redact(value)
    return fields


class JsonFormatter(logging.Formatter):
    def format(self, record):
        data = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": "baoview",
            "event": getattr(record, "event", "application.log"),
            "message": record.getMessage(),
        }
        correlation = request_id.get()
        if correlation:
            data["request_id"] = correlation
        data.update(redact(getattr(record, "fields", {})))
        return json.dumps(data, ensure_ascii=False)


def configure_logging():
    global _configured
    with _configuration_lock:
        if _configured:
            return
        level = os.environ.get("LOG_LEVEL", "INFO").upper()
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(level if level in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"} else "INFO")
        logger.propagate = False
        _configured = True
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")


def event(level, name, message, *, exc_info=False, **fields):
    fields = redact(fields)
    if exc_info:
        error_type, error, tb = sys.exc_info()
        if error_type is not None:
            fields["error_type"] = error_type.__name__
            if error.__cause__ is not None:
                fields["cause_type"] = type(error.__cause__).__name__
            fields["stack_trace"] = [
                {"file": os.path.basename(frame.filename), "line": frame.lineno, "function": frame.name}
                for frame in traceback.extract_tb(tb)
            ]
    logger.log(level, message, extra={"event": name, "fields": fields})


def safe_policy_id(value):
    """Only log application-generated policy IDs, never arbitrary imported IDs."""
    return value if isinstance(value, str) and re.fullmatch(r"policy-[0-9a-f]{32}", value) else None
