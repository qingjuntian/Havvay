import base64
import hashlib
import hmac
import json
import time
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.agent as agent_module
import src.main as main_module
import src.tools as tools_module
from src.agent import Agent
from src.main import app
from src.safety import SafetyLayer
from src.structured_logging import ff_model_diagnostics_scope, model_call_stage


SERVICE_TOKEN = "ff-service-" + "s" * 40
TOOL_TOKEN = "ff-tool-" + "t" * 40
DELEGATION_SECRET = "ff-delegation-" + "d" * 40


def _b64url(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _delegation(request_id, *, secret=DELEGATION_SECRET, **overrides):
    now = int(time.time())
    claims = {
        "iss": "baoview",
        "aud": "agent-starter",
        "scope": ["baoview.read"],
        "request_id": request_id,
        "iat": now,
        "exp": now + 120,
        "sub": "oidc-subject-opaque",
        "attributes": {
            "role": "readonly",
            "family_match": "matched",
            "member_id": "member-7",
        },
    }
    claims.update(overrides)
    encoded = _b64url(
        json.dumps(claims, separators=(",", ":"), sort_keys=True).encode()
    )
    signature = hmac.new(
        secret.encode(), encoded.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{encoded}.{_b64url(signature)}"


def _configure_auth(monkeypatch):
    monkeypatch.setenv("FF_AGENT_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("FF_AGENT_TOKEN", TOOL_TOKEN)
    monkeypatch.setenv("FF_AGENT_DELEGATION_SECRET", DELEGATION_SECRET)


def test_ff_query_authenticates_delegation_and_forwards_it_to_read_tools(
    monkeypatch,
):
    _configure_auth(monkeypatch)
    request_id = str(uuid.uuid4())
    delegation = _delegation(request_id)
    outbound = []

    def fake_urlopen(request, timeout):
        outbound.append((request, timeout))
        return __import__("io").BytesIO(
            b'{"sourceType":"structured_policy","memberMatch":"matched",'
            b'"member":{"id":"member-7","name":"Lin"},'
            b'"policies":[],"policyDocuments":[]}'
        )

    monkeypatch.setattr(tools_module, "urlopen", fake_urlopen)

    class FakeRequestAgent:
        def __init__(self):
            self.tools = None
            self.last_usage = {"total_tokens": 9}
            self.safety = SafetyLayer()

        def model_call(self, _prompt):
            return json.dumps({
                "steps": [{
                    "action": "tool",
                    "tool": "query_self_policies",
                    "arguments": {},
                    "input": "Summarize my policy",
                }]
            })

        def run(self, prompt, session_id="default", **kwargs):
            assert "Summarize my policy" in prompt
            assert session_id.startswith("baoview-")
            return "Policy summary."

    fake_agent = FakeRequestAgent()
    monkeypatch.setattr(main_module, "new_request_agent", lambda: fake_agent)
    client = TestClient(app)
    response = client.post(
        "/ff/query",
        json={"prompt": "Summarize my policy", "session_id": "browser-session"},
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Baoview-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id
    assert response.json()["response"] == "Policy summary."
    assert response.json()["session_id"] == "browser-session"
    assert response.json()["usage"] == {"total_tokens": 9}
    request, timeout = outbound[0]
    assert request.full_url.endswith("/api/internal/tools/query_self_policies")
    assert request.get_header("Authorization") == f"Bearer {TOOL_TOKEN}"
    assert request.get_header("X-baoview-delegation") == delegation
    assert request.get_header("X-request-id") == request_id
    assert json.loads(request.data) == {}
    assert timeout == 15


@pytest.mark.parametrize("path", ["/ff/query", "/integrations/baoview/query"])
@pytest.mark.parametrize("initial_session_id", ["browser-session", "s" * 120])
def test_baoview_session_id_stays_stable_and_isolated(
    monkeypatch, path, initial_session_id
):
    _configure_auth(monkeypatch)
    internal_sessions = []

    class FakeRequestAgent:
        safety = SafetyLayer()
        last_usage = {}

        def model_call(self, _prompt):
            return json.dumps({
                "steps": [{
                    "action": "respond",
                    "tool": None,
                    "arguments": {},
                    "input": "Hello",
                }]
            })

        def run(self, _prompt, session_id="default"):
            internal_sessions.append(session_id)
            return "Hello"

    monkeypatch.setattr(main_module, "new_request_agent", FakeRequestAgent)
    client = TestClient(app)
    session_id = initial_session_id
    for _ in range(8):
        request_id = str(uuid.uuid4())
        response = client.post(
            path,
            json={"prompt": "Hello", "session_id": session_id},
            headers={
                "Authorization": f"Bearer {SERVICE_TOKEN}",
                "X-Baoview-Delegation": _delegation(request_id),
                "X-Request-ID": request_id,
            },
        )
        assert response.status_code == 200
        session_id = response.json()["session_id"]
        assert session_id == initial_session_id

    request_id = str(uuid.uuid4())
    response = client.post(
        path,
        json={"prompt": "Hello", "session_id": initial_session_id},
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Baoview-Delegation": _delegation(request_id, sub="another-subject"),
            "X-Request-ID": request_id,
        },
    )
    assert response.status_code == 200
    assert response.json()["session_id"] == initial_session_id
    assert len(set(internal_sessions[:8])) == 1
    assert internal_sessions[0] == (
        f"baoview-{main_module.principal_reference('oidc-subject-opaque')}-"
        f"{initial_session_id}"
    )
    assert internal_sessions[8] == (
        f"baoview-{main_module.principal_reference('another-subject')}-"
        f"{initial_session_id}"
    )
    assert internal_sessions[0] != internal_sessions[8]


@pytest.mark.parametrize(
    ("headers", "expected_status"),
    [
        ({}, 401),
        ({"Authorization": f"Bearer {SERVICE_TOKEN}"}, 401),
        (
            {
                "Authorization": f"Bearer {SERVICE_TOKEN}",
                "X-Baoview-Delegation": _delegation(str(uuid.uuid4())),
            },
            401,
        ),
    ],
)
def test_ff_query_rejects_missing_or_mismatched_delegation(
    monkeypatch, headers, expected_status
):
    _configure_auth(monkeypatch)
    response = TestClient(app).post(
        "/ff/query",
        json={"prompt": "Read only question"},
        headers=headers,
    )

    assert response.status_code == expected_status


def test_ff_query_rejects_unauthenticated_service_and_browser_identity(
    monkeypatch,
):
    _configure_auth(monkeypatch)
    request_id = str(uuid.uuid4())
    delegation = _delegation(request_id)
    client = TestClient(app)

    unauthenticated = client.post(
        "/ff/query",
        json={"prompt": "Read only question"},
        headers={
            "X-Baoview-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )
    spoofed = client.post(
        "/ff/query",
        json={"prompt": "Read only question", "sub": "browser-user"},
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Baoview-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )

    assert unauthenticated.status_code == 401
    assert spoofed.status_code == 422


def test_ff_query_rejects_expired_delegation(monkeypatch):
    _configure_auth(monkeypatch)
    request_id = str(uuid.uuid4())
    now = int(time.time())
    expired = _delegation(
        request_id,
        iat=now - 600,
        exp=now - 300,
    )
    response = TestClient(app).post(
        "/ff/query",
        json={"prompt": "Read only question"},
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Baoview-Delegation": expired,
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 401


def test_registered_future_service_uses_configured_identity_and_scope(monkeypatch):
    service_id = "research-assistant"
    service_token = "research-service-" + "r" * 40
    secret = "research-delegation-" + "g" * 40
    _configure_auth(monkeypatch)
    monkeypatch.setenv("RESEARCH_SERVICE_TOKEN", service_token)
    monkeypatch.setenv("RESEARCH_DELEGATION_SECRET", secret)
    monkeypatch.setenv(
        "AGENT_TRUSTED_SERVICES",
        json.dumps(
            {
                service_id: {
                    "service_token_env": "RESEARCH_SERVICE_TOKEN",
                    "delegation_secret_env": "RESEARCH_DELEGATION_SECRET",
                    "audience": "agent-starter",
                    "scopes": ["catalog.read"],
                    "query_scope": "catalog.read",
                    "delegation_header": "X-Research-Delegation",
                    "delegation_mode": "signed",
                    "handler": "agent",
                    "tool_context": "generic",
                }
            }
        ),
    )
    request_id = str(uuid.uuid4())
    delegation = _delegation(
        request_id,
        secret=secret,
        iss=service_id,
        aud="agent-starter",
        scope=["catalog.read"],
    )

    class GenericIntegratedAgent:
        def __init__(self):
            self.tools = None
            self.last_usage = {}

        def plan_and_execute(self, prompt, session_id):
            assert session_id.startswith(f"{service_id}-")
            assert self.tools.ff_delegation is None
            assert self.tools.query_policies({"query": "private"}).startswith(
                "Baoview policy tool is unavailable"
            )
            return SimpleNamespace(response="Registered service response.")

    fake_agent = GenericIntegratedAgent()
    monkeypatch.setattr(main_module, "new_request_agent", lambda: fake_agent)
    response = TestClient(app).post(
        f"/integrations/{service_id}/query",
        json={"prompt": "public catalog question"},
        headers={
            "Authorization": f"Bearer {service_token}",
            "X-Research-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id
    assert response.json()["response"] == "Registered service response."


def test_baoview_integrated_query_uses_baoview_planner_adapter(monkeypatch):
    request_id = str(uuid.uuid4())
    tools_created = []
    tool_calls = []
    agent_calls = []

    class PolicyTools:
        def __init__(self, **kwargs):
            tools_created.append(kwargs)

        def query_member_policies(self, arguments):
            tool_calls.append(arguments)
            return json.dumps({
                "sourceType": "structured_policy",
                "memberMatch": "matched",
                "member": {"id": "member-hou", "name": "侯甦丽"},
                "policies": [{"id": "policy-hou", "name": "护理保障"}],
                "policyDocuments": [{
                    "documentId": "b" * 32,
                    "policyId": "policy-hou",
                    "policyName": "护理保障",
                }],
            })

    class RequestAgent:
        safety = SafetyLayer()
        last_usage = {}
        tools = None

        def model_call(self, _prompt):
            return json.dumps({
                "steps": [{
                    "action": "tool",
                    "tool": "query_member_policies",
                    "arguments": {"memberName": "侯甦丽"},
                    "input": "侯甦丽需要护理",
                }]
            }, ensure_ascii=False)

        def run(self, prompt, session_id="default", **kwargs):
            agent_calls.append((prompt, session_id, kwargs))
            return "Baoview policy answer."

    agent = RequestAgent()
    monkeypatch.setattr(main_module, "new_request_agent", lambda: agent)
    monkeypatch.setattr(main_module, "Tools", PolicyTools)

    result = main_module._run_integrated_agent_query(
        "侯甦丽需要护理时，用哪个保单覆盖费用？",
        "baoview-session",
        "signed-delegation",
        request_id,
        "baoview",
        "baoview",
    )

    assert tools_created == [{
        "ff_delegation": "signed-delegation",
        "request_id": request_id,
    }]
    assert tool_calls == [{"memberName": "侯甦丽"}]
    assert result["response"] == "Baoview policy answer."
    assert agent_calls[0][2]["retrieval_document_ids"] == ["b" * 32]
    assert agent_calls[0][2]["require_retrieval_context"] is True


@pytest.mark.parametrize(
    ("claim_overrides", "registered_service"),
    [
        ({"iss": "unknown-client"}, "research-assistant"),
        ({"aud": "wrong-audience"}, "research-assistant"),
        ({"scope": ["catalog.write"]}, "research-assistant"),
    ],
)
def test_registered_service_rejects_unknown_issuer_audience_and_scope(
    monkeypatch, claim_overrides, registered_service
):
    service_token = "research-service-" + "r" * 40
    downstream_token = "research-downstream-" + "d" * 40
    secret = "research-delegation-" + "g" * 40
    monkeypatch.setenv("RESEARCH_SERVICE_TOKEN", service_token)
    monkeypatch.setenv("RESEARCH_DOWNSTREAM_TOKEN", downstream_token)
    monkeypatch.setenv("RESEARCH_DELEGATION_SECRET", secret)
    monkeypatch.setenv(
        "AGENT_TRUSTED_SERVICES",
        json.dumps(
            {
                registered_service: {
                    "service_token_env": "RESEARCH_SERVICE_TOKEN",
                    "delegation_secret_env": "RESEARCH_DELEGATION_SECRET",
                    "downstream_token_env": "RESEARCH_DOWNSTREAM_TOKEN",
                    "audience": "agent-starter",
                    "scopes": ["catalog.read"],
                    "query_scope": "catalog.read",
                    "delegation_header": "X-Research-Delegation",
                    "delegation_mode": "signed",
                    "handler": "agent",
                    "tool_context": "generic",
                }
            }
        ),
    )
    request_id = str(uuid.uuid4())
    claims = {
        "iss": registered_service,
        "aud": "agent-starter",
        "scope": ["catalog.read"],
    }
    claims.update(claim_overrides)
    delegation = _delegation(request_id, secret=secret, **claims)
    response = TestClient(app).post(
        f"/integrations/{registered_service}/query",
        json={"prompt": "question"},
        headers={
            "Authorization": f"Bearer {service_token}",
            "X-Research-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 401


def test_unregistered_service_is_rejected(monkeypatch):
    _configure_auth(monkeypatch)
    response = TestClient(app).post(
        "/integrations/unregistered/query",
        json={"prompt": "question"},
        headers={
            "Authorization": f"Bearer {SERVICE_TOKEN}",
            "X-Request-ID": str(uuid.uuid4()),
            "X-Baoview-Delegation": "not-used",
        },
    )

    assert response.status_code == 404


def test_registered_service_rejects_reused_service_and_signing_credentials(
    monkeypatch,
):
    reused = "reused-secret-" + "x" * 40
    _configure_auth(monkeypatch)
    monkeypatch.setenv("RESEARCH_SERVICE_TOKEN", reused)
    monkeypatch.setenv("RESEARCH_DELEGATION_SECRET", reused)
    monkeypatch.setenv(
        "AGENT_TRUSTED_SERVICES",
        json.dumps(
            {
                "research-assistant": {
                    "service_token_env": "RESEARCH_SERVICE_TOKEN",
                    "delegation_secret_env": "RESEARCH_DELEGATION_SECRET",
                    "audience": "agent-starter",
                    "scopes": ["catalog.read"],
                    "query_scope": "catalog.read",
                    "delegation_header": "X-Research-Delegation",
                    "delegation_mode": "signed",
                    "handler": "agent",
                    "tool_context": "generic",
                }
            }
        ),
    )
    request_id = str(uuid.uuid4())
    delegation = _delegation(
        request_id,
        secret=reused,
        iss="research-assistant",
        scope=["catalog.read"],
    )
    response = TestClient(app).post(
        "/integrations/research-assistant/query",
        json={"prompt": "question"},
        headers={
            "Authorization": f"Bearer {reused}",
            "X-Research-Delegation": delegation,
            "X-Request-ID": request_id,
        },
    )

    assert response.status_code == 503


def test_generic_query_cannot_call_ff_tools_without_delegated_context(monkeypatch):
    monkeypatch.setenv("FF_AGENT_TOKEN", TOOL_TOKEN)
    outbound = []
    monkeypatch.setattr(
        tools_module,
        "urlopen",
        lambda *args, **kwargs: outbound.append((args, kwargs)),
    )

    class GenericQueryAgent:
        def __init__(self):
            self.tools = tools_module.Tools()
            self.safety = SimpleNamespace(validate=lambda prompt: prompt)
            self.last_usage = {}

        def plan_and_execute(self, prompt, session_id):
            return SimpleNamespace(
                response=self.tools.query_policies({"query": prompt})
            )

    monkeypatch.setattr(
        main_module, "new_request_agent", GenericQueryAgent
    )
    response = TestClient(app).post(
        "/query",
        json={"prompt": "private policy query"},
    )

    assert response.status_code == 200
    assert "delegated request context is required" in response.json()["response"]
    assert outbound == []


def test_ff_model_logs_full_development_payload_cost_and_response(
    monkeypatch, caplog
):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("OPENAI_INPUT_COST_PER_1M_TOKENS", "2")
    monkeypatch.setenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", "4")
    config = SimpleNamespace(
        name="openai",
        api_key="do-not-log-api-key",
        base_url="https://model.example/v1",
        model="ff-test-model",
        system_prompt="FF system instructions",
    )
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="Private model response"),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=25),
    )
    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return completion

    class FakeOpenAI:
        def __init__(self, **kwargs):
            assert kwargs["api_key"] == "do-not-log-api-key"
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(agent_module, "resolve_model_provider", lambda: config)
    monkeypatch.setattr(agent_module, "OpenAI", FakeOpenAI)
    caplog.set_level("INFO", logger="agent_starter")
    request_id = str(uuid.uuid4())
    instance = Agent()

    with ff_model_diagnostics_scope(request_id), model_call_stage("planner"):
        assert instance.model_call("Private user prompt") == "Private model response"

    request_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.request"
    )
    completion_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.completed"
    )
    assert captured["messages"] == [
        {"role": "system", "content": "FF system instructions"},
        {"role": "user", "content": "Private user prompt"},
    ]
    assert request_log.fields["input"] == captured["messages"]
    assert request_log.fields["request_id"] == request_id
    assert request_log.fields["model_call_index"] == 1
    assert request_log.fields["stage"] == "planner"
    assert completion_log.fields["output"] == "Private model response"
    assert completion_log.fields["finish_reason"] == "stop"
    assert completion_log.fields["input_tokens"] == 100
    assert completion_log.fields["output_tokens"] == 25
    assert completion_log.fields["input_cost_per_1m_tokens"] == "2"
    assert completion_log.fields["output_cost_per_1m_tokens"] == "4"
    assert completion_log.fields["estimated_cost_usd"] == pytest.approx(0.0003)
    assert completion_log.fields["cost_status"] == "estimated"
    fields_text = json.dumps(
        [getattr(record, "fields", {}) for record in caplog.records]
    )
    assert "do-not-log-api-key" not in fields_text


def test_ff_model_logs_metadata_only_outside_development(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    config = SimpleNamespace(
        name="openai",
        api_key="secret-key-not-logged",
        base_url=None,
        model="ff-test-model",
        system_prompt="private system prompt",
    )
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content="private response"),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=4),
    )

    class FakeCompletions:
        def create(self, **_kwargs):
            return completion

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(agent_module, "resolve_model_provider", lambda: config)
    monkeypatch.setattr(agent_module, "OpenAI", FakeOpenAI)
    caplog.set_level("INFO", logger="agent_starter")

    with ff_model_diagnostics_scope(str(uuid.uuid4())):
        Agent().model_call("private input")

    request_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.request"
    )
    completion_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.completed"
    )
    assert "input" not in request_log.fields
    assert "output" not in completion_log.fields
    fields_text = json.dumps(
        [getattr(record, "fields", {}) for record in caplog.records]
    )
    for private_value in (
        "private system prompt",
        "private input",
        "private response",
        "secret-key-not-logged",
    ):
        assert private_value not in fields_text


def test_ff_model_logs_empty_content_and_refusal_metadata(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    config = SimpleNamespace(
        name="openai",
        api_key="not-logged",
        base_url=None,
        model="ff-test-model",
        system_prompt="FF system instructions",
    )
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=None, refusal="Request refused"),
            )
        ],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=0),
    )

    class FakeCompletions:
        def create(self, **_kwargs):
            return completion

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(agent_module, "resolve_model_provider", lambda: config)
    monkeypatch.setattr(agent_module, "OpenAI", FakeOpenAI)
    caplog.set_level("INFO", logger="agent_starter")
    request_id = str(uuid.uuid4())

    with ff_model_diagnostics_scope(request_id):
        assert Agent().model_call("prompt") == ""

    completed = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.completed"
    )
    assert completed.fields["request_id"] == request_id
    assert completed.fields["finish_reason"] == "stop"
    assert completed.fields["output_type"] == "NoneType"
    assert completed.fields["output_chars"] == 0
    assert completed.fields["refusal_present"] is True
    assert completed.fields["output"] is None
    assert completed.fields["refusal"] == "Request refused"


def test_ff_model_failure_logs_safe_type_and_reason(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    config = SimpleNamespace(
        name="openai",
        api_key="secret-key-not-logged",
        base_url=None,
        model="ff-test-model",
        system_prompt="FF system instructions",
    )

    class FakeCompletions:
        def create(self, **_kwargs):
            raise RuntimeError("private response and secret-key-not-logged")

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(agent_module, "resolve_model_provider", lambda: config)
    monkeypatch.setattr(agent_module, "OpenAI", FakeOpenAI)
    caplog.set_level("INFO", logger="agent_starter")
    request_id = str(uuid.uuid4())

    with ff_model_diagnostics_scope(request_id), pytest.raises(RuntimeError) as error:
        Agent().model_call("private prompt")

    assert str(error.value) == "openai API call failed (RuntimeError)"
    failure = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.baoview.model.failed"
    )
    assert failure.fields["request_id"] == request_id
    assert failure.fields["model_call_index"] == 1
    assert failure.fields["failure_reason"] == "provider_call_failed"
    assert failure.fields["error_type"] == "RuntimeError"
    fields_text = json.dumps(
        [getattr(record, "fields", {}) for record in caplog.records]
    )
    assert "private response" not in fields_text
    assert "secret-key-not-logged" not in fields_text
