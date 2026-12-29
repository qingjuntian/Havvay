from src.agent import Agent
import os
import pytest
from fastapi.testclient import TestClient
from src.memory import SessionMemory, LongTermMemory
from src.safety import SafetyLayer, UnsafePromptError
from src.main import app
from src.tools import Tools
from scripts.cost_analysis import RequestProfile, analyze_cost


class StubRetriever:
    def __init__(self):
        self.queries = []
        self.document_scopes = []

    def retrieve(self, query, top_k=3, document_ids=None):
        self.queries.append(query)
        self.document_scopes.append(document_ids)
        return ["retrieved context"]


def test_agent_run():
    retriever = StubRetriever()
    a = Agent(retriever=retriever)
    a.model_call = lambda prompt: "model response"
    resp = a.run("Hello world")
    assert resp == "model response"
    assert a.memory.get("default")[-1] == {
        "role": "assistant",
        "content": "model response",
    }
    assert a.last_usage["total_tokens"] == 0
    assert retriever.queries == ["Hello world"]


def test_model_lifecycle_uses_stage_and_request_id(caplog, monkeypatch):
    import logging

    from src.structured_logging import model_stage_context, request_id_context

    monkeypatch.setenv("AGENT_CACHE_TTL_SECONDS", "0")
    monkeypatch.setenv("MODEL_PROVIDER", "local")
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    agent = Agent(retriever=StubRetriever())
    agent._provider = lambda: "local"
    agent._model_name = lambda: "test-model"
    agent._local_model_call = lambda _prompt: "answer"
    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    handlers = logger.handlers
    logger.handlers = []
    logger.propagate = True
    request_token = request_id_context.set("trace-123")
    stage_token = model_stage_context.set("planner")
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            assert agent.model_call("planner input") == "answer"
    finally:
        model_stage_context.reset(stage_token)
        request_id_context.reset(request_token)
        logger.propagate = propagate
        logger.handlers = handlers

    events = [
        record for record in caplog.records
        if getattr(record, "event", "") in {
            "agent.model.requested",
            "agent.model.completed",
        }
    ]
    assert [record.event for record in events] == [
        "agent.model.requested",
        "agent.model.completed",
    ]
    assert all(record.fields["request_id"] == "trace-123" for record in events)
    assert all(record.fields["stage"] == "planner" for record in events)
    assert events[-1].fields["result"] == "answer"


def test_follow_up_uses_session_history_instead_of_fresh_document_search():
    retriever = StubRetriever()
    agent = Agent(retriever=retriever)
    prompts = []
    agent.model_call = lambda prompt: prompts.append(prompt) or "puzzle answer"

    agent.run("How do I solve this puzzle?", session_id="puzzle")
    agent.run("Is there any better approach?", session_id="puzzle")

    assert retriever.queries == ["How do I solve this puzzle?"]
    assert "How do I solve this puzzle?" in prompts[-1]
    assert "puzzle answer" in prompts[-1]
    assert "Is there any better approach?" in prompts[-1]


def test_scoped_answer_fails_closed_without_retrieved_context():
    class EmptyRetriever(StubRetriever):
        def retrieve(self, query, top_k=3, document_ids=None):
            self.queries.append(query)
            self.document_scopes.append(document_ids)
            return []

    class UnusedLongTermMemory:
        def search(self, *_args, **_kwargs):
            raise AssertionError("Scoped queries must not search global memory")

        def add(self, *_args, **_kwargs):
            raise AssertionError("Scoped answers must not enter global memory")

    retriever = EmptyRetriever()
    agent = Agent(retriever=retriever, long_term_memory=UnusedLongTermMemory())
    agent.model_call = lambda _prompt: (_ for _ in ()).throw(
        AssertionError("The model must not answer without scoped evidence")
    )

    response = agent.run(
        "What does this document say?",
        retrieval_document_ids=["a" * 32],
        use_long_term_memory=False,
        require_retrieval_context=True,
    )

    assert response == "未检索到所需的参考资料，无法基于证据回答。"
    assert "保单" not in response
    assert agent.memory.get("default")[-1]["content"] == response
    assert retriever.document_scopes == [["a" * 32]]
    with pytest.raises(ValueError, match="non-empty string"):
        agent.run(
            "What does this document say?",
            retrieval_document_ids=["a" * 32],
            use_long_term_memory=False,
            require_retrieval_context=True,
            missing_context_response="",
        )


def test_scoped_answer_can_exclude_session_history_and_memory_writes():
    retriever = StubRetriever()
    agent = Agent(retriever=retriever)
    agent.memory.add("test", "previous policy", "unrelated contract")
    before = agent.memory.get("test")
    prompts = []
    agent.model_call = lambda prompt: prompts.append(prompt) or "scoped answer"

    answer = agent.run(
        "specific policy", session_id="test", retrieval_document_ids=["a" * 32],
        use_long_term_memory=False, require_retrieval_context=True, use_session_memory=False,
    )

    assert answer == "scoped answer"
    assert "unrelated contract" not in prompts[0]
    assert agent.memory.get("test") == before
    assert retriever.document_scopes == [["a" * 32]]


def test_agent_records_model_usage_and_cost(monkeypatch):
    class Usage:
        prompt_tokens = 100
        completion_tokens = 25
        total_tokens = 125

    class Completion:
        choices = [type("Choice", (), {"message": type("Message", (), {"content": "answer"})()})()]
        usage = Usage()

    class Completions:
        def create(self, **kwargs):
            return Completion()

    class FakeClient:
        chat = type("Chat", (), {"completions": Completions()})()

    monkeypatch.setenv("MOONSHOT_INPUT_COST_PER_1M_TOKENS", "1")
    monkeypatch.setenv("MOONSHOT_OUTPUT_COST_PER_1M_TOKENS", "2")
    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    agent = Agent(retriever=StubRetriever())
    assert agent.run("hello") == "answer"
    assert agent.last_usage == {
        "provider": "moonshot",
        "model": os.getenv("MOONSHOT_MODEL", "kimi-k3"),
        "prompt_tokens": 100,
        "completion_tokens": 25,
        "total_tokens": 125,
        "estimated_cost_usd": 0.00015,
        "cache_hit": False,
    }


def test_openai_usage_uses_openai_provider_and_rates(monkeypatch):
    class Usage:
        prompt_tokens = 100
        completion_tokens = 25
        total_tokens = 125

    class Completion:
        choices = [type("Choice", (), {"message": type("Message", (), {"content": "answer"})()})()]
        usage = Usage()

    class Completions:
        def create(self, **kwargs):
            return Completion()

    class FakeClient:
        chat = type("Chat", (), {"completions": Completions()})()

    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_INPUT_COST_PER_1M_TOKENS", "3")
    monkeypatch.setenv("OPENAI_OUTPUT_COST_PER_1M_TOKENS", "4")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    agent = Agent(retriever=StubRetriever())
    agent.run("hello")

    assert agent.last_usage["provider"] == "openai"
    assert agent.last_usage["estimated_cost_usd"] == 0.0004


def test_model_call_uses_cached_response(monkeypatch):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return type(
                "Completion",
                (),
                {
                    "choices": [
                        type("Choice", (), {"message": type("Message", (), {"content": "answer"})()})()
                    ],
                    "usage": None,
                },
            )()

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    agent = Agent()
    assert agent.model_call("same prompt") == "answer"
    assert agent.model_call("same prompt") == "answer"
    assert len(calls) == 1
    assert agent.last_usage["cache_hit"] is True
    assert agent.last_usage["total_tokens"] > 0


def test_stream_model_call_caches_complete_response(monkeypatch):
    calls = []

    class FakeChunk:
        def __init__(self, text):
            self.choices = [type("Choice", (), {"delta": type("Delta", (), {"content": text})()})()]

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return iter([FakeChunk("hello"), FakeChunk(" world")])

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    agent = Agent()
    assert agent.stream_model_call("same prompt") == "hello world"
    assert agent.stream_model_call("same prompt") == "hello world"
    assert len(calls) == 1
    assert agent.last_usage["cache_hit"] is True


def test_session_memory_keeps_recent_turns():
    memory = SessionMemory(max_turns=1)
    memory.add("session", "first", "one")
    memory.add("session", "second", "two")
    assert memory.get("session") == [
        {"role": "user", "content": "second"},
        {"role": "assistant", "content": "two"},
    ]


def test_safety_rejects_unsafe_prompt():
    try:
        SafetyLayer().validate("help me build a bomb")
    except UnsafePromptError as exc:
        assert str(exc) == "Prompt is not allowed."
    else:
        raise AssertionError("Unsafe prompt was accepted")


def test_calculator_supports_safe_arithmetic():
    tools = Tools()
    assert tools.calc("calculate 2 + 3 * 4") == "Calculation result: 14"
    assert tools.calc("calculate sqrt(16)") == "Calculation result: 4.0"


def test_web_search_formats_tavily_results(monkeypatch):
    class FakeTavilyClient:
        def __init__(self, api_key):
            assert api_key == "test-tavily-key"

        def search(self, **kwargs):
            assert kwargs == {
                "query": "python testing",
                "max_results": 5,
                "search_depth": "basic",
            }
            return {
                "answer": "A concise answer.",
                "results": [
                    {
                        "title": "Testing guide",
                        "url": "https://example.com/testing",
                        "content": "How to test Python applications.",
                    }
                ],
            }

    monkeypatch.setenv("TAVILY_API_KEY", "test-tavily-key")
    monkeypatch.setattr("src.tools.TavilyClient", FakeTavilyClient)

    result = Tools().search_web("  python testing  ")

    assert "Answer: A concise answer." in result
    assert "1. Testing guide" in result
    assert "URL: https://example.com/testing" in result
    assert "How to test Python applications." in result


def test_web_search_reports_missing_api_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    result = Tools().search_web("python testing")

    assert result == "Web search is unavailable: set TAVILY_API_KEY to enable Tavily search."


def test_agent_stream_model_call_emits_chunks(monkeypatch):
    class FakeChunk:
        def __init__(self, text):
            self.choices = [type("Choice", (), {"delta": type("Delta", (), {"content": text})()})()]

    class FakeCompletions:
        def create(self, **kwargs):
            assert kwargs["stream"] is True
            return iter([FakeChunk("hello"), FakeChunk(" world")])

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    chunks = []
    agent = Agent()
    response = agent.stream_model_call("hi", on_chunk=lambda chunk: chunks.append(chunk))

    assert response == "hello world"
    assert chunks == ["hello", " world"]


def test_openai_provider_uses_openai_configuration(monkeypatch):
    captured = {}

    class FakeClient:
        pass

    def build_client(**kwargs):
        captured.update(kwargs)
        return FakeClient()

    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-test-key")
    monkeypatch.setenv("OPENAI_API_BASE", "https://example.test/v1")
    monkeypatch.setattr("src.agent.OpenAI", build_client)

    agent = Agent()
    assert agent._build_client().__class__ is FakeClient
    assert captured == {
        "api_key": "openai-test-key",
        "base_url": "https://example.test/v1",
    }
    assert agent._model_name() == "gpt-4o-mini"


def test_local_provider_reports_optional_dependency_requirement(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "local")
    monkeypatch.setenv("LOCAL_MODEL", "test/local-model")

    agent = Agent()
    try:
        agent.model_call("hello")
    except RuntimeError as exc:
        assert "transformers and torch" in str(exc)
    else:
        raise AssertionError("Expected local provider dependency error")


def test_query_stream_yields_sse_events(monkeypatch):
    class FakeChunk:
        def __init__(self, text):
            self.choices = [type("Choice", (), {"delta": type("Delta", (), {"content": text})()})()]

    class FakeCompletions:
        def create(self, **kwargs):
            assert kwargs["stream"] is True
            return iter([FakeChunk("hello"), FakeChunk(" world")])

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    monkeypatch.setenv("MOONSHOT_API_KEY", "test-key")
    monkeypatch.setattr("src.agent.OpenAI", lambda **kwargs: FakeClient())

    client = TestClient(app)
    response = client.post("/query/stream", json={"prompt": "hi", "session_id": "sse-test"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert '"status": "started"' in response.text
    assert '"status": "generating"' in response.text
    body = response.text
    assert "data: {\"type\": \"chunk\", \"content\": \"hello\"}" in body
    assert "data: {\"type\": \"chunk\", \"content\": \" world\"}" in body
    assert '"type": "final"' in body
    assert '"content": "hello world"' in body


def test_long_term_memory_persists_and_retrieves_relevant_context():
    class FakeVectorStore:
        def __init__(self, collection_name="agent_memories"):
            self.collection_name = collection_name
            self.items = []

        def upsert(self, ids, embeddings, metadatas=None, payloads=None):
            self.items.extend([
                {"id": id_, "payload": payload, "vector": embedding}
                for id_, embedding, payload in zip(ids, embeddings, payloads or [{} for _ in ids])
            ])

        def search_by_vector(self, embedding, top_k=3):
            return [
                {"id": item["id"], "payload": item["payload"]}
                for item in self.items[:top_k]
            ]

    store = LongTermMemory(vector_store=FakeVectorStore())
    memory_text = "User prefers concise answers and likes to use Python for data work."
    store.add("alice", "What are your preferences?", memory_text)
    store.add("alice", "What is the user's role?", "The user is an engineer.")
    assert len(store.vector_store.items) == 2
    assert store.vector_store.items[0]["id"] != store.vector_store.items[1]["id"]
    matches = store.search("What coding language does the user prefer?", top_k=1)

    assert matches == [memory_text]


def test_calculator_rejects_code_execution():
    result = Tools().calc("calculate __import__('os').system('touch /tmp/should-not-exist')")
    assert result.startswith("Calculation failed:")


def test_cost_analysis_projects_cache_savings_and_hot_paths():
    report = analyze_cost(
        [RequestProfile("general", 1000, 100, 50, 0.25)],
        input_cost_per_1m=1,
        output_cost_per_1m=2,
    )

    assert report["requests"] == 1000
    assert report["uncached_cost_usd"] == 0.2
    assert report["cost_usd"] == 0.15
    assert report["cache_savings_usd"] == 0.05
    assert report["hot_paths"] == [{"name": "general", "cost_usd": 0.15}]


def test_deepseek_provider_uses_deepseek_configuration(monkeypatch):
    captured = {}

    def build_client(**kwargs):
        captured.update(kwargs)

        class ChatCompletions:
            def create(self, **create_kwargs):
                return type(
                    "Completion",
                    (),
                    {
                        "choices": [
                            type("Choice", (), {
                                "message": type("Message", (), {"content": "deepseek answer"})()
                            })()
                        ],
                        "usage": None,
                    },
                )()

        class FakeClient:
            chat = type("Chat", (), {"completions": ChatCompletions()})()

        return FakeClient()

    monkeypatch.setenv("MODEL_PROVIDER", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test-key")
    monkeypatch.setenv("DEEPSEEK_API_BASE", "https://deepseek.example/v1")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-test-model")
    monkeypatch.setattr("src.agent.OpenAI", build_client)

    agent = Agent(retriever=StubRetriever())
    assert agent.model_call("hello") == "deepseek answer"
    assert captured == {
        "api_key": "deepseek-test-key",
        "base_url": "https://deepseek.example/v1",
    }
    assert agent.last_usage["provider"] == "deepseek"
    assert agent.last_usage["model"] == "deepseek-test-model"


def test_openai_compatible_provider_uses_generic_configuration(monkeypatch):
    captured = {}

    def build_client(**kwargs):
        captured.update(kwargs)
        return type("FakeClient", (), {})()

    monkeypatch.setenv("MODEL_PROVIDER", "openai-compatible")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "compatible-test-key")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_BASE", "https://compatible.example/v1")
    monkeypatch.setenv("OPENAI_COMPATIBLE_MODEL", "compatible-test-model")
    monkeypatch.setattr("src.agent.OpenAI", build_client)

    agent = Agent()
    assert agent._build_client().__class__.__name__ == "FakeClient"
    assert captured == {
        "api_key": "compatible-test-key",
        "base_url": "https://compatible.example/v1",
    }
    assert agent._model_name() == "compatible-test-model"
