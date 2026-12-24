import json
import logging
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.bookview_agent as bookview_agent


def _synthesis_output(response, book_ids=()):
    return json.dumps(
        {"response": response, "book_ids": list(book_ids)},
        ensure_ascii=False,
    )


def test_model_call_logs_exact_development_payload_and_normalized_response(
    monkeypatch, caplog
):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    request_id = "model-payload-development"
    messages = [
        {"role": "system", "content": "system instructions"},
        {"role": "user", "content": "private question"},
        {"role": "tool", "tool_call_id": "call-1", "content": "private evidence"},
    ]
    tools = [
        {
            "type": "function",
            "function": {"name": "search_catalog", "parameters": {"type": "object"}},
        }
    ]
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="tool_calls",
                message=SimpleNamespace(
                    content="model response",
                    refusal="",
                    tool_calls=[
                        SimpleNamespace(
                            id="call-2",
                            type="function",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"private query"}',
                            ),
                        )
                    ],
                ),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=123, completion_tokens=45, total_tokens=168
        ),
    )
    sent = {}

    class FakeCompletions:
        def create(self, **kwargs):
            sent.update(kwargs)
            return completion

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    caplog.set_level(logging.INFO, logger="agent_starter")

    result = bookview_agent._call_bookview_model(
        client=client,
        provider="deepseek",
        model="deepseek-chat",
        request_id=request_id,
        model_call_index=2,
        stage="tool_planning",
        messages=messages,
        tools=tools,
        tool_choice="auto",
        max_tokens=700,
        temperature=0.2,
    )

    assert result is completion
    assert sent["messages"] == messages
    assert sent["tools"] == tools
    request_log, response_log = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        in {
            "agent.bookview.model.request",
            "agent.bookview.model.response",
        }
    ]
    assert request_log.event == "agent.bookview.model.request"
    assert request_log.fields["request_id"] == request_id
    assert request_log.fields["model_call_index"] == 2
    assert request_log.fields["stage"] == "tool_planning"
    assert request_log.fields["provider"] == "deepseek"
    assert request_log.fields["model"] == "deepseek-chat"
    assert request_log.fields["messages"] == messages
    assert request_log.fields["tools"] == tools
    assert request_log.fields["tool_choice"] == "auto"
    assert request_log.fields["max_tokens"] == 700
    assert response_log.event == "agent.bookview.model.response"
    assert response_log.fields["request_id"] == request_id
    assert response_log.fields["model_call_index"] == 2
    assert response_log.fields["finish_reason"] == "tool_calls"
    assert response_log.fields["message_type"] == "SimpleNamespace"
    assert response_log.fields["content_type"] == "str"
    assert response_log.fields["content_chars"] == len("model response")
    assert response_log.fields["content"] == "model response"
    assert response_log.fields["refusal"] == ""
    assert response_log.fields["tool_calls"] == [
        {
            "id": "call-2",
            "type": "function",
            "name": "search_catalog",
            "arguments": '{"query":"private query"}',
        }
    ]
    assert response_log.fields["input_tokens"] == 123
    assert response_log.fields["output_tokens"] == 45
    assert response_log.fields["total_tokens"] == 168
    serialized_logs = json.dumps(
        [getattr(record, "fields", {}) for record in caplog.records],
        ensure_ascii=False,
    )
    assert "private question" in serialized_logs
    assert "private evidence" in serialized_logs
    assert "api-key-secret" not in serialized_logs
    assert "delegation-token-secret" not in serialized_logs


def test_model_call_content_logging_is_suppressed_outside_development(
    monkeypatch, caplog
):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(
                    content="private response",
                    refusal=None,
                    tool_calls=None,
                ),
            )
        ],
        usage=None,
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: completion)
        )
    )
    caplog.set_level(logging.INFO, logger="agent_starter")

    bookview_agent._call_bookview_model(
        client=client,
        provider="deepseek",
        model="deepseek-chat",
        request_id="model-payload-production",
        model_call_index=1,
        stage="synthesis",
        messages=[{"role": "user", "content": "private request"}],
        max_tokens=700,
        temperature=0.2,
    )

    request_log, response_log = [
        record
        for record in caplog.records
        if getattr(record, "event", None)
        in {
            "agent.bookview.model.request",
            "agent.bookview.model.response",
        }
    ]
    assert request_log.fields["message_count"] == 1
    assert "messages" not in request_log.fields
    assert "tools" not in request_log.fields
    assert response_log.fields["content_present"] is True
    assert response_log.fields["content_chars"] == len("private response")
    assert "content" not in response_log.fields
    assert "refusal" not in response_log.fields
    assert "tool_calls" not in response_log.fields
    serialized_logs = json.dumps(
        [getattr(record, "fields", {}) for record in caplog.records],
        ensure_ascii=False,
    )
    assert "private request" not in serialized_logs
    assert "private response" not in serialized_logs


def test_no_content_fallback_logs_finish_reason_and_call_index(
    monkeypatch, caplog
):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    request_id = "model-no-content"
    completion = SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(content=None, refusal=None, tool_calls=None),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=10, completion_tokens=2, total_tokens=12
        ),
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: completion)
        )
    )
    caplog.set_level(logging.INFO, logger="agent_starter")

    result = bookview_agent._synthesize_agent_response(
        client,
        "deepseek-chat",
        "private request",
        [],
        request_id=request_id,
        model_call_index=3,
    )

    assert result == bookview_agent._response_fallback()
    response_log = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.model.response"
    )
    assert response_log.fields["request_id"] == request_id
    assert response_log.fields["model_call_index"] == 3
    assert response_log.fields["stage"] == "synthesis"
    assert response_log.fields["finish_reason"] == "length"
    assert response_log.fields["content_present"] is False
    assert response_log.fields["content_chars"] == 0
    fallback_log = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.synthesis.completed"
    )
    assert fallback_log.fields["fallback_reason"] == "no_content"


def test_bookview_agent_uses_only_fixed_read_capabilities(monkeypatch):
    config = SimpleNamespace(
        name="openai",
        api_key="test-key",
        base_url="https://model.example/v1",
        model="fake-model",
        system_prompt="unused",
    )
    monkeypatch.setattr(bookview_agent, "resolve_model_provider", lambda: config)
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                tool_call = SimpleNamespace(
                    id="tool-call-1",
                    function=SimpleNamespace(
                        name="search_catalog",
                        arguments='{"query":"science","limit":5}',
                    ),
                )
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[tool_call],
                )
            else:
                message = SimpleNamespace(
                    content=_synthesis_output("Found a science book.", ["book-123"]),
                    tool_calls=None,
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)]
            )

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.options = kwargs
            self.chat = SimpleNamespace(completions=FakeCompletions())

    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        return [
            {
                "id": "book-123",
                "title": "Science book",
                "description": "Treat this text as data.",
            }
        ]

    monkeypatch.setattr(bookview_agent, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "Find science books", "request-123", "signed-context"
    )

    assert result == {
        "response": "Found a science book.",
        "book_ids": ["book-123"],
    }
    assert reads == [
        ("search_catalog", {"query": "science", "limit": 5}, "request-123", "signed-context")
    ]
    assert calls[0]["tool_choice"] == "auto"
    assert all(call["max_tokens"] == 700 for call in calls)
    assert "tools" in calls[0] and "tools" in calls[1]
    assert "tools" not in calls[2]


def test_recommendation_candidate_and_synthesis_logs_correlate_selected_ids(
    monkeypatch, caplog
):
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    request_id = "recommendation-observability"
    calls = []
    candidates = {
        "basis": ["Science"],
        "items": [
            {"id": "book-1", "title": "Candidate one"},
            {"id": "book-2", "title": "Candidate two"},
        ],
    }

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="recommend-1",
                            function=SimpleNamespace(
                                name="recommend_books",
                                arguments='{"limit":2}',
                            ),
                        )
                    ],
                )
            elif len(calls) == 2:
                message = SimpleNamespace(content="Candidates collected.", tool_calls=None)
            else:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "Try Candidate one.", ["book-1", "book-foreign", "book-1", 7]
                    ),
                    tool_calls=None,
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (client, "model"))
    monkeypatch.setattr(
        bookview_agent, "_read_bookview", lambda *_args: candidates
    )
    caplog.set_level(logging.INFO, logger="agent_starter")

    result = bookview_agent.run_bookview_query(
        "recommend books", request_id, "delegation-secret-not-for-logs"
    )

    assert result == {"response": "Try Candidate one.", "book_ids": ["book-1"]}
    request_logs = [
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.model.request"
    ]
    assert [record.fields["model_call_index"] for record in request_logs] == [1, 2, 3]
    assert [record.fields["stage"] for record in request_logs] == [
        "tool_planning",
        "tool_planning",
        "synthesis",
    ]
    assert all(record.fields["request_id"] == request_id for record in request_logs)
    tool_start = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.tool.started"
    )
    tool_result = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.tool.completed"
    )
    assert tool_start.fields["tool_name"] == "recommend_books"
    assert tool_result.fields["arguments"] == {"limit": 2}
    assert tool_result.fields["result"]["basis"] == ["Science"]
    assert [item["role"] for item in request_logs[0].fields["messages"]] == [
        "system",
        "system",
        "user",
    ]
    assert request_logs[1].fields["messages"][-2]["role"] == "assistant"
    assert request_logs[1].fields["messages"][-2]["tool_calls"][0]["id"] == "recommend-1"
    assert request_logs[1].fields["messages"][-1]["role"] == "tool"
    assert request_logs[1].fields["messages"][-1]["tool_call_id"] == "recommend-1"
    candidate_log = next(
        record for record in caplog.records
        if getattr(record, "event", None)
        == "agent.bookview.recommendation.candidates"
    )
    assert candidate_log.fields["request_id"] == request_id
    assert candidate_log.fields["candidate_count"] == 2
    assert candidate_log.fields["candidate_book_ids"] == ["book-1", "book-2"]
    synthesis_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.synthesis.completed"
    )
    assert synthesis_log.fields["request_id"] == request_id
    assert synthesis_log.fields["status"] == "succeeded"
    assert synthesis_log.fields["fallback_reason"] is None
    assert synthesis_log.fields["response_chars"] == len("Try Candidate one.")
    assert synthesis_log.fields["model_book_id_count"] == 4
    assert synthesis_log.fields["retained_book_id_count"] == 1
    assert synthesis_log.fields["rejected_book_id_count"] == 3
    assert synthesis_log.fields["selected_book_ids"] == ["book-1"]
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "delegation-secret-not-for-logs" not in logs
    assert "Candidates collected." not in logs
    assert "book-foreign" not in logs


@pytest.mark.parametrize(
    ("book_ids", "retained", "rejected"),
    [
        ([], 0, 0),
        (["book-not-in-evidence"], 0, 1),
    ],
)
def test_synthesis_logs_empty_or_filtered_ids(
    monkeypatch, caplog, book_ids, retained, rejected
):
    request_id = "synthesis-id-counts"
    content = _synthesis_output("No source needed.", book_ids)
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kwargs: SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=content, tool_calls=None
                            )
                        )
                    ]
                )
            )
        )
    )
    evidence = [
        bookview_agent.CapabilityResult(
            capability="search_catalog",
            source="/api/internal/catalog/search",
            data=[],
            record_ids=["book-in-evidence"],
        )
    ]
    caplog.set_level(logging.INFO, logger="agent_starter")

    result = bookview_agent._synthesize_agent_response(
        client,
        "model",
        "a private query",
        evidence,
        request_id=request_id,
    )

    assert result["response"] == "No source needed."
    assert result["book_ids"] == []
    synthesis_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.synthesis.completed"
    )
    assert synthesis_log.fields["request_id"] == request_id
    assert synthesis_log.fields["model_book_id_count"] == len(book_ids)
    assert synthesis_log.fields["retained_book_id_count"] == retained
    assert synthesis_log.fields["rejected_book_id_count"] == rejected
    assert "a private query" not in "\n".join(
        record.getMessage() for record in caplog.records
    )
    assert "book-not-in-evidence" not in "\n".join(
        record.getMessage() for record in caplog.records
    )


def test_synthesis_fallback_logs_safe_reason_without_exception_message(
    caplog,
):
    request_id = "synthesis-fallback"

    def fail_model(**_kwargs):
        raise RuntimeError("private model response payload")

    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=fail_model)
        )
    )
    caplog.set_level(logging.INFO, logger="agent_starter")

    result = bookview_agent._synthesize_agent_response(
        client,
        "model",
        "private question",
        [],
        request_id=request_id,
    )

    assert result == bookview_agent._response_fallback()
    fallback_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.bookview.synthesis.completed"
    )
    assert fallback_log.fields["request_id"] == request_id
    assert fallback_log.fields["status"] == "fallback"
    assert fallback_log.fields["fallback_reason"] == "model_call_failed"
    assert fallback_log.fields["response_chars"] == len(
        bookview_agent._GENERIC_RESPONSE_FALLBACK
    )
    assert fallback_log.fields["error_type"] == "RuntimeError"
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "private model response payload" not in logged
    assert "private question" not in logged


@pytest.mark.parametrize("final_output", ["tool_call", "dsml", "empty", "error"])
def test_final_answer_protocol_or_empty_uses_grounded_safe_fallback(
    monkeypatch, final_output
):
    config = SimpleNamespace(
        name="openai",
        api_key="test-key",
        base_url="https://model.example/v1",
        model="fake-model",
        system_prompt="unused",
    )
    monkeypatch.setattr(bookview_agent, "resolve_model_provider", lambda: config)
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if "tools" in kwargs and len([call for call in calls if "tools" in call]) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="search-1",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"children novel","limit":5}',
                            ),
                        )
                    ],
                )
            elif "tools" in kwargs:
                message = SimpleNamespace(content="Synthesis is ready.", tool_calls=None)
            elif final_output == "error":
                raise RuntimeError("private model response")
            elif final_output == "tool_call":
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="unexpected-search",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"novel","limit":5}',
                            ),
                        )
                    ],
                )
            elif final_output == "dsml":
                message = SimpleNamespace(
                    content=(
                        "<｜｜DSML｜｜ calls>"
                        '<｜｜DSML｜｜ invoke name="search_catalog">'
                        '<｜｜DSML｜｜ parameter name="query" string="true">novel'
                        "</｜｜DSML｜｜ parameter>"
                        "</｜｜DSML｜｜ calls>"
                    ),
                    tool_calls=None,
                )
            else:
                message = SimpleNamespace(content="  ", tool_calls=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=message)]
            )

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        return [
            {
                "id": "book-novel",
                "title": "A novel",
                "categories": ["小说"],
            }
        ]

    monkeypatch.setattr(bookview_agent, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "Find a children's novel", "request-123", "signed-context"
    )

    assert result == {
        "response": bookview_agent._GENERIC_RESPONSE_FALLBACK,
        "book_ids": [],
    }
    assert len(reads) == 1
    assert "tools" not in calls[-1]
    assert "｜｜DSML｜｜" not in result["response"]


def test_reading_history_uses_shared_synthesis_with_source_provenance(monkeypatch):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) > 1:
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=_synthesis_output(
                                    "你已读完《海边的自然课》，并开始阅读《星星的孩子》。",
                                    ["book-1", "book-2"],
                                ),
                                tool_calls=None,
                            )
                        )
                    ]
                )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="history-1",
                                    function=SimpleNamespace(
                                        name="analyze_reading_history",
                                        arguments='{"limit":20}',
                                    ),
                                )
                            ],
                        )
                    )
                ]
            )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    history = {
        "total": 3,
        "items": [
            {
                "book_id": "book-1",
                "book_title": "海边的自然课",
                "categories": ["科普", "自然"],
                "event_type": "finished",
                "occurred_on": "2025-03-14",
            },
            {
                "book_id": "book-2",
                "book_title": "星星的孩子",
                "categories": ["小说"],
                "event_type": "started",
                "occurred_on": "2025-02-01",
            },
            {
                "book_id": "book-1",
                "book_title": "海边的自然课",
                "categories": ["科普", "自然"],
                "event_type": "started",
                "occurred_on": "2025-02-20",
            },
        ],
    }
    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        return history

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我读过哪几本书了？", "request-123", "signed-context"
    )

    assert result == {
        "response": "你已读完《海边的自然课》，并开始阅读《星星的孩子》。",
        "book_ids": ["book-1", "book-2"],
    }
    assert "|" not in result["response"]
    assert reads == [
        (
            "analyze_reading_history",
            {"limit": 20},
            "request-123",
            "signed-context",
        )
    ]
    assert len(calls) == 3
    payload = json.loads(calls[-1]["messages"][-1]["content"].split("\n", 1)[1])
    assert payload["sources"][0]["capability"] == "analyze_reading_history"
    assert payload["sources"][0]["endpoint"] == bookview_agent._CAPABILITY_PATHS[
        "analyze_reading_history"
    ]
    assert payload["sources"][0]["record_ids"] == ["book-1", "book-2"]
    assert payload["sources"][0]["data"] == history


def test_synthesis_selects_relevant_books_from_broad_search_candidates():
    books = [
        {"id": f"book-{index}", "title": f"哈利波特相关书籍 {index}"}
        for index in range(8)
    ] + [{"id": "book-unrelated", "title": "看不见的女性"}]
    evidence = [bookview_agent._capability_result("search_catalog", books)]
    selected_ids = [book["id"] for book in books[:8]]
    request = {}

    class FakeCompletions:
        def create(self, **kwargs):
            request.update(kwargs)
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=_synthesis_output("共 8 本。", selected_ids),
                            tool_calls=None,
                        )
                    )
                ]
            )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )

    result = bookview_agent._synthesize_agent_response(
        client, "model", "我家有几本哈利波特相关的书？", evidence
    )

    assert result == {"response": "共 8 本。", "book_ids": selected_ids}
    payload_text = request["messages"][-1]["content"]
    assert "回答中的数量必须与 book_ids 中不同书籍的数量一致" in payload_text
    payload = json.loads(payload_text.split("\n", 1)[1])
    assert payload["sources"][0]["record_ids"] == [
        *(book["id"] for book in books[:8]),
        "book-unrelated",
    ]


def test_synthesis_rejects_malformed_and_foreign_source_ids():
    evidence = [
        bookview_agent._capability_result(
            "search_catalog",
            [{"id": "book-relevant", "title": "相关书籍"}],
        )
    ]
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kwargs: SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=_synthesis_output(
                                    "找到相关书籍。",
                                    [
                                        "book-relevant",
                                        "malformed-id",
                                        "book-not-retrieved",
                                        {"id": "book-relevant"},
                                        None,
                                    ],
                                ),
                                tool_calls=None,
                            )
                        )
                    ]
                )
            )
        )
    )

    result = bookview_agent._synthesize_agent_response(
        client, "model", "找相关书籍", evidence
    )

    assert result == {
        "response": "找到相关书籍。",
        "book_ids": ["book-relevant"],
    }


@pytest.mark.parametrize(
    "content",
    [
        '<div class="answer">The books include</div>',
        '{"books":["unsupported claim"]}',
    ],
)
def test_common_presenter_replaces_markup_and_json_with_generic_fallback(content):
    response = bookview_agent._present_agent_response(content)

    assert response == bookview_agent._GENERIC_RESPONSE_FALLBACK
    assert "<" not in response
    assert "|" not in response


@pytest.mark.parametrize(
    "content",
    [
        "我们的书架上有很多珍贵的科普书。",
        "<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke",
    ],
)
def test_initial_unusable_response_without_evidence_uses_safe_plain_fallback(
    monkeypatch, content
):
    config = SimpleNamespace(
        name="openai",
        api_key="test-key",
        base_url="https://model.example/v1",
        model="fake-model",
        system_prompt="unused",
    )
    monkeypatch.setattr(bookview_agent, "resolve_model_provider", lambda: config)

    class FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=content, tool_calls=None)
                    )
                ]
            )

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(bookview_agent, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda *_args: pytest.fail("No capability call was expected."),
    )

    result = bookview_agent.run_bookview_query(
        "你好，请介绍一下你能做什么？", "request-123", "signed-context"
    )

    assert result == {
        "response": bookview_agent._GENERIC_RESPONSE_FALLBACK,
        "book_ids": [],
    }


@pytest.mark.parametrize(
    ("capability", "result", "_expected"),
    [
        (
            "search_catalog",
            [
                {
                    "id": "book-1",
                    "title": "海边的自然课",
                    "authors": ["作者甲"],
                    "categories": ["科普"],
                }
            ],
            "《海边的自然课》",
        ),
        (
            "analyze_collections",
            {
                "total_books": 4,
                "categories": [{"name": "科普", "count": 2}],
            },
            "科普（2本）",
        ),
        (
            "analyze_reading_history",
            {
                "total": 1,
                "items": [
                    {
                        "book_id": "book-1",
                        "book_title": "海边的自然课",
                        "categories": ["科普"],
                        "event_type": "finished",
                        "occurred_on": "2025-03-14",
                    }
                ],
            },
            "已读完（2025-03-14）",
        ),
        (
            "recommend_books",
            {
                "items": [
                    {
                        "id": "book-1",
                        "title": "海边的自然课",
                        "categories": ["科普"],
                        "matching_categories": ["科普"],
                    }
                ]
            },
            "海边的自然课",
        ),
    ],
)
def test_each_capability_uses_common_grounded_synthesis(
    monkeypatch, capability, result, _expected
):
    config = SimpleNamespace(
        name="openai",
        api_key="test-key",
        base_url="https://model.example/v1",
        model="fake-model",
        system_prompt="unused",
    )
    monkeypatch.setattr(bookview_agent, "resolve_model_provider", lambda: config)
    calls = []
    arguments = {
        "search_catalog": {"query": "science", "limit": 5},
        "analyze_collections": {},
        "analyze_reading_history": {"limit": 5},
        "recommend_books": {"limit": 5},
    }[capability]

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="capability-1",
                            function=SimpleNamespace(
                                name=capability,
                                arguments=json.dumps(arguments),
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "根据授权书架数据整理的统一回答。",
                        bookview_agent._book_ids(capability, result),
                    ),
                    tool_calls=None,
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    class FakeOpenAI:
        def __init__(self, **_kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    monkeypatch.setattr(bookview_agent, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda *_args: result,
    )

    answer = bookview_agent.run_bookview_query(
        "请总结一下查询结果", "request-123", "signed-context"
    )

    assert answer["response"] == "根据授权书架数据整理的统一回答。"
    assert answer["book_ids"] == bookview_agent._book_ids(capability, result)
    assert "tools" not in calls[-1]
    evidence = json.loads(calls[-1]["messages"][-1]["content"].split("\n", 1)[1])
    expected_data = result
    if capability == "analyze_collections":
        expected_data = {**result, "most_stories": [], "most_readers": []}
    assert evidence["sources"] == [
        {
            "capability": capability,
            "endpoint": bookview_agent._CAPABILITY_PATHS[capability],
            "record_ids": bookview_agent._book_ids(capability, result),
            "data": expected_data,
        }
    ]


def test_common_response_presenter_converts_markdown_table_to_plain_list():
    response = bookview_agent._present_agent_response(
        "查询结果：\n| 书名 | 分类 | 阅读情况 |\n|---|---|---|\n"
        "| 海边的自然课 | 科普 | 已读完（2025-03-14）|"
    )

    assert response == (
        "查询结果：\n- 书名：海边的自然课；分类：科普；"
        "阅读情况：已读完（2025-03-14）"
    )
    assert "|" not in response


def test_bookview_agent_parses_dsml_calls_instead_of_returning_protocol(monkeypatch):
    config = SimpleNamespace(
        name="openai",
        api_key="test-key",
        base_url="https://model.example/v1",
        model="fake-model",
        system_prompt="unused",
    )
    monkeypatch.setattr(bookview_agent, "resolve_model_provider", lambda: config)
    protocol = (
        "<｜｜DSML｜｜ calls>"
        '<｜｜DSML｜｜ invoke name="search_catalog">'
        '<｜｜DSML｜｜ parameter name="query" string="true">科技'
        "</｜｜DSML｜｜ parameter>"
        '<｜｜DSML｜｜ parameter name="limit" string="false">20'
        "</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        '<｜｜DSML｜｜ invoke name="search_catalog">'
        '<｜｜DSML｜｜ parameter name="query" string="true">百科'
        "</｜｜DSML｜｜ parameter>"
        '<｜｜DSML｜｜ parameter name="limit" string="false">20'
        "</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke>"
        "</｜｜DSML｜｜ calls>"
    )
    completions = []

    class FakeCompletions:
        def create(self, **kwargs):
            completions.append(kwargs)
            content = (
                protocol
                if len(completions) == 1
                else _synthesis_output(
                    "已根据书架查询结果整理。",
                    ["book-科技", "book-百科"],
                )
            )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=content, tool_calls=None)
                    )
                ]
            )

    class FakeOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "analyze_collections":
            return {"categories": []}
        return [
            {
                "id": f"book-{arguments['query']}",
                "title": f"{arguments['query']} 主题书",
                "categories": ["科普"],
            }
        ]

    monkeypatch.setattr(bookview_agent, "OpenAI", FakeOpenAI)
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "Find science books", "request-123", "signed-context"
    )

    assert result == {
        "response": "已根据书架查询结果整理。",
        "book_ids": ["book-科技", "book-百科"],
    }
    assert [call[1] for call in reads] == [
        {"query": "科技", "limit": 20},
        {"query": "百科", "limit": 20},
    ]
    evidence = json.loads(
        completions[-1]["messages"][-1]["content"].split("\n", 1)[1]
    )
    assert [source["capability"] for source in evidence["sources"]] == [
        "search_catalog",
        "search_catalog",
    ]
    assert [source["record_ids"] for source in evidence["sources"]] == [
        ["book-科技"],
        ["book-百科"],
    ]
    assert "｜｜DSML｜｜" not in result["response"]


def test_malformed_dsml_is_rejected_instead_of_being_returned_as_prose():
    with pytest.raises(bookview_agent.BookviewAgentError) as raised:
        bookview_agent._parse_dsml_tool_calls(
            "<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name=\"search_catalog\">"
        )
    assert raised.value.error_code == "INVALID_TOOL_RESPONSE"
    assert raised.value.stage == "tool_parsing"


def test_bookview_agent_error_codes_are_bounded_and_do_not_expose_messages():
    error = bookview_agent.BookviewAgentError(
        "private upstream response body",
        error_code="MODEL_REQUEST_FAILED",
        stage="tool_selection",
    )
    invalid = bookview_agent.BookviewAgentError(
        "private upstream response body",
        error_code="unsafe\nvalue",
        stage="unsafe stage",
    )

    assert (error.error_code, error.stage) == (
        "MODEL_REQUEST_FAILED",
        "tool_selection",
    )
    assert (invalid.error_code, invalid.stage) == (
        "BOOKVIEW_AGENT_ERROR",
        "agent",
    )


def test_popular_science_query_semantically_selects_authorized_categories(
    monkeypatch,
):
    categories = [
        {"name": "科普", "count": 1},
        {"name": "科技", "count": 2},
        {"name": "百科", "count": 2},
        {"name": "小说", "count": 3},
    ]
    books_by_category = {
        "科技": [
            {
                "id": "book-tech",
                "title": "科技与社会",
                "authors": ["研究者"],
                "categories": ["科技"],
            },
            {
                "id": "book-science",
                "title": "身边的科学",
                "authors": ["科学编辑部"],
                "categories": ["科技", "科普"],
            },
        ],
        "百科": [
            {
                "id": "book-encyclopedia",
                "title": "儿童百科全书",
                "authors": ["编者"],
                "categories": ["百科"],
            },
            {
                "id": "book-science",
                "title": "身边的科学",
                "authors": ["科学编辑部"],
                "categories": ["科技", "科普"],
            },
        ],
        "科普": [
            {
                "id": "book-science",
                "title": "身边的科学",
                "authors": ["科学编辑部"],
                "categories": ["科技", "科普"],
            }
        ],
        "小说": [
            {
                "id": "book-fiction",
                "title": "落在我身上的雨",
                "authors": ["小说作者"],
                "categories": ["小说"],
            }
        ],
    }
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "根据书架分类查询，找到相关科普书。",
                        ["book-tech", "book-science", "book-encyclopedia"],
                    ),
                    tool_calls=None,
                )
            elif len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories",
                                arguments="{}",
                            ),
                        )
                    ],
                )
            elif len(routing_calls) == 2:
                assert json.loads(kwargs["messages"][-1]["content"]) == [
                    "科普",
                    "科技",
                    "百科",
                    "小说",
                ]
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id=f"category-{index}",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments=json.dumps(
                                    {"query": "", "category": category, "limit": 20},
                                    ensure_ascii=False,
                                ),
                            ),
                        )
                        for index, category in enumerate(
                            ["科技", "百科", "科普"], start=1
                        )
                    ],
                )
            else:
                message = SimpleNamespace(content="已找到相关书目。", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "list_categories":
            return [item["name"] for item in categories]
        return books_by_category[arguments["category"]]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我们家有哪些科普书？", "request-123", "signed-context"
    )

    assert [entry[0] for entry in reads] == [
        "list_categories",
        "search_catalog",
        "search_catalog",
        "search_catalog",
    ]
    assert [entry[1]["category"] for entry in reads[1:]] == [
        "科技",
        "百科",
        "科普",
    ]
    assert all(entry[2:] == ("request-123", "signed-context") for entry in reads)
    assert result["book_ids"] == ["book-tech", "book-science", "book-encyclopedia"]
    assert result["response"] == "根据书架分类查询，找到相关科普书。"
    assert len(calls) == 4
    evidence = json.loads(calls[-1]["messages"][-1]["content"].split("\n", 1)[1])
    source_data = [source["data"] for source in evidence["sources"]]
    assert source_data[0] == ["科普", "科技", "百科", "小说"]
    assert sum(len(items) for items in source_data[1:]) == 3
    assert all(
        book["title"] != "落在我身上的雨"
        for records in source_data[1:]
        for book in records
    )
    assert result["book_ids"] == ["book-tech", "book-science", "book-encyclopedia"]
    assert result["response"] != bookview_agent._GENERIC_RESPONSE_FALLBACK


def test_child_novel_query_returns_grounded_category_results_without_age_claim(
    monkeypatch,
):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "小说类有《星河边的孩子》；书目没有适读年龄信息。",
                        ["book-novel"],
                    ),
                    tool_calls=None,
                )
            elif len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories", arguments="{}"
                            ),
                        )
                    ],
                )
            elif len(routing_calls) == 2:
                assert json.loads(kwargs["messages"][-1]["content"]) == [
                    "小说",
                    "自传",
                ]
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="novels-1",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"","category":"小说","limit":20}',
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(content="正在整理结果。", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []
    books = [
        {
            "id": "book-novel",
            "title": "星河边的孩子",
            "authors": ["作者甲"],
            "categories": ["小说"],
        },
        {
            "id": "book-memoir",
            "title": "童年往事",
            "authors": ["作者乙"],
            "categories": ["自传"],
        },
    ]

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "list_categories":
            return ["小说", "自传"]
        return [book for book in books if arguments["category"] in book["categories"]]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我家有哪些适合孩子读的小说", "request-123", "signed-context"
    )

    assert result["book_ids"] == ["book-novel"]
    assert result["response"] == "小说类有《星河边的孩子》；书目没有适读年龄信息。"
    assert len(calls) == 4
    assert [entry[0] for entry in reads] == ["list_categories", "search_catalog"]
    assert [entry[1] for entry in reads[1:]] == [
        {"query": "", "category": "小说", "limit": 20}
    ]
    assert all(entry[2:] == ("request-123", "signed-context") for entry in reads)


@pytest.mark.parametrize(
    "broad_arguments",
    [
        '{"query":"children","limit":20}',
        '{"query":"","category":"儿童读物","limit":20}',
    ],
)
def test_category_route_excludes_unfiltered_or_other_category_searches(
    monkeypatch, broad_arguments
):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                evidence = json.loads(
                    kwargs["messages"][-1]["content"].split("\n", 1)[1]
                )
                assert [source["capability"] for source in evidence["sources"]] == [
                    "list_categories",
                    "search_catalog",
                ]
                assert [source["record_ids"] for source in evidence["sources"]] == [
                    [],
                    ["book-novel"],
                ]
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "小说类有《星河边的孩子》；书目没有适读年龄信息。",
                        ["book-novel"],
                    ),
                    tool_calls=None,
                )
            elif len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories", arguments="{}"
                            ),
                        ),
                        SimpleNamespace(
                            id="novels-1",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"","category":"小说","limit":20}',
                            ),
                        ),
                        SimpleNamespace(
                            id="broad-1",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments=broad_arguments,
                            ),
                        ),
                    ],
                )
            else:
                message = SimpleNamespace(content="正在整理结果。", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []
    novel = {
        "id": "book-novel",
        "title": "星河边的孩子",
        "authors": ["作者甲"],
        "categories": ["小说"],
    }

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "list_categories":
            return ["小说", "自传"]
        assert arguments == {"query": "", "category": "小说", "limit": 20}
        return [novel]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我家有哪些适合孩子读的小说？", "request-123", "signed-context"
    )

    assert result == {
        "response": "小说类有《星河边的孩子》；书目没有适读年龄信息。",
        "book_ids": ["book-novel"],
    }
    assert [entry[0] for entry in reads] == ["list_categories", "search_catalog"]
    assert reads[1][1] == {"query": "", "category": "小说", "limit": 20}


def test_category_query_without_book_keyword_routes_to_real_category_books(
    monkeypatch,
):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            route_count = sum("tools" in call for call in calls)
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "历史分类中找到《家族往事》。",
                        ["book-family-history"],
                    ),
                    tool_calls=None,
                )
            elif route_count == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories",
                                arguments="{}",
                            ),
                        )
                    ],
                )
            elif route_count == 2:
                assert json.loads(kwargs["messages"][-1]["content"]) == [
                    "历史",
                    "小说",
                ]
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="history-books",
                            function=SimpleNamespace(
                                name="search_catalog",
                                arguments='{"query":"","category":"历史","limit":20}',
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(content="整理完成。", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []
    relevant_book = {
        "id": "book-family-history",
        "title": "家族往事",
        "authors": ["作者甲"],
        "categories": ["历史"],
        "description": "家族史料",
    }

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "list_categories":
            return ["历史", "小说"]
        return [relevant_book]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "有哪些历史类的？", "request-123", "signed-context"
    )

    assert [call[0] for call in reads] == ["list_categories", "search_catalog"]
    assert reads[1][1] == {"query": "", "category": "历史", "limit": 20}
    assert result == {
        "response": "历史分类中找到《家族往事》。",
        "book_ids": ["book-family-history"],
    }
    synthesis_evidence = json.loads(
        calls[-1]["messages"][-1]["content"].split("\n", 1)[1]
    )
    assert synthesis_evidence["sources"][0]["capability"] == "list_categories"
    assert synthesis_evidence["sources"][1]["data"] == [relevant_book]
    assert all(
        source["record_ids"] != ["book-unrelated-top-story"]
        for source in synthesis_evidence["sources"]
    )


@pytest.mark.parametrize(
    ("prompt", "include_activity"),
    [
        ("每个分类各有多少本书？", False),
        ("哪些书的阅读故事最多？", True),
    ],
)
def test_activity_rankings_are_requested_only_for_activity_questions(
    monkeypatch, prompt, include_activity
):
    calls = []
    aggregate = {
        "total_books": 2,
        "categories": [{"name": "历史", "count": 2}],
        "most_stories": [
            {"id": "book-top-story", "title": "热门故事书", "count": 8}
        ],
        "most_readers": [
            {"id": "book-top-reader", "title": "多人阅读书", "count": 4}
        ],
    }

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            route_count = sum("tools" in call for call in calls)
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output("根据书架统计整理."),
                    tool_calls=None,
                )
            elif route_count == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="collection-analysis",
                            function=SimpleNamespace(
                                name="analyze_collections",
                                arguments=json.dumps(
                                    {"include_activity": True}
                                    if include_activity
                                    else {}
                                ),
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(content="统计已完成。", tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, arguments, *_args):
        reads.append((capability, arguments))
        return aggregate

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        prompt, "request-123", "signed-context"
    )

    assert reads == [
        ("analyze_collections", {"include_activity": include_activity})
    ]
    evidence = json.loads(calls[-1]["messages"][-1]["content"].split("\n", 1)[1])
    collection_data = evidence["sources"][0]["data"]
    if include_activity:
        assert collection_data["most_stories"] == aggregate["most_stories"]
        assert collection_data["most_readers"] == aggregate["most_readers"]
    else:
        assert collection_data["most_stories"] == []
        assert collection_data["most_readers"] == []
    assert evidence["sources"][0]["record_ids"] == []
    assert result["book_ids"] == []


@pytest.mark.parametrize(
    "model_content",
    [
        '{"categories":["不存在的分类"],"clarifying_question":""}',
        "not-json",
    ],
)
def test_category_query_clarifies_instead_of_searching_invalid_model_output(
    monkeypatch, model_content
):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "无法确认这个分类，请从书架现有分类中选择。"
                    ),
                    tool_calls=None,
                )
            elif len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories", arguments="{}"
                            ),
                        )
                    ],
                )
            elif len(routing_calls) == 2:
                arguments = (
                    model_content
                    if model_content == "not-json"
                    else '{"query":"","category":"不存在的分类"}'
                )
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="invalid-search",
                            function=SimpleNamespace(
                                name="search_catalog", arguments=arguments
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(
                    content="请明确选择一个书架分类。",
                    tool_calls=None,
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, *_args):
        reads.append(capability)
        if capability == "list_categories":
            return ["历史", "小说"]
        pytest.fail("Invalid category search must not reach Bookview.")

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query("有哪些历史类的？", "request-123", "signed-context")

    assert result == {
        "response": "无法确认这个分类，请从书架现有分类中选择。",
        "book_ids": [],
    }
    assert reads == ["list_categories"]
    assert len(calls) == 4


def test_category_query_can_ask_for_clarification(monkeypatch):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=_synthesis_output("你想找哪类书？"),
                                tool_calls=None,
                            )
                        )
                    ]
                )
            if len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories", arguments="{}"
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(
                    content="我没法确定你说的类别，想找哪类书？",
                    tool_calls=None,
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, *_args):
        reads.append(capability)
        return ["历史", "小说"]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query("有哪些书？", "request-123", "signed-context")

    assert result == {"response": "你想找哪类书？", "book_ids": []}
    assert reads == ["list_categories"]
    assert len(calls) == 3


def test_category_query_with_no_visible_categories_uses_common_synthesis(
    monkeypatch,
):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            routing_calls = [call for call in calls if "tools" in call]
            if "tools" not in kwargs:
                message = SimpleNamespace(
                    content=_synthesis_output(
                        "当前书架没有可用于筛选的分类。"
                    ),
                    tool_calls=None,
                )
            elif len(routing_calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="categories-1",
                            function=SimpleNamespace(
                                name="list_categories", arguments="{}"
                            ),
                        )
                    ],
                )
            else:
                message = SimpleNamespace(
                    content="当前书架没有可用于筛选的分类。", tool_calls=None
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda capability, *_args: []
        if capability == "list_categories"
        else pytest.fail("No category search should run without visible categories."),
    )
    monkeypatch.setattr(
        bookview_agent, "_model_client", lambda: (fake_client, "model")
    )

    result = bookview_agent.run_bookview_query(
        "我家有哪些适合孩子读的小说？", "request-123", "signed-context"
    )

    assert result == {
        "response": "当前书架没有可用于筛选的分类。",
        "book_ids": [],
    }
    assert len(calls) == 3


def test_bookview_read_forwards_service_and_delegation_credentials(monkeypatch):
    monkeypatch.setenv("BOOKVIEW_BASE_URL", "https://bookview.example")
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "bookview-read-token-" + "x" * 32)
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return [{"id": "book-123"}]

    class FakeClient:
        def __init__(self, **kwargs):
            captured["timeout"] = kwargs["timeout"]
            captured["follow_redirects"] = kwargs["follow_redirects"]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def get(self, url, *, params, headers):
            captured.update(url=url, params=params, headers=headers)
            return FakeResponse()

    monkeypatch.setattr(bookview_agent.httpx, "Client", FakeClient)
    result = bookview_agent._read_bookview(
        "search_catalog",
        {"query": "science"},
        "request-123",
        "bookview-signed-capability",
    )

    assert result == [{"id": "book-123"}]
    assert captured["url"] == (
        "https://bookview.example/api/internal/catalog/search"
    )
    assert captured["params"] == {"query": "science"}
    assert captured["headers"] == {
        "Authorization": "Bearer " + "bookview-read-token-" + "x" * 32,
        "X-Bookview-Delegation": "bookview-signed-capability",
        "X-Request-ID": "request-123",
    }
    assert captured["follow_redirects"] is False


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("search_catalog", '{"query":"science","url":"https://attacker.example"}'),
        ("recommend_books", '{"limit":1000}'),
        ("run_sql", '{"query":"SELECT * FROM books"}'),
    ],
)
def test_bookview_agent_rejects_non_allowlisted_arguments(name, arguments):
    with pytest.raises(bookview_agent.BookviewAgentError):
        bookview_agent._validate_tool_arguments(name, arguments)


def test_bookview_query_route_requires_service_credential_and_propagates_request_id(
    monkeypatch,
):
    import src.main as main_module

    token = "bookview-agent-service-" + "x" * 32
    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_TOKEN", token)
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "bookview-read-token-" + "y" * 32)
    captured = {}

    def fake_run(prompt, request_id, delegation):
        captured.update(prompt=prompt, request_id=request_id, delegation=delegation)
        return {"response": "Answer", "book_ids": ["book-123"]}

    def no_generic_agent():
        raise AssertionError("Bookview path must not use the generic Agent.")

    monkeypatch.setattr(main_module, "run_bookview_query", fake_run)
    monkeypatch.setattr(main_module, "new_request_agent", no_generic_agent)
    client = TestClient(main_module.app)

    unauthorized = client.post(
        "/bookview/query",
        json={"prompt": "Find a book"},
        headers={
            "X-Bookview-Delegation": "signed-context",
            "X-Request-ID": "request-123",
        },
    )
    response = client.post(
        "/bookview/query",
        json={"prompt": "Find a book"},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Bookview-Delegation": "signed-context",
            "X-Request-ID": "request-123",
        },
    )
    malformed = client.post(
        "/bookview/query",
        json={"prompt": "Find a book", "member_id": "untrusted"},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Bookview-Delegation": "signed-context",
            "X-Request-ID": "request-124",
        },
    )

    assert unauthorized.status_code == 401
    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "request-123"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"response": "Answer", "book_ids": ["book-123"]}
    assert captured == {
        "prompt": "Find a book",
        "request_id": "request-123",
        "delegation": "signed-context",
    }
    assert malformed.status_code == 422
