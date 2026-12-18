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
        "我们家有哪些书？", "request-123", "signed-context"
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
    with pytest.raises(bookview_agent.BookviewAgentError):
        bookview_agent._parse_dsml_tool_calls(
            "<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name=\"search_catalog\">"
        )


def test_popular_science_query_uses_exact_category_and_excludes_false_positives(
    monkeypatch,
):
    records = [
        {
            "id": "book-science",
            "title": "身边的科学",
            "authors": ["科学编辑部"],
            "categories": ["科普"],
        },
        {
            "id": "book-tech",
            "title": "科技与社会",
            "authors": ["研究者"],
            "categories": ["科技"],
        },
        {
            "id": "book-encyclopedia",
            "title": "百科全书",
            "authors": ["编者"],
            "categories": ["工具"],
        },
        {
            "id": "book-icu",
            "title": "命悬一线：ICU生死录",
            "authors": ["薄世宁"],
            "categories": ["自传"],
        },
    ]
    captured = {}

    def fake_read(capability, arguments, request_id, delegation):
        captured.update(
            capability=capability,
            arguments=arguments,
            request_id=request_id,
            delegation=delegation,
        )
        return records

    monkeypatch.setattr(bookview_agent, "_read_bookview", fake_read)
    monkeypatch.setattr(
        bookview_agent,
        "_model_client",
        lambda: pytest.fail("Explicit category listings should not rely on model search."),
    )

    result = bookview_agent.run_bookview_query(
        "我们家有哪些科普书？", "request-123", "signed-context"
    )

    assert captured == {
        "capability": "search_catalog",
        "arguments": {"query": "", "category": "科普", "limit": 20},
        "request_id": "request-123",
        "delegation": "signed-context",
    }
    assert result == {
        "response": "我们家有以下 1 本分类为“科普”的书：\n1. 《身边的科学》（科学编辑部）",
        "book_ids": ["book-science"],
    }
    assert "科技与社会" not in result["response"]
    assert "百科全书" not in result["response"]
    assert "ICU" not in result["response"]


def test_popular_science_query_reports_no_exact_category_results(monkeypatch):
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda *_args: [
            {"id": "book-tech", "title": "科技与社会", "categories": ["科技"]}
        ],
    )
    monkeypatch.setattr(
        bookview_agent,
        "_model_client",
        lambda: pytest.fail("No exact category match must not invoke the model."),
    )

    result = bookview_agent.run_bookview_query(
        "我们家有哪些科普书？", "request-123", "signed-context"
    )

    assert result == {
        "response": "书架中没有标记为“科普”的书。",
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
