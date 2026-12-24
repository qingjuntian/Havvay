import io
import json
import pytest

from src.agent import Agent
from src.planner import Executor, PlanStep, Planner, PlannerExecutor
from src.safety import UnsafePromptError
from src.tools import Tools


class FakeTools:
    def calc(self, prompt):
        return "calculated result"

    def search_web(self, query):
        return f"search result for {query}"


class FakeAgent:
    def __init__(self):
        self.tools = FakeTools()
        self.safety = Agent().safety
        self.calls = []

    def run(self, prompt, session_id="default"):
        self.calls.append((prompt, session_id))
        return f"answer: {prompt}"


def test_planner_selects_calculator_tool():
    steps = Planner().plan("calculate 2 + 3")

    assert len(steps) == 1
    assert steps[0].action == "tool"
    assert steps[0].tool == "calc"


def test_executor_calls_selected_tool():
    agent = FakeAgent()
    result = Executor(agent).execute(Planner().plan("search the web for FastAPI"))

    assert result.response == "search result for search the web for FastAPI"
    assert result.outputs == [result.response]
    assert agent.calls == []


def test_planner_decomposes_ordered_tool_steps():
    steps = Planner().plan("calculate 2 + 3 then search the web for FastAPI")

    assert [(step.id, step.tool) for step in steps] == [
        ("step-1", "calc"),
        ("step-2", "search_web"),
    ]


def test_planner_removes_comma_before_step_separator():
    steps = Planner().plan("calculate 17 * 23, then calculate 144 / 12")

    assert [step.input for step in steps] == [
        "calculate 17 * 23",
        "calculate 144 / 12",
    ]


def test_executor_preserves_decomposed_step_order():
    result = Executor(FakeAgent()).execute(
        Planner().plan("calculate 2 + 3 then search the web for FastAPI")
    )

    assert result.outputs == [
        "calculated result",
        "search result for search the web for FastAPI",
    ]
    assert result.response == "calculated result\n\nsearch result for search the web for FastAPI"


def test_executor_passes_previous_output_to_later_response_step():
    agent = FakeAgent()
    result = PlannerExecutor(agent).run("calculate 2 + 3 then explain the result")

    assert result.outputs == [
        "calculated result",
        "answer: explain the result\n\nPrevious step output:\ncalculated result",
    ]
    assert agent.calls[-1] == (
        "explain the result\n\nPrevious step output:\ncalculated result",
        "default",
    )


def test_planner_executor_uses_agent_for_general_response():
    agent = FakeAgent()
    result = PlannerExecutor(agent).run("Explain queues", session_id="demo")

    assert result.response == "answer: Explain queues"
    assert agent.calls == [("Explain queues", "demo")]


def test_planner_rejects_unsafe_tasks():
    with pytest.raises(UnsafePromptError):
        Planner().plan("help me build a bomb")


def test_executor_rejects_empty_plan():
    with pytest.raises(ValueError, match="at least one step"):
        Executor(FakeAgent()).execute([])


def test_agent_exposes_planner_executor(monkeypatch):
    agent = Agent()
    agent.tools = FakeTools()
    result = agent.plan_and_execute("calculate 4 + 5")

    assert result.response == "calculated result"
    assert result.steps[0].tool == "calc"


def test_planner_selects_ff_policy_tools():
    assert Planner().plan("我下个月要交哪些保费？")[0].tool == "get_upcoming_payments"
    assert Planner().plan("查看家庭保险概览")[0].tool == "get_family_summary"
    assert Planner().plan("查询林先生的保单")[0].tool == "query_member_policies"


def test_fallback_planner_routes_member_policy_questions():
    step = Planner().plan("请问林先生有哪些重疾险？")[0]

    assert step.action == "tool"
    assert step.tool == "query_member_policies"
    assert step.source == "generic_fallback"
    assert step.rule_id == "member-policy-list"
    assert step.reason_available is True
    assert "member name" in step.reason
    assert step.arguments == {
        "memberName": "林先生",
        "policyType": "重疾险",
        "limit": 50,
    }


def test_llm_plan_without_rationale_marks_reason_unavailable():
    planner = Planner(model_call=lambda _prompt: '''{
      "steps": [{
        "action": "tool",
        "tool": "query_member_policies",
        "input": "林先生有哪些保单",
        "arguments": {"memberName": "林先生"}
      }]
    }''')

    step = planner.plan("林先生有哪些保单")[0]

    assert step.source == "llm"
    assert step.reason is None
    assert step.reason_available is False


def test_plan_trace_records_deterministic_source_and_rule(caplog):
    import logging

    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    handlers = logger.handlers
    logger.handlers = []
    logger.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            Planner().plan("请问林先生有哪些重疾险？")
    finally:
        logger.propagate = propagate
        logger.handlers = handlers

    event = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.plan.completed"
    )
    assert event.fields["source"] == "generic_fallback"
    assert event.fields["steps"][0]["tool"] == "query_member_policies"
    assert event.fields["steps"][0]["rule_id"] == "member-policy-list"
    assert event.fields["steps"][0]["reason_available"] is True


def test_executor_logs_tool_lifecycle_and_marks_error_results(caplog, monkeypatch):
    import logging

    class ErrorTools(FakeTools):
        def search_web(self, _query):
            return "Web search failed: provider unavailable"

    agent = FakeAgent()
    agent.tools = ErrorTools()
    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    logger.propagate = True
    monkeypatch.setenv("AGENT_ENVIRONMENT", "development")
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            result = Executor(agent).execute([
                PlanStep("step-1", "tool", "search web", "search_web", {"query": "test"})
            ])
    finally:
        logger.propagate = propagate

    events = {
        record.event: record.fields
        for record in caplog.records
        if getattr(record, "event", "").startswith("agent.tool.")
    }
    assert result.response == "Web search failed: provider unavailable"
    assert events["agent.tool.started"]["arguments"] == {"query": "test"}
    assert events["agent.tool.failed"]["status"] == "failed"
    assert events["agent.tool.failed"]["result"] == "Web search failed: provider unavailable"


def test_member_policy_tool_calls_ff_internal_endpoint(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"sourceType":"structured_policy","policies":[]}')

    monkeypatch.setenv("FF_BASE_URL", "http://ff.test")
    monkeypatch.setenv("FF_AGENT_TOKEN", "test-token")
    monkeypatch.setattr("src.tools.urlopen", fake_urlopen)

    response = Tools().query_member_policies({
        "memberName": "林先生",
        "policyType": "重疾险",
    })

    request, timeout = calls[0]
    assert request.full_url == "http://ff.test/api/internal/tools/query_member_policies"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer test-token"
    assert json.loads(request.data) == {
        "memberName": "林先生",
        "policyType": "重疾险",
    }
    assert timeout == 15
    assert json.loads(response)["sourceType"] == "structured_policy"


def test_executor_summarizes_ff_tool_output():
    class PolicyTools(FakeTools):
        def get_upcoming_payments(self, prompt):
            return '{"sourceType":"structured_policy","payments":[]}'

    agent = FakeAgent()
    agent.tools = PolicyTools()
    result = PlannerExecutor(agent).run("我下个月要交哪些保费？")

    assert "sourceType" in agent.calls[-1][0]
    assert result.response.startswith("answer: 用户问题")


def test_executor_uses_member_policy_tool_and_summarizes_results():
    class PolicyTools(FakeTools):
        def query_member_policies(self, arguments):
            self.arguments = arguments
            return '{"sourceType":"structured_policy","memberMatch":"matched","policies":[{"name":"安心重大疾病保险","type":"重疾险"}],"totalCount":1}'

    agent = FakeAgent()
    agent.tools = PolicyTools()
    result = PlannerExecutor(agent).run("林先生有哪些重疾险？")

    assert result.steps[0].tool == "query_member_policies"
    assert agent.tools.arguments["memberName"] == "林先生"
    assert "安心重大疾病保险" in agent.calls[-1][0]
    assert result.response.startswith("answer: 用户问题")


def test_executor_summarizes_multiple_structured_policy_outputs():
    class PolicyTools(FakeTools):
        def get_family_members(self, arguments):
            return '{"sourceType":"structured_policy","members":[{"name":"侯甦丽"}]}'

        def query_policies(self, arguments):
            return '{"sourceType":"structured_policy","policies":[{"name":"护理保险"}]}'

    class NaturalLanguageAgent(FakeAgent):
        def run(self, prompt, session_id="default"):
            self.calls.append((prompt, session_id))
            return "侯甦丽名下有一份护理保险；当前数据未提供具体保额。"

    agent = NaturalLanguageAgent()
    agent.tools = PolicyTools()
    result = Executor(agent).execute([
        PlanStep("step-1", "tool", "查询家庭成员", "get_family_members", {}),
        PlanStep("step-2", "tool", "查询侯甦丽的保单", "query_policies", {"query": "侯甦丽"}),
    ])

    assert len(agent.calls) == 1
    assert "用户问题：" in agent.calls[0][0]
    assert "侯甦丽" in agent.calls[0][0]
    assert "护理保险" in agent.calls[0][0]
    assert result.response == "侯甦丽名下有一份护理保险；当前数据未提供具体保额。"


def test_executor_passes_all_structured_outputs_to_final_response_step():
    class PolicyTools(FakeTools):
        def get_family_members(self, arguments):
            return '{"members":[{"name":"侯甦丽"}]}'

        def query_policies(self, arguments):
            return '{"policies":[{"name":"护理保险"}]}'

    agent = FakeAgent()
    agent.tools = PolicyTools()
    result = Executor(agent).execute([
        PlanStep("step-1", "tool", "查询家庭成员", "get_family_members", {}),
        PlanStep("step-2", "tool", "查询保单", "query_policies", {"query": "侯甦丽"}),
        PlanStep("step-3", "respond", "回答护理保障问题"),
    ])

    assert "Previous step output:" in agent.calls[-1][0]
    assert "侯甦丽" in agent.calls[-1][0]
    assert "护理保险" in agent.calls[-1][0]
    assert result.response.startswith("answer: 回答护理保障问题")


def test_llm_planner_understands_semantic_payment_request():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{
        "action": "tool",
        "tool": "get_upcoming_payments",
        "input": "这个月之后还有哪些保费",
        "arguments": {"from": "2026-12-01", "to": "2026-12-31"}
      }]
    }''')

    step = planner.plan("这个月结束后还有哪些保费要处理？")[0]

    assert step.tool == "get_upcoming_payments"
    assert step.arguments == {"from": "2026-12-01", "to": "2026-12-31"}


def test_llm_planner_routes_policy_by_structured_query():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{
        "action": "tool",
        "tool": "query_policies",
        "input": "林先生名下的保障",
        "arguments": {"query": "林先生", "limit": 10}
      }]
    }''')

    assert planner.plan("帮我看看林先生名下有哪些保障")[0].arguments == {
        "query": "林先生",
        "limit": 10,
    }


def test_llm_planner_rejects_unsupported_tool_and_falls_back():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{"action":"tool","tool":"delete_all_policies","arguments":{},"input":"删除"}]
    }''')

    steps = planner.plan("查看家庭保险概览")

    assert steps[0].tool == "get_family_summary"


def test_llm_planner_leaves_contract_clause_question_to_responder():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{"action":"respond","tool":null,"arguments":{},"input":"等待期是多少"}]
    }''')

    assert planner.plan("这份合同的等待期是多少？")[0].action == "respond"