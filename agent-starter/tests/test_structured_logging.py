import json
import logging

from src.structured_logging import (
    JsonLogFormatter,
    content_fields,
    request_id_context,
)


def test_development_logs_full_content_but_redacts_credentials(monkeypatch):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")

    fields = content_fields(
        "request",
        {
            "prompt": "check this",
            "password": "private-pass",
            "accessToken": "private-access-token",
            "headers": {"Authorization": "Bearer secret-token"},
            "raw": '{"api_key":"sk-abcdefghijklmnopqrstuvwxyz"}',
        },
    )

    assert fields["request"]["prompt"] == "check this"
    serialized = json.dumps(fields)
    assert "private-pass" not in serialized
    assert "private-access-token" not in serialized
    assert "secret-token" not in serialized
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in serialized


def test_production_logs_metadata_without_full_payload(monkeypatch):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    fields = content_fields("result", "private answer text")

    assert fields["result_available"] is True
    assert fields["result_chars"] > 0
    assert "result" not in fields
    assert "private answer text" not in json.dumps(fields)


def test_formatter_adds_correlated_request_id_and_redacts_values(monkeypatch):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    record = logging.LogRecord(
        "agent_starter",
        logging.INFO,
        __file__,
        1,
        "agent.model.completed",
        (),
        None,
    )
    record.event = "agent.model.completed"
    record.fields = {
        "result": "answer; token=private-token",
        "usage": {"prompt_tokens": 12, "api_key": "private-key"},
    }
    token = request_id_context.set("request-123")
    try:
        payload = json.loads(JsonLogFormatter().format(record))
    finally:
        request_id_context.reset(token)

    assert payload["request_id"] == "request-123"
    assert payload["result"] == "answer; token=[REDACTED]"
    assert payload["usage"] == {
        "prompt_tokens": 12,
        "api_key": "[REDACTED]",
    }
    assert "private-token" not in json.dumps(payload)
