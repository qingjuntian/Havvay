import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.bookview_agent as bookview_agent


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
                    content="Found a science book.",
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
    assert calls[0]["max_tokens"] == calls[1]["max_tokens"] == 700
    assert "tools" not in calls[1]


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
            content = protocol if len(completions) == 1 else "已根据书架查询结果整理。"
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
    assert len(completions[1]["messages"][-3]["tool_calls"]) == 2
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
            prompt_data = json.loads(kwargs["messages"][1]["content"])
            assert prompt_data["question"] == "我们家有哪些科普书？"
            assert prompt_data["available_categories"] == [
                "科普",
                "科技",
                "百科",
                "小说",
            ]
            assert "response_format" not in kwargs
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {
                                    "categories": ["科技", "百科", "科普"],
                                    "clarifying_question": "",
                                },
                                ensure_ascii=False,
                            )
                        )
                    )
                ]
            )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, arguments, request_id, delegation):
        reads.append((capability, arguments, request_id, delegation))
        if capability == "analyze_collections":
            return {"categories": categories}
        return books_by_category[arguments["category"]]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我们家有哪些科普书？", "request-123", "signed-context"
    )

    assert [entry[1]["category"] for entry in reads[1:]] == [
        "科技",
        "百科",
        "科普",
    ]
    assert all(entry[2:] == ("request-123", "signed-context") for entry in reads)
    assert result["book_ids"] == ["book-tech", "book-science", "book-encyclopedia"]
    assert "我将你的描述理解为书架中的这些相关分类：科技、百科、科普。" in result[
        "response"
    ]
    assert "\n科技\n" in result["response"]
    assert "\n百科\n" in result["response"]
    assert result["response"].count("《身边的科学》") == 1
    assert "分类：科技、科普" in result["response"]
    assert "落在我身上的雨" not in result["response"]
    assert "小说" not in result["response"]
    assert len(calls) == 1


def test_child_novel_query_returns_grounded_category_results_without_age_claim(
    monkeypatch,
):
    class FakeCompletions:
        def create(self, **kwargs):
            prompt_data = json.loads(kwargs["messages"][1]["content"])
            assert prompt_data["question"] == "我家有哪些适合孩子读的小说"
            assert prompt_data["available_categories"] == ["小说", "自传"]
            assert "response_format" not in kwargs
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content='{"categories":["小说"],"clarifying_question":""}'
                        )
                    )
                ]
            )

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
        if capability == "analyze_collections":
            return {
                "categories": [
                    {"name": "小说", "count": 1},
                    {"name": "自传", "count": 1},
                ]
            }
        return [book for book in books if arguments["category"] in book["categories"]]

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我家有哪些适合孩子读的小说", "request-123", "signed-context"
    )

    assert result["book_ids"] == ["book-novel"]
    assert "小说" in result["response"]
    assert "星河边的孩子" in result["response"]
    assert "书目未提供适读年龄信息，因此我不能确认这些书是否适合孩子阅读。" in result[
        "response"
    ]
    assert "童年往事" not in result["response"]
    assert [entry[1] for entry in reads[1:]] == [
        {"query": "", "category": "小说", "limit": 20}
    ]
    assert all(entry[2:] == ("request-123", "signed-context") for entry in reads)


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
    class FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=model_content)
                    )
                ]
            )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, *_args):
        reads.append(capability)
        return {"categories": [{"name": "科技", "count": 1}]}

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我们家有哪些科普书？", "request-123", "signed-context"
    )

    assert result == {
        "response": "我没能把你的描述对应到书架现有分类。你想找哪类书？",
        "book_ids": [],
    }
    assert reads == ["analyze_collections"]


def test_category_query_can_ask_for_clarification(monkeypatch):
    class FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {
                                    "categories": [],
                                    "clarifying_question": "你想找哪类书？",
                                },
                                ensure_ascii=False,
                            )
                        )
                    )
                ]
            )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    reads = []

    def fake_read(capability, *_args):
        reads.append(capability)
        return {"categories": [{"name": "科技", "count": 1}]}

    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (fake_client, "model"))
    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)

    result = bookview_agent.run_bookview_query(
        "我们家有哪些书？", "request-123", "signed-context"
    )

    assert result == {"response": "你想找哪类书？", "book_ids": []}
    assert reads == ["analyze_collections"]


def test_category_query_with_no_visible_categories_returns_readable_empty_result(
    monkeypatch,
):
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda capability, *_args: {"categories": []}
        if capability == "analyze_collections"
        else pytest.fail("No category search should run without visible categories."),
    )
    monkeypatch.setattr(
        bookview_agent,
        "_model_client",
        lambda: pytest.fail("No model call should run without visible categories."),
    )

    result = bookview_agent.run_bookview_query(
        "我家有哪些适合孩子读的小说？", "request-123", "signed-context"
    )

    assert result == {
        "response": "当前书架没有可用于筛选的分类。",
        "book_ids": [],
    }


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
