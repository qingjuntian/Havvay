import json
import logging
import logging.config
import os
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone
from threading import Lock
from typing import Any


request_id_context: ContextVar[str | None] = ContextVar(
    "bookview_request_id", default=None
)
_configuration_lock = Lock()
_configured = False


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", {})
        if not isinstance(fields, dict):
            fields = {}

        message = record.getMessage()
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": "bookview",
            "environment": os.getenv(
                "BOOKVIEW_ENVIRONMENT", os.getenv("ENV", "development")
            ),
            "event": getattr(record, "event", None)
            or message.partition(" ")[0]
            or "application.log",
            "message": message,
        }
        request_id = fields.get("request_id") or request_id_context.get()
        if request_id:
            payload["request_id"] = request_id

        for key, value in fields.items():
            if key not in payload and key != "request_id":
                payload[key] = value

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

        level = os.getenv("LOG_LEVEL", os.getenv("BOOKVIEW_LOG_LEVEL", "INFO"))
        level = level.strip().upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(f"Invalid LOG_LEVEL: {level}")

        logging.config.dictConfig(
            {
                "version": 1,
                "disable_existing_loggers": False,
                "formatters": {
                    "json": {"()": JsonLogFormatter},
                },
                "handlers": {
                    "json_console": {
                        "class": "logging.StreamHandler",
                        "stream": "ext://sys.stdout",
                        "formatter": "json",
                    },
                },
                "loggers": {
                    "bookview": {
                        "handlers": [],
                        "level": level,
                        "propagate": True,
                    },
                    "uvicorn": {
                        "handlers": ["json_console"],
                        "level": level,
                        "propagate": False,
                    },
                    "uvicorn.error": {
                        "handlers": ["json_console"],
                        "level": level,
                        "propagate": False,
                    },
                    "uvicorn.access": {
                        "handlers": ["json_console"],
                        "level": "WARNING",
                        "propagate": False,
                    },
                    "httpx": {
                        "handlers": [],
                        "level": "WARNING",
                        "propagate": True,
                    },
                    "httpcore": {
                        "handlers": [],
                        "level": "WARNING",
                        "propagate": True,
                    },
                    "authlib": {
                        "handlers": [],
                        "level": "WARNING",
                        "propagate": True,
                    },
                },
                "root": {
                    "handlers": ["json_console"],
                    "level": level,
                },
            }
        )
        _configured = True


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    message: str | None = None,
    *args: Any,
    exc_info: Any = None,
    **fields: Any,
) -> None:
    request_id = request_id_context.get()
    if request_id and "request_id" not in fields:
        fields["request_id"] = request_id
    logger.log(
        level,
        message or event,
        *args,
        exc_info=exc_info,
        extra={"event": event, "fields": fields},
    )
