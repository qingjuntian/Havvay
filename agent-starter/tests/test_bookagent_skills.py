import json
import logging
from types import SimpleNamespace

import pytest

import src.bookagent_skills as skills
import src.bookview_agent as bookview_agent
from src.structured_logging import JsonLogFormatter, logger


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("我读过哪些书？", {"reading-history"}),
        ("我之前读过哪些书？", {"reading-history"}),
        ("我最近读过哪些书？", {"reading-history"}),
        ("Find books about space", {"book-discovery"}),
        ("我有哪些人工智能方面的书？", {"book-discovery"}),
        ("我想了解一下自己的书架情况", {"collection-analysis"}),
        (
            "最近有什么值得看的书？",
            {"book-discovery", "reading-recommendation"},
        ),
        ("帮我看看孩子最近读书的情况", {"reading-history"}),
        ("我收藏的书主要有哪些类型？", {"collection-analysis"}),
        ("推荐下一本书", {"reading-recommendation"}),
        ("推荐一本书", {"reading-recommendation"}),
        ("下一本读什么", {"reading-recommendation"}),
        ("接下来读什么", {"reading-recommendation"}),
        (
            "根据我的阅读记录推荐",
            {"reading-recommendation", "reading-history"},
        ),
        (
            "结合阅读历史推荐",
            {"reading-recommendation", "reading-history"},
        ),
        ("推荐一本关于人工智能的书", {"reading-recommendation"}),
        (
            "根据我的阅读记录，推荐下一本书",
            {"reading-recommendation", "reading-history"},
        ),
        (
            "What books should I read and what have I already finished?",
            {"reading-recommendation", "reading-history"},
        ),
        (
            "分析我的藏书并推荐几本",
            {"collection-analysis", "reading-recommendation"},
        ),
        ("hello there", set()),
    ],
)
def test_match_skills_supports_chinese_english_multiple_and_zero(query, expected):
    assert {match.name for match in skills.match_skills(query)} == expected


def test_combined_chinese_recommendation_matches_in_registry_order():
    query = "根据我的阅读记录，推荐下一本书"
    expected = ["reading-recommendation", "reading-history"]

    assert [match.name for match in skills.match_skills(query)] == expected
    assert [match.name for match in skills.match_skills(query)] == expected


def test_skill_loader_is_idempotent_and_rejects_invalid_names(monkeypatch):
    loader = skills.SkillLoader()
    loaded = loader.load_dynamic("reading-history")
    duplicate = loader.load_dynamic("reading-history")
    unknown = loader.load_dynamic("../private")

    assert loaded["ok"] is True
    assert loaded["skill_name"] in loader.loaded
    assert duplicate == {
        "ok": True,
        "skill_name": "reading-history",
        "status": "already_loaded",
    }
    assert unknown["ok"] is False
    assert unknown["error"]["code"] == "SKILL_UNAVAILABLE"
    assert len(loader.loaded) == 1


def test_non_recommendation_suitability_query_does_not_match_recommendation():
    matches = skills.match_skills("帮我统计适合儿童阅读的书有多少本")
    assert "reading-recommendation" not in {match.name for match in matches}


def test_description_match_records_its_actual_match_method():
    matches = skills.match_skills(
        "Analyze collection size, categories, and requested activity."
    )
    assert matches == [
        skills.SkillMatch("collection-analysis", "description_match")
    ]



def test_skill_loader_enforces_instruction_budget_and_dynamic_attempts(monkeypatch):
    loader = skills.SkillLoader()
    monkeypatch.setattr(skills, "MAX_SKILL_INSTRUCTION_TOKENS", 1)
    assert loader.load_initial(skills.SkillMatch("book-discovery", "keyword_rule"))[
        "error"
    ]["code"] == "SKILL_BUDGET_EXCEEDED"
    assert not loader.loaded

    monkeypatch.setattr(skills, "MAX_SKILL_INSTRUCTION_TOKENS", 2400)
    monkeypatch.setattr(skills, "MAX_DYNAMIC_LOAD_ATTEMPTS", 1)
    loader = skills.SkillLoader()
    assert loader.load_dynamic("reading-history")["ok"] is True
    assert loader.load_dynamic("reading-history")["error"]["code"] == (
        "SKILL_LOAD_LIMIT"
    )


def test_every_dynamic_invocation_counts_including_duplicate_and_invalid(monkeypatch):
    monkeypatch.setattr(skills, "MAX_DYNAMIC_LOAD_ATTEMPTS", 3)
    loader = skills.SkillLoader()
    assert loader.load_dynamic("reading-history")["ok"] is True
    assert loader.load_dynamic("reading-history")["status"] == "already_loaded"
    assert loader.load_dynamic("../invalid")["error"]["code"] == (
        "SKILL_UNAVAILABLE"
    )
    assert loader.dynamic_attempts == 3
    assert loader.load_dynamic("book-discovery")["error"]["code"] == (
        "SKILL_LOAD_LIMIT"
    )
    assert loader.dynamic_attempts == 4



def test_skill_loader_enforces_file_size_count_and_disabled_registry(monkeypatch):
    loader = skills.SkillLoader()
    monkeypatch.setattr(skills, "MAX_SKILL_FILE_BYTES", 1)
    oversized = loader.load_initial(
        skills.SkillMatch("book-discovery", "keyword_rule")
    )
    assert oversized["error"]["code"] == "SKILL_FILE_INVALID"

    monkeypatch.setattr(skills, "MAX_SKILL_FILE_BYTES", 12000)
    monkeypatch.setattr(skills, "MAX_LOADED_SKILLS", 1)
    assert loader.load_dynamic("book-discovery")["ok"] is True
    assert loader.load_dynamic("collection-analysis")["error"]["code"] == (
        "SKILL_COUNT_LIMIT"
    )

    monkeypatch.setitem(
        skills._REGISTRY_BY_NAME,
        "reading-history",
        skills.SkillDefinition(
            name="reading-history",
            description="disabled",
            description_zh="已禁用",
            keywords=(),
            path="reading-history/SKILL.md",
            enabled=False,
        ),
    )
    disabled = skills.SkillLoader().load_dynamic("reading-history")
    assert disabled["error"]["code"] == "SKILL_UNAVAILABLE"


def test_skill_loader_measures_file_size_in_bytes(monkeypatch, tmp_path):
    skill_dir = tmp_path / "reading-history"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("书", encoding="utf-8")
    monkeypatch.setattr(skills, "_SKILL_ROOT", tmp_path)
    monkeypatch.setattr(skills, "MAX_SKILL_FILE_BYTES", 2)

    result = skills.SkillLoader().load_dynamic("reading-history")

    assert result["error"]["code"] == "SKILL_FILE_INVALID"


def test_dynamic_skill_tool_preserves_assistant_and_tool_result_order(monkeypatch):
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="skill-1",
                            function=SimpleNamespace(
                                name="load_skill",
                                arguments='{"skill_name":"reading-history"}',
                            ),
                        ),
                        SimpleNamespace(
                            id="history-1",
                            function=SimpleNamespace(
                                name="analyze_reading_history",
                                arguments='{"limit":2}',
                            ),
                        ),
                    ],
                )
            elif len(calls) == 2:
                messages = kwargs["messages"]
                assistant = next(
                    message for message in messages
                    if message.get("role") == "assistant"
                )
                tool_results = [
                    message for message in messages
                    if message.get("role") == "tool"
                ]
                assert [call["id"] for call in assistant["tool_calls"]] == [
                    "skill-1", "history-1"
                ]
                assert [message["tool_call_id"] for message in tool_results] == [
                    "skill-1", "history-1"
                ]
                skill_result = json.loads(tool_results[0]["content"])
                assert skill_result["skill_name"] == "reading-history"
                assert skill_result["status"] == "loaded"
                assert tool_results[1]["content"] == '{"total":0,"items":[]}'
                assert kwargs["messages"][-1]["role"] == "system"
                assert "# Book discovery" in kwargs["messages"][-1]["content"]
                assert "# Reading history" in kwargs["messages"][-1]["content"]
                assert "higher priority" in kwargs["messages"][-1]["content"]
                message = SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="duplicate-skill",
                            function=SimpleNamespace(
                                name="load_skill",
                                arguments='{"skill_name":"reading-history"}',
                            ),
                        )
                    ],
                )
            elif len(calls) == 3:
                result = json.loads(
                    next(
                        message for message in reversed(kwargs["messages"])
                        if message.get("role") == "tool"
                    )["content"]
                )
                assert result["status"] == "already_loaded"
                message = SimpleNamespace(content=None, tool_calls=None)
            else:
                message = SimpleNamespace(
                    content=json.dumps(
                        {"response": "No reading history.", "book_ids": []}
                    ),
                    tool_calls=None,
                )
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (client, "model"))
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda *_args: {"total": 0, "items": []},
    )

    result = bookview_agent.run_bookview_query(
        "Find books about space", "request-skill", "delegation"
    )

    assert result["response"] == "No reading history."
    assert len(calls) == 4
    assert "tools" in calls[0] and "tools" not in calls[-1]


def test_dsml_dynamic_skill_request_is_returned_as_matching_tool_result(monkeypatch):
    dsml_load = (
        "<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name=\"load_skill\">"
        "<｜｜DSML｜｜ parameter name=\"skill_name\" string=\"true\">"
        "reading-history</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>"
    )
    dsml_history = (
        "<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke "
        "name=\"analyze_reading_history\">"
        "<｜｜DSML｜｜ parameter name=\"limit\" string=\"false\">2"
        "</｜｜DSML｜｜ parameter>"
        "</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>"
    )
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                content = dsml_load
            elif len(calls) == 2:
                messages = kwargs["messages"]
                assert messages[-3]["role"] == "assistant"
                assert messages[-2]["role"] == "tool"
                assert messages[-2]["tool_call_id"] == "bookview-dsml-call-1"
                assert messages[-1]["role"] == "system"
                assert "# Reading history" in messages[-1]["content"]
                assert "higher priority" in messages[-1]["content"]
                content = dsml_history
            elif len(calls) == 3:
                content = "Tool results received."
            else:
                content = json.dumps(
                    {"response": "No reading history.", "book_ids": []}
                )
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(content=content, tool_calls=None)
                    )
                ]
            )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    monkeypatch.setattr(bookview_agent, "_model_client", lambda: (client, "model"))
    monkeypatch.setattr(
        bookview_agent,
        "_read_bookview",
        lambda *_args: {"total": 0, "items": []},
    )

    result = bookview_agent.run_bookview_query(
        "Tell me about my reading.", "request-dsml", "delegation"
    )
    assert result["response"] == "No reading history."
    assert len(calls) == 4


def test_skill_match_logs_report_names_and_methods_without_query(monkeypatch):
    import io

    from src.structured_logging import query_scope

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter())
    monkeypatch.setattr(logger, "handlers", [handler])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "level", logging.INFO)

    class FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="General response.", tool_calls=None
                        )
                    )
                ]
            )

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions())
    )
    monkeypatch.setattr(
        bookview_agent, "_model_client", lambda: (client, "fake-model")
    )

    private_match_query = "private title and reading history"
    private_no_match_query = "private shelf question"
    with query_scope("skill-match-request", "bookview.query"):
        bookview_agent.run_bookview_query(
            private_match_query, "skill-match-request", "delegation"
        )
    with query_scope("skill-no-match-request", "bookview.query"):
        bookview_agent.run_bookview_query(
            private_no_match_query, "skill-no-match-request", "delegation"
        )

    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    match_records = [
        record for record in records
        if record["event"] == "agent.bookview.skill.match.completed"
    ]
    assert [record["request_id"] for record in match_records] == [
        "skill-match-request", "skill-no-match-request"
    ]
    assert match_records[0]["matched_skills"] == ["reading-history"]
    assert match_records[0]["skill_matches"] == [
        {
            "skill_name": "reading-history",
            "match_method": "keyword_rule",
        }
    ]
    assert match_records[1]["matched_skills"] == []
    assert match_records[1]["skill_matches"] == []
    skill_match_log_text = json.dumps(match_records)
    assert private_match_query not in skill_match_log_text
    assert "reading history" not in skill_match_log_text
    assert private_no_match_query not in skill_match_log_text
    loaded = next(
        record for record in records
        if record["event"] == "agent.bookview.skill.loaded"
    )
    assert loaded["skill_name"] == "reading-history"
    assert loaded["load_source"] == "initial_match"
    assert loaded["match_method"] == "keyword_rule"
    assert loaded["status"] == "loaded"
