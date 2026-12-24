import json
import asyncio
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient

from src.main import app
import src.main as main_module


class FakeSafety:
    def validate(self, prompt):
        return prompt.strip()


class FakeMemory:
    def get(self, session_id):
        return []

    def add(self, session_id, prompt, response):
        return None


class FakeLongTermMemory:
    def search(self, prompt, top_k=2):
        return []

    def add(self, session_id, prompt, response):
        return None


class FakeRetriever:
    def retrieve(self, prompt, top_k=3):
        return []


class FakeTools:
    def calc(self, prompt):
        return "calculated"

    def search_web(self, query):
        return f"search results for: {query} (stub)"


class FakeAgent:
    @staticmethod
    def _is_follow_up(prompt, history):
        return False

    def __init__(self):
        self.safety = FakeSafety()
        self.memory = FakeMemory()
        self.long_term_memory = FakeLongTermMemory()
        self.retriever = FakeRetriever()
        self.tools = FakeTools()
        self.last_usage = {
            "provider": "test",
            "model": "fake-model",
            "prompt_tokens": 1,
            "completion_tokens": 2,
            "total_tokens": 3,
            "estimated_cost_usd": 0.0,
        }

    def run(self, prompt, session_id="default"):
        return f"answer to {prompt}"

    def _empty_usage(self):
        return {
            "provider": None,
            "model": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
        }

    def iter_model_stream(self, prompt):
        yield "streamed Chinese: 中文"
        yield " answer"

    def new_request(self):
        return self


def test_health_endpoint():
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_internal_contract_document_endpoint_authenticates_and_receives_extracted_pages(monkeypatch):
    received = []
    monkeypatch.setenv("FF_AGENT_TOKEN", "shared-token")
    monkeypatch.setattr(main_module, "_policy_vector_store", lambda: "vector-store")

    def fake_index(
        document_id,
        filename,
        pages,
        vector_store,
        *,
        metadata,
        source_service,
        source_hash,
    ):
        received.append((
            document_id, filename, pages, vector_store,
            metadata, source_service, source_hash,
        ))
        return {
            "document_id": document_id,
            "chunk_count": 1,
            "collection": "insurance_contracts",
        }

    monkeypatch.setattr(main_module, "index_contract_pages", fake_index)
    client = TestClient(app)
    payload = {
        "filename": "terms.pdf",
        "pages": ["保险责任", "等待期九十日"],
        "metadata": {"productName": "家庭医疗险"},
        "source_service": "baoview",
        "source_hash": "pdf-sha256",
    }

    unauthorized = client.put(
        "/internal/documents/document-123",
        json=payload,
    )
    response = client.put(
        "/internal/documents/document-123",
        json=payload,
        headers={
            "Authorization": "Bearer shared-token",
        },
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert response.json() == {
        "document_id": "document-123",
        "chunk_count": 1,
        "collection": "insurance_contracts",
    }
    assert received == [(
        "document-123",
        "terms.pdf",
        ["保险责任", "等待期九十日"],
        "vector-store",
        {"productName": "家庭医疗险"},
        "baoview",
        "pdf-sha256",
    )]


def test_query_endpoint_uses_agent_without_external_services(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())

    response = TestClient(app).post(
        "/query",
        json={"prompt": "hello", "session_id": "api-test"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "response": "answer to hello",
        "session_id": "api-test",
        "usage": main_module.agent.last_usage,
    }


def test_query_request_id_is_returned_and_correlates_agent_events(caplog, monkeypatch):
    import logging

    monkeypatch.setattr(main_module, "agent", FakeAgent())
    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    logger.propagate = True
    request_id = "f31ea13d-8832-46bd-9be4-7f01ad529531"
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            response = TestClient(app).post(
                "/query",
                json={"prompt": "private prompt", "session_id": "trace-test"},
                headers={"X-Request-ID": request_id},
            )
    finally:
        logger.propagate = propagate

    assert response.headers["X-Request-ID"] == request_id
    correlated = [
        record for record in caplog.records
        if getattr(record, "fields", {}).get("request_id") == request_id
    ]
    assert {record.event for record in correlated} >= {
        "http.request.started",
        "agent.query.started",
        "agent.query.completed",
        "http.request.completed",
    }
    assert "private prompt" not in json.dumps([
        record.fields for record in correlated
    ])


def test_query_endpoint_invokes_planner_executor(monkeypatch):
    class PlanningAgent(FakeAgent):
        def __init__(self):
            super().__init__()
            self.planned_prompts = []

        def plan_and_execute(self, prompt, session_id="default"):
            self.planned_prompts.append((prompt, session_id))
            return SimpleNamespace(response="planned response")

    planned_agent = PlanningAgent()
    monkeypatch.setattr(main_module, "agent", planned_agent)

    response = TestClient(app).post(
        "/query",
        json={"prompt": "calculate 2 + 3", "session_id": "planned-test"},
    )

    assert response.status_code == 200
    assert response.json()["response"] == "planned response"
    assert planned_agent.planned_prompts == [("calculate 2 + 3", "planned-test")]


def test_multi_agent_query_endpoint_invokes_multi_agent_execution(monkeypatch):
    class MultiAgentExecution(FakeAgent):
        def __init__(self):
            super().__init__()
            self.multi_agent_calls = []

        def multi_agent_plan_and_execute(self, prompt, session_id="default"):
            self.multi_agent_calls.append((prompt, session_id))
            return SimpleNamespace(response="multi-agent response")

    multi_agent = MultiAgentExecution()
    monkeypatch.setattr(main_module, "agent", multi_agent)

    response = TestClient(app).post(
        "/query/multi-agent",
        json={"prompt": "coordinate these steps", "session_id": "multi-agent-test"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "response": "multi-agent response",
        "session_id": "multi-agent-test",
        "usage": multi_agent.last_usage,
    }
    assert multi_agent.multi_agent_calls == [("coordinate these steps", "multi-agent-test")]


def test_query_endpoint_runs_blocking_requests_in_parallel(monkeypatch):
    class ConcurrentAgent(FakeAgent):
        def new_request(self):
            return ConcurrentAgent()

        def run(self, prompt, session_id="default"):
            time.sleep(0.1)
            self.last_usage["model"] = prompt
            return f"answer to {prompt}"

    monkeypatch.setattr(main_module, "agent", ConcurrentAgent())

    async def send_queries():
        return await asyncio.gather(
            main_module.query(main_module.QueryRequest(prompt="first")),
            main_module.query(main_module.QueryRequest(prompt="second")),
        )

    started = time.perf_counter()
    responses = asyncio.run(send_queries())

    assert time.perf_counter() - started < 0.18
    assert [response["response"] for response in responses] == [
        "answer to first",
        "answer to second",
    ]
    assert [response["usage"]["model"] for response in responses] == ["first", "second"]


def test_query_endpoint_queues_long_running_prompt(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())
    main_module.task_queue.worker = lambda prompt, session_id: main_module.agent.run(
        prompt, session_id=session_id
    )

    response = TestClient(app).post(
        "/query",
        json={
            "prompt": "Process all files in the background and generate a full report",
            "session_id": "long-running-test",
        },
    )

    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    assert response.json()["execution_mode"] == "background"
    assert response.json()["session_id"] == "long-running-test"
    assert response.json()["task_id"]


def test_query_stream_endpoint_returns_sse_events(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())

    response = TestClient(app).post(
        "/query/stream",
        json={"prompt": "hello", "session_id": "api-stream-test"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events[0] == {"type": "status", "status": "started"}
    assert "中文" in response.text
    assert "\\u4e2d" not in response.text
    assert {"type": "chunk", "content": "streamed Chinese: 中文"} in events
    assert {"type": "chunk", "content": " answer"} in events
    assert events[-1]["type"] == "final"
    assert events[-1]["content"] == "streamed Chinese: 中文 answer"


def test_query_stream_endpoint_uses_planner_for_tool_steps(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())

    response = TestClient(app).post(
        "/query/stream",
        json={"prompt": "search the web for FastAPI", "session_id": "plan-stream-test"},
    )

    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert response.status_code == 200
    assert {"type": "status", "status": "executing_plan"} in events
    assert events[-1]["type"] == "final"
    assert events[-1]["content"] == "search results for: search the web for FastAPI (stub)"


def test_query_stream_endpoint_uses_planner_for_decomposed_steps(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())

    response = TestClient(app).post(
        "/query/stream",
        json={
            "prompt": "calculate 2 + 3 then search the web for FastAPI",
            "session_id": "multi-plan-stream-test",
        },
    )

    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    steps = [event for event in events if event.get("type") == "step"]
    assert [step["tool"] for step in steps] == ["calc", "search_web"]
    assert events[-1]["type"] == "final"
    assert events[-1]["content"] == (
        "calculated\n\nsearch results for: search the web for FastAPI (stub)"
    )


def test_query_stream_endpoint_queues_long_running_prompt(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())
    main_module.task_queue.worker = lambda prompt, session_id: main_module.agent.run(
        prompt, session_id=session_id
    )

    response = TestClient(app).post(
        "/query/stream",
        json={
            "prompt": "Process all files in the background and generate a full report",
            "session_id": "long-stream-test",
        },
    )

    events = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]

    assert response.status_code == 200
    assert events[0] == {"type": "status", "status": "started"}
    assert any(event.get("status") == "queued" for event in events)
    assert any(event.get("status") == "running" for event in events)
    assert events[-1]["type"] == "final"
    assert events[-1]["content"] == (
        "answer to Process all files in the background and generate a full report"
    )


def test_task_endpoints_process_batch_in_background(monkeypatch):
    monkeypatch.setattr(main_module, "agent", FakeAgent())
    main_module.task_queue.worker = lambda prompt, session_id: main_module.agent.run(
        prompt, session_id=session_id
    )
    client = TestClient(app)

    response = client.post(
        "/tasks",
        json={"prompts": ["first", "second"], "session_id": "batch-test"},
    )

    assert response.status_code == 202
    task_id = response.json()["task_id"]
    assert response.json()["status"] == "queued"

    for _ in range(20):
        status = client.get(f"/tasks/{task_id}")
        if status.json()["status"] == "completed":
            break

    assert status.status_code == 200
    assert status.json()["status"] == "completed"
    assert status.json()["completed"] == 2
    assert [item["response"] for item in status.json()["results"]] == [
        "answer to first",
        "answer to second",
    ]


def test_task_submission_rejects_empty_batch():
    response = TestClient(app).post("/tasks", json={"prompts": ["", "  "]})

    assert response.status_code == 422


def test_task_status_returns_not_found():
    response = TestClient(app).get("/tasks/does-not-exist")

    assert response.status_code == 404