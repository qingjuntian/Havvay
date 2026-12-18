import json
import logging
import sqlite3

import pytest

from src import store
from src.logging_config import (
    JsonLogFormatter,
    configure_logging,
    request_id_context,
)


def test_json_log_formatter_emits_structured_fields_and_request_id(monkeypatch):
    monkeypatch.setenv("BOOKVIEW_ENVIRONMENT", "test")
    record = logging.LogRecord(
        "bookview",
        logging.INFO,
        __file__,
        1,
        "http.request.completed",
        (),
        None,
    )
    record.event = "http.request.completed"
    record.fields = {
        "method": "GET",
        "route": "/api/books",
        "status_code": 200,
        "duration_ms": 12.5,
    }
    token = request_id_context.set("request-123")
    try:
        payload = json.loads(JsonLogFormatter().format(record))
    finally:
        request_id_context.reset(token)

    assert payload["timestamp"].endswith("Z")
    assert payload["level"] == "INFO"
    assert payload["service"] == "bookview"
    assert payload["environment"] == "test"
    assert payload["event"] == "http.request.completed"
    assert payload["request_id"] == "request-123"
    assert payload["method"] == "GET"
    assert payload["route"] == "/api/books"
    assert payload["status_code"] == 200
    assert payload["duration_ms"] == 12.5


def test_json_log_formatter_omits_exception_message():
    sensitive_value = "sensitive request content"
    try:
        raise ValueError(sensitive_value)
    except ValueError as exc:
        record = logging.LogRecord(
            "bookview",
            logging.ERROR,
            __file__,
            1,
            "http.request.exception",
            (),
            (type(exc), exc, exc.__traceback__),
        )

    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["exception_type"] == "ValueError"
    assert payload["stack_trace"]
    assert "sensitive request content" not in json.dumps(payload)


@pytest.mark.parametrize(
    "level",
    ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
)
def test_json_log_formatter_preserves_standard_log_levels(level):
    record = logging.LogRecord(
        "bookview",
        logging.getLevelName(level),
        __file__,
        1,
        "service.event",
        (),
        None,
    )

    payload = json.loads(JsonLogFormatter().format(record))

    assert payload["level"] == level


def test_logging_configuration_is_idempotent():
    root_logger = logging.getLogger()
    handlers_before = tuple(root_logger.handlers)

    configure_logging()
    configure_logging()

    assert tuple(root_logger.handlers) == handlers_before


def test_database_connection_failure_is_logged_without_path(tmp_path, caplog):
    database_path = tmp_path / "private-database-path"
    database_path.mkdir()
    caplog.set_level(logging.ERROR, logger="bookview")

    with pytest.raises(sqlite3.OperationalError):
        store._connect(database_path)

    failure = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "database.connection.failed"
    )
    assert failure.fields["error_type"] == "OperationalError"
    assert str(database_path) not in JsonLogFormatter().format(failure)
