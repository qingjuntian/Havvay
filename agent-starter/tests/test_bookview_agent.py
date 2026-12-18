from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.bookview_agent as bookview_agent
import src.main as main_module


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
