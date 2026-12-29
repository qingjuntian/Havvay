import io
import json
import logging

import pytest
from fastapi.testclient import TestClient

from src.agent import Agent
from src.main import app
from src import main as main_module
from src.planner import Executor, Planner, PlanStep
from src.structured_logging import (
    JsonLogFormatter,
    call_model,
    content_fields,
    log_event,
    logger as structured_logger,
    query_scope,
    record_model_call,
    record_plan,
    request_id_context,
    run_tool,
)


def _capture_logs(monkeypatch):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    monkeypatch.setattr(structured_logger, "handlers", [handler])
    monkeypatch.setattr(structured_logger, "propagate", False)
    return stream


def test_named_policy_plan_logs_registered_tool_name(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    record_plan([PlanStep("step-1", "tool", "private question", "query_named_policy")])
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    step = next(item for item in records if item["event"] == "agent.plan.step")
    assert step["tool_name"] == "query_named_policy"
    assert "private question" not in stream.getvalue()


class _FakeAgent:
    def __init__(self):
        self.last_usage = {}
        self.safety = type("Safety", (), {"validate": lambda _self, value: value})()
        self.memory = type("Memory", (), {
            "get": lambda _self, _session: [],
            "add": lambda _self, *_args: None,
        })()
        self.long_term_memory = type("LongTermMemory", (), {
            "search": lambda _self, _prompt, top_k=2: [],
            "add": lambda _self, *_args: None,
        })()
        self.retriever = type("Retriever", (), {
            "retrieve": lambda _self, _prompt, top_k=3: [],
        })()
        self.tools = type("Tools", (), {
            "calc": lambda _self, _prompt: "Calculation result: 3",
        })()

    def new_request(self):
        return self

    def plan_and_execute(self, prompt, session_id="default"):
        return type("Result", (), {"response": "safe answer"})()

    def multi_agent_plan_and_execute(self, prompt, session_id="default"):
        return type("Result", (), {"response": "safe answer"})()

    @staticmethod
    def _is_follow_up(prompt, history):
        return False

    @staticmethod
    def _empty_usage():
        return {}

    @staticmethod
    def iter_model_stream(prompt):
        yield "safe answer"


def test_query_events_capture_prompt_and_request_id(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "test")
    monkeypatch.setattr(main_module, "agent", _FakeAgent())
    query = "What is my private policy question?"
    response = TestClient(app).post(
        "/query",
        json={"prompt": query},
        headers={"X-Request-ID": "e2e-request.123"},
    )

    assert response.status_code == 200
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    query_records = [item for item in records if item["event"].startswith("agent.query.")]
    assert [item["event"] for item in query_records] == [
        "agent.query.started", "agent.query.completed",
    ]
    assert query_records[0]["timestamp"].endswith("Z")
    assert query_records[0]["level"] == "INFO"
    assert query_records[0]["service"] == "agent"
    assert query_records[0]["environment"] == "test"
    assert query_records[0]["message"] == "Agent query started"
    assert all(item["request_id"] == "e2e-request.123" for item in query_records)
    assert query_records[0]["query_chars"] == len(query)
    assert "query" not in query_records[0]
    assert query_records[-1]["status"] == "completed"
    assert query_records[-1]["tool_sequence"] == []


def test_multi_agent_and_stream_queries_keep_request_id(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setattr(main_module, "agent", _FakeAgent())
    client = TestClient(app)
    for path in ("/query/multi-agent", "/query/stream"):
        identifier = f"request-{path.rsplit('/', 1)[-1]}"
        response = client.post(
            path,
            json={"prompt": "follow this safe query"},
            headers={"X-Request-ID": identifier},
        )
        assert response.status_code == 200
        assert response.headers["X-Request-ID"] == identifier
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    queries = [item for item in records if item["event"].startswith("agent.query.")]
    assert {item["request_id"] for item in queries} == {
        "request-multi-agent", "request-stream",
    }
    assert len(queries) == 4


def test_workflow_and_bookview_query_events_are_correlated(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    monkeypatch.setattr(main_module, "new_request_agent", _FakeAgent)
    monkeypatch.setattr(
        main_module,
        "_run_workflow",
        lambda *_args, **_kwargs: type(
            "Snapshot", (), {"values": {"response": "safe answer", "log": []}, "next": []}
        )(),
    )
    workflow_response = TestClient(app).post(
        "/query/workflow",
        json={"prompt": "workflow question"},
        headers={"X-Request-ID": "workflow-request"},
    )
    assert workflow_response.status_code == 200

    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_TOKEN", "a" * 40)
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "b" * 40)
    monkeypatch.setattr(
        main_module, "run_bookview_query",
        lambda prompt, request_id, delegation: {"response": "safe answer"},
    )
    bookview_response = TestClient(app).post(
        "/bookview/query",
        json={"prompt": "bookview question"},
        headers={
            "X-Request-ID": "bookview-request",
            "Authorization": f"Bearer {'a' * 40}",
            "X-Bookview-Delegation": "delegated-user",
        },
    )
    assert bookview_response.status_code == 200
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    queries = [item for item in records if item["event"].startswith("agent.query.")]
    assert {
        item["request_id"] for item in queries
    } == {"workflow-request", "bookview-request"}
    assert len(queries) == 4
    bookview_start = next(
        item for item in queries
        if item["event"] == "agent.query.started"
        and item["operation"] == "bookview.query"
    )
    assert bookview_start["query"] == "bookview question"
    assert bookview_start["request_id"] == "bookview-request"
    assert "delegated-user" not in stream.getvalue()
    assert "a" * 40 not in stream.getvalue()
    assert "safe answer" not in stream.getvalue()


def test_tool_events_record_order_status_and_never_result_content(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    with query_scope("tool-request", "test", "safe query"):
        assert run_tool("calc", lambda: "Calculation result: 3") == "Calculation result: 3"
        assert run_tool(
            "query_policies",
            lambda: "FF policy query failed: HTTP 503. secret-tool-result",
        )
        run_tool("secret-untrusted-tool-name", lambda: "safe metadata only")

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    tools = [
        item for item in records
        if item["event"] in {"agent.tool.completed", "agent.tool.failed"}
    ]
    assert [(item["tool_name"], item["sequence_index"], item["status"]) for item in tools] == [
        ("calc", 1, "succeeded"),
        ("query_policies", 2, "failed"),
        ("unknown", 3, "succeeded"),
    ]
    assert all(item["request_id"] == "tool-request" for item in tools)
    assert "secret-tool-result" not in stream.getvalue()
    assert "secret-untrusted-tool-name" not in stream.getvalue()
    summary = next(item for item in records if item["event"] == "agent.query.completed")
    assert summary["tool_sequence"] == [
        {"index": 1, "name": "calc", "status": "succeeded"},
        {"index": 2, "name": "query_policies", "status": "failed"},
        {"index": 3, "name": "unknown", "status": "succeeded"},
    ]


def test_model_call_usage_aggregates_multiple_calls_and_labels_estimates(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("OPENAI_INPUT_COST_PER_1M_TOKENS", "2")
    monkeypatch.setenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", "4")

    class _Usage:
        prompt_tokens = 10
        completion_tokens = 5
        total_tokens = 15

    class _Completions:
        def create(self, **kwargs):
            return type(
                "Completion",
                (),
                {
                    "choices": [
                        type(
                            "Choice",
                            (),
                            {"message": type("Message", (), {"content": "answer"})()},
                        )()
                    ],
                    "usage": _Usage(),
                },
            )()

    fake_client = type(
        "Client",
        (),
        {"chat": type("Chat", (), {"completions": _Completions()})()},
    )()
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: fake_client)
    agent = Agent()
    with query_scope("model-request", "test", "query text"):
        assert agent.model_call("first prompt") == "answer"
        assert agent.model_call("second prompt") == "answer"

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    calls = [item for item in records if item["event"] == "agent.model.call.completed"]
    assert len(calls) == 2
    assert all(item["token_source"] == "provider_reported" for item in calls)
    assert calls[0]["input"][0]["role"] == "system"
    assert calls[0]["input"][1]["content"] == "first prompt"
    assert calls[0]["output"] == "answer"
    assert all(item["cost_status"] == "estimated" for item in calls)
    summary = next(item for item in records if item["event"] == "agent.query.completed")
    assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"]) == (
        20, 10, 30,
    )
    assert summary["estimated_cost_usd"] == 0.00008


def test_query_correlates_multiple_model_calls_and_aggregates_usage(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("OPENAI_INPUT_COST_PER_1M_TOKENS", "2")
    monkeypatch.setenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", "4")
    contents = iter([
        '{"steps":[{"action":"respond","input":"answer safely"}]}',
        "answer",
    ])

    class _Usage:
        prompt_tokens = 10
        completion_tokens = 5
        total_tokens = 15

    class _Completions:
        def create(self, **kwargs):
            return type(
                "Completion",
                (),
                {
                    "choices": [
                        type(
                            "Choice",
                            (),
                            {"message": type("Message", (), {"content": next(contents)})()},
                        )()
                    ],
                    "usage": _Usage(),
                },
            )()

    client = type(
        "Client",
        (),
        {"chat": type("Chat", (), {"completions": _Completions()})()},
    )()
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: client)

    class _Memory:
        get = lambda _self, _session: []
        add = lambda _self, *_args: None

    class _LongTermMemory(_Memory):
        search = lambda _self, _prompt, top_k=2: []

    class _Retriever:
        retrieve = lambda _self, _prompt, top_k=3: []

    monkeypatch.setattr(
        main_module,
        "agent",
        Agent(
            retriever=_Retriever(),
            memory=_Memory(),
            long_term_memory=_LongTermMemory(),
            tools=object(),
        ),
    )
    response = TestClient(app).post(
        "/query",
        json={"prompt": "integration request question"},
        headers={"X-Request-ID": "model-e2e-request"},
    )
    assert response.status_code == 200

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    model_events = [item for item in records if item["event"] == "agent.model.call.completed"]
    assert len(model_events) == 2
    assert all(item["request_id"] == "model-e2e-request" for item in model_events)
    summary = next(item for item in records if item["event"] == "agent.query.completed")
    assert summary["request_id"] == "model-e2e-request"
    assert (summary["input_tokens"], summary["output_tokens"], summary["total_tokens"]) == (
        20, 10, 30,
    )
    assert summary["estimated_cost_usd"] == 0.00008


def test_model_cost_is_unknown_without_configured_rates(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.delenv("OPENAI_INPUT_COST_PER_1M_TOKENS", raising=False)
    monkeypatch.delenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", raising=False)
    record_model_call(
        provider="openai", model="test-model", input_tokens=3, output_tokens=2,
        token_source="estimated", cache_status="miss", duration_ms=1.0,
        estimated_cost_usd=None,
    )
    with query_scope("unknown-cost", "test", "query"):
        record_model_call(
            provider="openai", model="test-model", input_tokens=3, output_tokens=2,
            token_source="estimated", cache_status="miss", duration_ms=1.0,
            estimated_cost_usd=None,
        )
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert records[0]["token_source"] == "estimated"
    assert records[0]["estimated_cost_usd"] is None
    assert records[0]["cost_status"] == "unknown"
    summary = next(item for item in records if item["event"] == "agent.query.completed")
    assert summary["estimated_cost_usd"] is None
    assert summary["cost_status"] == "unknown"


def test_bookview_model_calls_use_structured_usage_events(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("OPENAI_INPUT_COST_PER_1M_TOKENS", "1")
    monkeypatch.setenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", "2")
    completion = type(
        "Completion",
        (),
        {
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            "choices": [
                type("Choice", (), {
                    "message": type("Message", (), {"content": "private result"})()
                })()
            ],
        },
    )()
    with query_scope("bookview-model", "bookview.query", "private query"):
        assert call_model(
            "openai", "test-model", [{"role": "user", "content": "private query"}],
            lambda: completion,
        ) is completion

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    model_event = next(item for item in records if item["event"] == "agent.model.call.completed")
    assert model_event["request_id"] == "bookview-model"
    assert (model_event["input_tokens"], model_event["output_tokens"]) == (12, 7)
    assert model_event["cost_status"] == "estimated"
    assert "private result" not in stream.getvalue()
    assert "private query" in stream.getvalue()


def test_tool_exception_logs_type_without_exception_content(monkeypatch):
    stream = _capture_logs(monkeypatch)
    with query_scope("tool-error-request", "test", "safe query"):
        with pytest.raises(RuntimeError):
            run_tool("search_web", lambda: (_ for _ in ()).throw(
                RuntimeError("private-result-and-token")
            ))
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    failed = next(item for item in records if item["event"] == "agent.tool.failed")
    assert failed["tool_name"] == "search_web"
    assert failed["status"] == "failed"
    assert failed["error_type"] == "RuntimeError"
    assert failed["request_id"] == "tool-error-request"
    assert "private-result-and-token" not in stream.getvalue()


def test_development_logs_full_tool_and_model_payloads_but_redacts_credentials(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    monkeypatch.setenv("OPENAI_API_KEY", "test-api-key-value")

    with query_scope("debug-payloads", "test", "private query"):
        run_tool(
            "query_self_policies",
            lambda: {
                "policy": "private policy result",
                "access_token": "result-token-value",
            },
            arguments={
                "query": "private policy query",
                "api_key": "input-key-value",
                "authorization": "Bearer header-token-value",
            },
        )
        record_model_call(
            provider="openai",
            model="test-model",
            input_tokens=3,
            output_tokens=2,
            token_source="estimated",
            cache_status="miss",
            duration_ms=1.0,
            estimated_cost_usd=None,
            model_input=(
                "prompt with token=inline-token-value and "
                "Authorization: Bearer header-token-value and "
                "password is inline-password-value"
            ),
            model_output="private model result",
        )

    serialized = stream.getvalue()
    records = [json.loads(line) for line in serialized.splitlines()]
    tool_events = [item for item in records if item["event"].startswith("agent.tool.")]
    assert any(item["event"] == "agent.tool.started" for item in tool_events)
    tool_result = next(
        item for item in tool_events if item["event"] == "agent.tool.completed"
    )
    assert tool_result["tool_name"] == "query_self_policies"
    assert tool_result["arguments"]["query"] == "private policy query"
    assert tool_result["result"]["policy"] == "private policy result"
    model_event = next(
        item for item in records if item["event"] == "agent.model.call.completed"
    )
    assert model_event["input"].startswith("prompt")
    assert model_event["output"] == "private model result"
    for secret in (
        "test-api-key-value",
        "result-token-value",
        "input-key-value",
        "header-token-value",
        "inline-token-value",
        "inline-password-value",
    ):
        assert secret not in serialized


@pytest.mark.parametrize("environment", ["production", "test", None])
def test_full_payloads_require_explicit_development_environment(monkeypatch, environment):
    stream = _capture_logs(monkeypatch)
    if environment is None:
        monkeypatch.delenv("AGENT_ENVIRONMENT", raising=False)
        monkeypatch.setenv("ENV", "development")
    else:
        monkeypatch.setenv("AGENT_ENVIRONMENT", environment)

    with query_scope("payload-gate", "test", "private query"):
        run_tool(
            "calc",
            lambda: "private tool result",
            arguments={"expression": "private tool input"},
        )
        Planner(
            model_call=lambda _prompt: (
                '{"steps":[{"action":"respond","input":"private planner input",'
                '"reason":"private planner rationale"}]}'
            )
        ).plan("private planner request")
        record_model_call(
            provider="test",
            model="test-model",
            input_tokens=1,
            output_tokens=1,
            token_source="estimated",
            cache_status="miss",
            duration_ms=1.0,
            estimated_cost_usd=None,
            model_input="private model input",
            model_output="private model output",
        )

    serialized = stream.getvalue()
    assert "private query" not in serialized
    assert "private tool input" not in serialized
    assert "private tool result" not in serialized
    assert "private planner input" not in serialized
    assert "private planner rationale" not in serialized
    assert "private model input" not in serialized
    assert "private model output" not in serialized
    planned_step = next(
        item for item in map(json.loads, serialized.splitlines())
        if item["event"] == "agent.plan.step"
    )
    assert planned_step["reason"] == "available"


@pytest.mark.parametrize("environment", ["development", "production"])
def test_llm_planner_logs_steps_before_validation_with_payload_gating(
    monkeypatch, environment
):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", environment)
    planner = Planner(model_call=lambda _prompt: json.dumps({
        "steps": [
            {
                "action": "tool",
                "tool": "calc",
                "arguments": {"expression": "private expression"},
                "input": "private input token=secret-value",
            },
            {
                "action": "tool",
                "tool": "private unregistered tool",
                "arguments": {"query": "private argument"},
                "input": "private second input",
            },
        ]
    }))
    token = request_id_context.set("planner-request")
    try:
        with pytest.raises(ValueError, match="Unsupported planned tool"):
            planner._llm_plan("private task")
    finally:
        request_id_context.reset(token)

    records = [
        json.loads(line) for line in stream.getvalue().splitlines()
        if json.loads(line)["event"] == "agent.plan.llm_step"
    ]
    assert len(records) == 2
    assert [record["step_id"] for record in records] == ["step-1", "step-2"]
    assert all(record["request_id"] == "planner-request" for record in records)
    assert records[0]["action"] == "tool"
    assert records[0]["tool"] == "calc"
    if environment == "development":
        assert records[0]["arguments"] == {"expression": "private expression"}
        assert records[0]["step_input"] == "private input token=[REDACTED]"
        assert records[1]["tool"] == "private unregistered tool"
        assert records[1]["arguments"] == {"query": "private argument"}
    else:
        assert records[1]["tool"] == "unregistered"
        assert all("arguments" not in record and "step_input" not in record for record in records)
        assert "private" not in stream.getvalue()
    assert "secret-value" not in stream.getvalue()


def test_plan_trace_records_source_reason_and_step_lifecycle(monkeypatch):
    stream = _capture_logs(monkeypatch)
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")

    class _Agent:
        tools = type("Tools", (), {
            "calc": lambda _self, _expression: "calculation result",
        })()
        safety = type("Safety", (), {"validate": lambda _self, value: value})()
        memory = None
        long_term_memory = None
        run = lambda _self, prompt, session_id="default": prompt

    planner = Planner(
        model_call=lambda _prompt: (
            '{"steps":[{"action":"tool","tool":"calc",'
            '"arguments":{"expression":"2 + 3"},"input":"calculate 2 + 3"}]}'
        )
    )
    steps = planner.plan("calculate 2 + 3")
    Executor(_Agent()).execute(steps)

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    planned_step = next(item for item in records if item["event"] == "agent.plan.step")
    assert planned_step["source"] == "llm"
    assert planned_step["reason"] == "unavailable"
    assert planned_step["arguments"] == {"expression": "2 + 3"}
    assert [item["event"] for item in records if item["event"].startswith("agent.step.")] == [
        "agent.step.started",
        "agent.step.completed",
    ]

    fallback_step = Planner().plan("calculate 2 + 3")[0]
    assert fallback_step.source == "fallback_rule"
    assert fallback_step.reason == "matched_rule:calculate_keyword"


def test_content_fields_are_development_only_and_redacted(monkeypatch):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    development = content_fields("result", {
        "answer": "private answer",
        "api_key": "private-key",
    })
    assert development["result"]["answer"] == "private answer"
    assert development["result"]["api_key"] == "[REDACTED]"

    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    production = content_fields("result", "private answer")
    assert production["result_available"] is True
    assert production["result_chars"] > 0
    assert "result" not in production
    assert "private answer" not in json.dumps(production)


def test_log_event_uses_request_context(monkeypatch):
    stream = _capture_logs(monkeypatch)
    token = request_id_context.set("structured-request")
    try:
        log_event(logging.INFO, "agent.trace.test", detail="safe")
    finally:
        request_id_context.reset(token)

    record = json.loads(stream.getvalue().splitlines()[0])
    assert record["event"] == "agent.trace.test"
    assert record["request_id"] == "structured-request"
