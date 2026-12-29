import http.client
import io
import json
import logging
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from urllib.error import HTTPError, URLError

import pytest

import baoview_logging as logs
import server


@pytest.fixture
def output(monkeypatch):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logs.JsonFormatter())
    monkeypatch.setattr(logs.logger, "handlers", [handler])
    monkeypatch.setattr(logs.logger, "level", logging.DEBUG)
    monkeypatch.setattr(logs.logger, "propagate", False)
    return stream


def records(output):
    return [json.loads(line) for line in output.getvalue().splitlines()]


def wait_for(output, event):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if any(entry["event"] == event for entry in records(output)):
            return
        time.sleep(0.01)
    pytest.fail(f"Timed out waiting for {event}")


class FakeHandler(server.LocalAppHandler):
    def __init__(self, data=b"", headers=None, path="/"):
        self.headers = {"Content-Length": str(len(data)), **(headers or {})}
        self.rfile = io.BytesIO(data)
        self.path = path
        self.responses = []

    def send_json(self, status, data, headers=None):
        self.responses.append((status, data))

    def send_redirect(self, location, cookies=None):
        self.responses.append((302, location))


@pytest.fixture
def http_server():
    app = server.AppServer(("127.0.0.1", 0), server.LocalAppHandler)
    thread = threading.Thread(target=app.serve_forever)
    thread.start()
    yield app
    app.shutdown()
    app.server_close()
    thread.join()


def request(app, path, headers=None):
    connection = http.client.HTTPConnection(*app.server_address, timeout=3)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        response.read()
        return response.status, response.getheader("X-Request-ID")
    finally:
        connection.close()


def test_json_format_and_logging_configuration(output, monkeypatch):
    token = logs.request_id.set("request-123")
    try:
        try:
            raise ValueError("password-and-token-secret /private/path")
        except ValueError:
            logs.event(logging.ERROR, "test.error", "Safe message", exc_info=True)
    finally:
        logs.request_id.reset(token)
    entry = records(output)[0]
    assert entry["timestamp"].endswith("Z")
    assert (entry["level"], entry["service"], entry["event"], entry["request_id"]) == (
        "ERROR", "baoview", "test.error", "request-123",
    )
    assert entry["error_type"] == "ValueError"
    assert entry["stack_trace"] and "password-and-token-secret" not in output.getvalue()
    assert "/private/path" not in output.getvalue()

    monkeypatch.setattr(logs, "_configured", False)
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    monkeypatch.setattr(logs.logger, "handlers", [])
    logs.configure_logging()
    logs.configure_logging()
    assert logs.logger.level == logging.WARNING
    assert len(logs.logger.handlers) == 1
    monkeypatch.setattr(logs, "_configured", False)
    monkeypatch.setenv("LOG_LEVEL", "INVALID")
    with pytest.raises(ValueError):
        logs.configure_logging()


def test_request_correlation_privacy_health_and_exception(output, http_server, monkeypatch):
    identifier = str(uuid.uuid4())
    status, returned = request(http_server, "/auth/status?token=secret-query", {
        "X-Request-ID": identifier, "Cookie": "secret-cookie", "Authorization": "Bearer secret-token",
    })
    assert (status, returned) == (200, identifier)
    wait_for(output, "http.request.completed")
    entries = records(output)
    assert [entry["event"] for entry in entries] == ["http.request.started", "http.request.completed"]
    assert all(entry["request_id"] == identifier for entry in entries)
    assert entries[-1]["path"] == "/auth/status" and entries[-1]["duration_ms"] >= 0
    assert entries[-1]["status"] == 200 and entries[-1]["level"] == "INFO"
    assert all(secret not in output.getvalue() for secret in ("secret-query", "secret-cookie", "secret-token"))

    output.seek(0)
    output.truncate()
    status, generated = request(http_server, "/health", {"X-Request-ID": "secret-password"})
    assert status == 200 and str(uuid.UUID(generated)) == generated
    wait_for(output, "http.request.completed")
    assert all(entry["level"] == "DEBUG" for entry in records(output))
    assert "secret-password" not in output.getvalue()

    output.seek(0)
    output.truncate()
    def fail(_self):
        raise RuntimeError("private document text and /sensitive/path")
    monkeypatch.setattr(server.LocalAppHandler, "do_GET", fail)
    with pytest.raises(http.client.RemoteDisconnected):
        request(http_server, "/api/policies/secret-password")
    wait_for(output, "http.request.completed")
    entries = records(output)
    assert [entry["event"] for entry in entries].count("http.request.failed") == 1
    assert next(item for item in entries if item["event"] == "http.request.failed")["stack_trace"]
    assert "secret-password" not in output.getvalue()
    assert "private document text" not in output.getvalue()


def test_authentication_logs_no_secrets(output, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "POLICY_DATABASE", tmp_path / "data.sqlite")
    monkeypatch.setattr(server, "_oidc_metadata", lambda: {"token_endpoint": "https://example.test"})
    monkeypatch.setattr(server, "urlopen", lambda *args, **kwargs: io.BytesIO(
        b'{"id_token":"private-token","access_token":"private-access"}'))
    monkeypatch.setattr(server, "_verify_id_token", lambda *args: {
        "sub": "private-sub", "email": "private@example.test", "name": "Private",
    })
    monkeypatch.setattr(server, "_fetch_userinfo", lambda *args: None)
    monkeypatch.setattr(server, "create_session", lambda user: "private-session")
    handler = FakeHandler(path="/auth/callback?code=private-code&state=state")
    handler.headers["Cookie"] = "ff_oidc_state=state; ff_oidc_nonce=private-nonce; ff_oidc_verifier=private-verifier"
    handler.auth_callback()
    assert handler.responses[0][0] == 302
    assert {"auth.session.created", "auth.callback.succeeded"} <= {r["event"] for r in records(output)}
    for secret in ("private-token", "private-access", "private-session", "private-code",
                   "private-nonce", "private-verifier", "private@example.test", "private-sub"):
        assert secret not in output.getvalue()


def test_agent_events_inherit_http_request_id(output, http_server, monkeypatch):
    forwarded_ids = []
    monkeypatch.setattr(server, "ENVIRONMENT", "development")

    def fake_urlopen(request, *args, **kwargs):
        forwarded_ids.append(request.get_header("X-request-id"))
        return io.BytesIO(b'{"response":"ok"}')
    monkeypatch.setattr(server, "urlopen", fake_urlopen)
    identifier = str(uuid.uuid4())
    connection = http.client.HTTPConnection(*http_server.server_address, timeout=3)
    try:
        connection.request("POST", "/api/chat", body='{"message":"private question"}',
                           headers={"X-Request-ID": identifier})
        response = connection.getresponse()
        result = json.loads(response.read())
        assert response.status == 200 and response.getheader("X-Request-ID") == identifier
        assert response.getheader("X-FF-Development") == "true"
        assert result["request_id"] == identifier
        assert result["development"] is True
    finally:
        connection.close()
    wait_for(output, "http.request.completed")
    entries = records(output)
    assert {entry["event"] for entry in entries} >= {"agent.query.started", "agent.query.completed"}
    assert all(entry["request_id"] == identifier for entry in entries)
    assert forwarded_ids == [identifier]
    assert "private question" not in output.getvalue()


@pytest.mark.parametrize("environment", ["development", "production"])
@pytest.mark.parametrize("upstream_error", [False, True])
def test_chat_json_metadata_is_development_only(
    http_server, monkeypatch, environment, upstream_error,
):
    identifier = str(uuid.uuid4())
    monkeypatch.setattr(server, "AUTH_ENABLED", False)
    monkeypatch.setattr(server, "ENVIRONMENT", environment)
    monkeypatch.setattr(server, "AGENT_BASE_URL", "http://agent.test")

    def fake_urlopen(*_args, **_kwargs):
        if upstream_error:
            raise HTTPError(
                "http://agent.test/query", 503, "unavailable", {}, io.BytesIO()
            )
        return io.BytesIO(b'{"response":"ok"}')

    monkeypatch.setattr(server, "urlopen", fake_urlopen)
    connection = http.client.HTTPConnection(*http_server.server_address, timeout=3)
    try:
        connection.request(
            "POST",
            "/api/chat",
            body='{"message":"question"}',
            headers={"X-Request-ID": identifier},
        )
        response = connection.getresponse()
        result = json.loads(response.read())
        assert response.status == (502 if upstream_error else 200)
        if environment == "development":
            assert result["request_id"] == identifier
            assert result["development"] is True
        else:
            assert "request_id" not in result
            assert "development" not in result
    finally:
        connection.close()


def test_environment_header_is_chat_only_and_marks_non_development(
    http_server, monkeypatch,
):
    monkeypatch.setattr(server, "ENVIRONMENT", "production")
    connection = http.client.HTTPConnection(*http_server.server_address, timeout=3)
    try:
        connection.request("GET", "/api/chat")
        chat_response = connection.getresponse()
        chat_response.read()
        assert chat_response.getheader("X-FF-Development") == "false"

        connection.request("GET", "/health")
        health_response = connection.getresponse()
        health_response.read()
        assert health_response.getheader("X-FF-Development") is None
    finally:
        connection.close()


def test_favicon_is_public_and_linked_from_index(http_server, monkeypatch):
    connection = http.client.HTTPConnection(*http_server.server_address, timeout=3)
    try:
        monkeypatch.setattr(server, "AUTH_ENABLED", False)
        connection.request("GET", "/")
        page = connection.getresponse()
        assert page.status == 200
        assert b'<link rel="icon" type="image/svg+xml" href="./favicon.svg"' in page.read()

        monkeypatch.setattr(server, "AUTH_ENABLED", True)
        connection.request("GET", "/favicon.svg")
        icon = connection.getresponse()
        assert icon.status == 200
        assert icon.getheader("Content-Type") == "image/svg+xml"
        assert ET.fromstring(icon.read()).tag == "{http://www.w3.org/2000/svg}svg"

        connection.request("GET", "/api/policies")
        protected = connection.getresponse()
        assert protected.status == 401
        protected.read()
    finally:
        connection.close()


def test_policy_and_document_events(output, monkeypatch, tmp_path, http_server):
    monkeypatch.setattr(server, "POLICY_DATABASE", tmp_path / "data.sqlite")
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", tmp_path / "documents")
    body = json.dumps({"policy": {"name": "private name", "insured": "private person",
                                   "startDate": "2024-01-01"}}).encode()
    handler = FakeHandler(body)
    handler.policy_action("create")
    policy_id = handler.responses[-1][1]["policy"]["id"]
    handler = FakeHandler(json.dumps({"name": "new private name"}).encode())
    handler.policy_action("update", policy_id)
    handler = FakeHandler(b"%PDF-private document content", {"X-Contract-Filename": "private-name.pdf"})
    monkeypatch.setattr(handler, "extract_pdf_data", lambda data: {
        "pageCount": 1, "text": "private extracted text", "pages": ["private extracted text"],
    })
    monkeypatch.setattr(handler, "send_document_to_agent", lambda *args: {"collection": "test"})
    handler.upload_policy_document()
    assert handler.responses[-1][0] == 201
    document_id = handler.responses[-1][1]["document"]["id"]
    assert request(http_server, f"/api/policy-documents/{document_id}/file")[0] == 200
    wait_for(output, "document.download.completed")
    handler = FakeHandler(path=f"/api/policies/{policy_id}")
    handler.do_DELETE()
    assert handler.responses[-1][0] == 200
    events = records(output)
    assert {"policy.created", "policy.updated", "policy.deleted", "document.upload.started",
            "document.upload.completed", "document.download.completed"} <= {
        item["event"] for item in events
    }
    assert next(item for item in events if item["event"] == "policy.updated")["policy_id"] == policy_id
    assert next(item for item in events if item["event"] == "document.upload.completed")["file_size"] > 0
    for secret in ("private name", "private person", "private document content",
                   "private extracted text", "private-name.pdf"):
        assert secret not in output.getvalue()


def test_agent_events_and_storage_failure(output, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "FF_AGENT_TOKEN", "private-agent-token")
    handler = FakeHandler()
    document = {"id": "a" * 32, "filename": "private.pdf", "contentHash": "hash", "metadata": {}}
    monkeypatch.setattr(server, "urlopen", lambda *args, **kwargs: io.BytesIO(b'{"collection":"test"}'))
    handler.send_document_to_agent(document, ["private document text"])
    handler = FakeHandler(json.dumps({"message": "private question"}).encode())
    handler.chat()
    def fail(*args, **kwargs):
        raise URLError("private-agent-token")
    monkeypatch.setattr(server, "urlopen", fail)
    with pytest.raises(RuntimeError):
        handler.send_document_to_agent(document, ["private document text"])
    handler = FakeHandler(json.dumps({"message": "private question", "sessionId": "private session"}).encode())
    handler.chat()
    events = records(output)
    assert {"agent.sync.started", "agent.sync.completed", "agent.sync.failed",
            "agent.query.started", "agent.query.completed", "agent.query.failed"} <= {r["event"] for r in events}
    assert next(r for r in events if r["event"] == "agent.sync.failed")["cause_type"] == "URLError"
    for secret in ("private-agent-token", "private document text", "private question", "private session", "private.pdf"):
        assert secret not in output.getvalue()

    monkeypatch.setattr(server, "POLICY_DATABASE", tmp_path / "data.sqlite")
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", tmp_path / "documents")
    monkeypatch.setattr(server, "create_document", lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("private filename and /private/path")))
    handler = FakeHandler(b"%PDF-content", {"X-Contract-Filename": "private.pdf"})
    monkeypatch.setattr(handler, "extract_pdf_data", lambda data: {
        "pageCount": 1, "text": "private text", "pages": ["private text"],
    })
    handler.upload_policy_document()
    assert handler.responses[-1][0] == 500
    failures = [r for r in records(output) if r["event"] == "document.upload.failed"]
    assert len(failures) == 1 and failures[0]["error_type"] == "OSError"
    assert "private filename and /private/path" not in output.getvalue()


def test_internal_tool_logs_resolver_metadata_without_private_payload(
    output, monkeypatch,
):
    request_identifier = str(uuid.uuid4())
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    monkeypatch.setattr(server.LocalAppHandler, "require_agent_token", lambda _self: True)
    monkeypatch.setattr(server, "verify_delegation", lambda *_args: {
        "sub": "private-subject",
        "attributes": {
            "role": "readonly",
            "family_match": "matched",
            "member_id": "private-member-id",
        },
    })
    monkeypatch.setattr(server, "principal_reference", lambda _subject: "subject-ref")
    monkeypatch.setattr(server, "list_policy_documents", lambda *_args: [])
    monkeypatch.setattr(server, "query_member_policies", lambda *_args, **_kwargs: {
        "memberMatch": "matched",
        "member": {"id": "private-member-id", "name": "Private Person"},
        "policies": [{
            "id": "policy-" + "a" * 32,
            "name": "Private Policy",
        }],
        "totalCount": 1,
    })
    handler = FakeHandler(
        json.dumps({"memberName": "Private Person", "policyType": "secret type"}).encode(),
        headers={
            "Authorization": "Bearer shared-token",
            "X-Baoview-Delegation": "delegated-context",
            "X-Request-ID": request_identifier,
        },
    )
    token = logs.request_id.set(request_identifier)
    try:
        handler.internal_tool("query_member_policies")
    finally:
        logs.request_id.reset(token)

    entries = records(output)
    assert handler.responses[0][0] == 200
    assert {entry["event"] for entry in entries} >= {
        "agent.tool.requested",
        "agent.tool.completed",
    }
    assert all(entry["request_id"] == request_identifier for entry in entries)
    completed = next(
        entry for entry in entries if entry["event"] == "agent.tool.completed"
    )
    assert completed["member_match"] == "matched"
    assert completed["resolution_source"] == "baoview_member_policy_resolver"
    assert completed["resolution_reason"] == "normalized_member_name_match"
    assert completed["result_count"] == 1
    assert completed["policy_ids"] == ["policy-" + "a" * 32]
    assert "result" not in completed
    for private_value in (
        "Private Person",
        "Private Policy",
        "private-member-id",
        "secret type",
    ):
        assert private_value not in output.getvalue()
