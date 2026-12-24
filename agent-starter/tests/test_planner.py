import io
import json
import pytest
import uuid

from src.agent import Agent
from src.baoview_planner import (
    BaoviewExecutor,
    BaoviewPlanner,
    BaoviewPlannerExecutor,
    BaoviewPolicyTargetResolver,
)
from src.planner import Executor, PlanStep, Planner, PlannerExecutor, TOOL_SCHEMAS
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
        self.run_options = []

    def run(
        self,
        prompt,
        session_id="default",
        retrieval_document_ids=None,
        use_long_term_memory=True,
        require_retrieval_context=False,
    ):
        self.calls.append((prompt, session_id))
        self.run_options.append((
            retrieval_document_ids,
            use_long_term_memory,
            require_retrieval_context,
        ))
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
    assert BaoviewPlanner().plan("我下个月要交哪些保费？")[0].tool == "get_upcoming_payments"
    assert BaoviewPlanner().plan("查看家庭保险概览")[0].tool == "get_family_summary"
    assert BaoviewPlanner().plan("查询林先生的保单")[0].tool == "query_member_policies"


def test_common_planner_has_no_baoview_policy_routes_or_prompt_rules():
    planner = Planner()

    assert set(TOOL_SCHEMAS) == {"calc", "search_web"}
    assert planner.plan("我老婆需要护理时，哪份保单覆盖费用？")[0].action == "respond"
    prompt = planner._planner_prompt("question")
    assert "query_self_policies" not in prompt
    assert "query_related_member_policies" not in prompt


def test_baoview_prompt_does_not_expose_member_id_lookup_tool():
    prompt = BaoviewPlanner()._planner_prompt("question")

    assert "get_member_insurance_summary" not in prompt
    assert '"memberId"' not in prompt


def test_planner_routes_self_care_coverage_to_self_policy_tool():
    model_calls = []
    planner = BaoviewPlanner(model_call=lambda prompt: model_calls.append(prompt) or json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "get_upcoming_payments",
            "arguments": {"from": "2026-12-01", "to": "2026-12-31"},
            "input": "本人护理费用",
        }]
    }))

    step = planner.plan("如果我生病需要护理，应该用哪个保单覆盖费用？")[0]

    assert step.tool == "query_self_policies"
    assert step.arguments == {}
    assert model_calls == []


def test_planner_distinguishes_explicit_name_from_self_reference():
    model_calls = []
    planner = BaoviewPlanner(model_call=lambda prompt: model_calls.append(prompt) or json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "query_self_policies",
            "arguments": {},
            "input": "self",
        }]
    }))

    named_step = planner.plan("侯甦丽需要护理时，用哪个保单覆盖费用？")[0]
    self_step = planner.plan("我生病需要护理，哪份保单能覆盖费用？")[0]

    assert named_step.tool == "query_member_policies"
    assert named_step.arguments["memberName"] == "侯甦丽"
    assert self_step.tool == "query_self_policies"
    assert self_step.arguments == {}
    assert model_calls == []


def test_planner_uses_explicit_name_for_product_and_clause_questions():
    planner = BaoviewPlanner()
    step = planner.plan("侯甦丽的护理保险是否报销护理费用？")[0]
    compact_named_step = planner.plan("我想问侯甦丽的保单")[0]

    assert step.tool == "query_member_policies"
    assert step.arguments["memberName"] == "侯甦丽"
    assert compact_named_step.tool == "query_member_policies"
    assert compact_named_step.arguments["memberName"] == "侯甦丽"


def test_planner_resolves_relationship_target_before_self_reference():
    step = BaoviewPlanner().plan("我老婆需要护理时，哪份保单覆盖费用？")[0]

    assert step.tool == "query_related_member_policies"
    assert step.arguments == {"relationship": "配偶"}


@pytest.mark.parametrize(
    ("question", "relationship"),
    [
        ("我儿子生病需要护理时，哪份保单能覆盖费用？", "子女"),
        ("我父母需要护理时，哪份保单能覆盖费用？", "父母"),
    ],
)
def test_planner_routes_other_family_relationships(question, relationship):
    step = BaoviewPlanner().plan(question)[0]

    assert step.tool == "query_related_member_policies"
    assert step.arguments == {"relationship": relationship}


def test_planner_clarifies_when_care_coverage_target_is_missing_or_ambiguous():
    planner = BaoviewPlanner(model_call=lambda _prompt: json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "query_self_policies",
            "arguments": {},
            "input": "care coverage",
        }]
    }))

    missing_target = planner.plan("需要护理时，哪个保单能覆盖费用？")[0]
    multiple_targets = planner.plan("我老婆和我需要护理时，哪个保单覆盖费用？")[0]

    assert missing_target.action == "clarify"
    assert multiple_targets.action == "clarify"


def test_planner_never_uses_model_member_id_or_name_over_explicit_target():
    model_calls = []
    planner = BaoviewPlanner(model_call=lambda prompt: model_calls.append(prompt) or json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "query_member_policies",
            "arguments": {
                "memberName": "王女士",
                "memberId": "member-other",
            },
            "input": "查王女士",
        }]
    }))

    step = planner.plan("侯甦丽需要护理时，用哪个保单覆盖费用？")[0]

    assert step.tool == "query_member_policies"
    assert step.arguments["memberName"] == "侯甦丽"
    assert "memberId" not in step.arguments
    assert model_calls == []


def test_planner_clarifies_if_model_invents_target_for_unresolved_question():
    planner = BaoviewPlanner(model_call=lambda _prompt: json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "query_member_policies",
            "arguments": {"memberName": "王女士"},
            "input": "王女士",
        }]
    }))

    step = planner.plan("哪份保单可以覆盖护理费用？")[0]

    assert step.action == "clarify"


def test_policy_fallback_remains_in_baoview_planner():
    question = "请问林先生有哪些重疾险？"
    step = BaoviewPlanner().plan(question)[0]

    assert step.action == "tool"
    assert step.tool == "query_member_policies"
    assert step.arguments == {
        "memberName": "林先生",
        "policyType": "重疾险",
        "limit": 50,
    }
    common_step = Planner().plan(question)[0]
    assert common_step.action == "respond"
    assert common_step.tool is None


def test_llm_plan_without_rationale_marks_reason_unavailable():
    planner = Planner(model_call=lambda _prompt: '''{
      "steps": [{
        "action": "tool",
        "tool": "calc",
        "input": "calculate 2 + 3",
        "arguments": {"expression": "2 + 3"}
      }]
    }''')

    step = planner.plan("calculate 2 + 3")[0]

    assert step.source == "llm"
    assert step.reason is None


def test_plan_trace_records_deterministic_source_and_rule(caplog):
    import logging

    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    handlers = logger.handlers
    logger.handlers = []
    logger.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            Planner().plan("search the web for insurance terms")
    finally:
        logger.propagate = propagate
        logger.handlers = handlers

    event = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.plan.completed"
    )
    assert event.fields["source"] == "fallback_rule"
    assert event.fields["steps"][0]["tool"] == "search_web"
    assert event.fields["steps"][0]["rule_id"] == "web-search-keyword"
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
    request_id = str(uuid.uuid4())
    delegation = "signed-request-delegation"

    response = Tools(
        ff_delegation=delegation,
        request_id=request_id,
    ).query_member_policies({
        "memberName": "林先生",
        "memberId": "member-other",
        "policyType": "重疾险",
    })

    request, timeout = calls[0]
    assert request.full_url == "http://ff.test/api/internal/tools/query_member_policies"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer test-token"
    assert request.get_header("X-baoview-delegation") == delegation
    assert request.get_header("X-request-id") == request_id
    assert json.loads(request.data) == {
        "memberName": "林先生",
        "policyType": "重疾险",
    }
    assert timeout == 15
    assert json.loads(response)["sourceType"] == "structured_policy"


def test_related_member_tool_sends_only_relationship(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"sourceType":"structured_policy","policies":[]}')

    monkeypatch.setenv("FF_BASE_URL", "http://ff.test")
    monkeypatch.setenv("FF_AGENT_TOKEN", "test-token")
    monkeypatch.setattr("src.tools.urlopen", fake_urlopen)
    request_id = str(uuid.uuid4())
    response = Tools(
        ff_delegation="signed-request-delegation",
        request_id=request_id,
    ).query_related_member_policies({
        "relationship": "配偶",
        "memberId": "member-other",
        "memberName": "王女士",
    })

    request, _timeout = calls[0]
    assert request.full_url == "http://ff.test/api/internal/tools/query_related_member_policies"
    assert json.loads(request.data) == {"relationship": "配偶"}
    assert json.loads(response)["sourceType"] == "structured_policy"


def test_self_policy_tool_ignores_model_supplied_member_id(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(b'{"sourceType":"structured_policy","policies":[]}')

    monkeypatch.setenv("FF_BASE_URL", "http://ff.test")
    monkeypatch.setenv("FF_AGENT_TOKEN", "test-token")
    monkeypatch.setattr("src.tools.urlopen", fake_urlopen)
    request_id = str(uuid.uuid4())
    delegation = "signed-request-delegation"

    response = Tools(
        ff_delegation=delegation,
        request_id=request_id,
    ).query_self_policies({"memberId": "member-other"})

    request, timeout = calls[0]
    assert request.full_url == "http://ff.test/api/internal/tools/query_self_policies"
    assert request.get_header("X-baoview-delegation") == delegation
    assert request.get_header("X-request-id") == request_id
    assert json.loads(request.data) == {}
    assert timeout == 15
    assert json.loads(response)["sourceType"] == "structured_policy"


def test_executor_uses_self_policy_tool_and_guides_clause_evidence():
    class SelfPolicyTools(FakeTools):
        def query_self_policies(self, arguments):
            self.arguments = arguments
            return (
                '{"sourceType":"structured_policy","memberMatch":"matched",'
                '"member":{"id":"member-self","name":"林先生"},'
                '"policies":[{"id":"policy-self","name":"医疗险"}],'
                '"policyDocuments":[{"documentId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",'
                '"policyId":"policy-self","policyName":"医疗险"}]}'
            )

    agent = FakeAgent()
    agent.tools = SelfPolicyTools()
    result = BaoviewPlannerExecutor(agent).run(
        "如果我生病需要护理，应该用哪个保单覆盖费用？"
    )

    assert result.steps[0].tool == "query_self_policies"
    assert agent.tools.arguments == {}
    assert "明确关联到目标保单的条款证据" in agent.calls[-1][0]
    assert "不得从险种名称推断承保或理赔" in agent.calls[-1][0]
    assert agent.run_options[-1] == (["a" * 32], False, True)


def test_executor_scopes_explicit_member_clause_query_to_that_members_policy_documents():
    class MemberPolicyTools(FakeTools):
        def query_member_policies(self, arguments):
            self.arguments = arguments
            return (
                '{"sourceType":"structured_policy","memberMatch":"matched",'
                '"member":{"id":"member-hou","name":"侯甦丽"},'
                '"policies":[{"id":"policy-hou","name":"护理保障"}],'
                '"policyDocuments":[{"documentId":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",'
                '"policyId":"policy-hou","policyName":"护理保障"}]}'
            )

    agent = FakeAgent()
    agent.tools = MemberPolicyTools()
    result = BaoviewPlannerExecutor(agent).run("侯甦丽需要护理时，用哪个保单覆盖费用？")

    assert result.steps[0].tool == "query_member_policies"
    assert agent.tools.arguments["memberName"] == "侯甦丽"
    assert agent.run_options[-1] == (["b" * 32], False, True)


def test_executor_scopes_related_member_clause_query_to_verified_relationship_documents():
    class RelatedPolicyTools(FakeTools):
        def query_related_member_policies(self, arguments):
            self.arguments = arguments
            return (
                '{"sourceType":"structured_policy","memberMatch":"matched",'
                '"member":{"id":"member-spouse","name":"王女士"},'
                '"policies":[{"id":"policy-spouse","name":"护理险"}],'
                '"policyDocuments":[{"documentId":"cccccccccccccccccccccccccccccccc",'
                '"policyId":"policy-spouse","policyName":"护理险"}]}'
            )

    agent = FakeAgent()
    agent.tools = RelatedPolicyTools()
    result = BaoviewPlannerExecutor(agent).run("我老婆需要护理时，哪份保单覆盖费用？")

    assert result.steps[0].tool == "query_related_member_policies"
    assert agent.tools.arguments == {"relationship": "配偶"}
    assert agent.run_options[-1] == (["c" * 32], False, True)


def test_executor_clarifies_ambiguous_related_member_without_answering_from_rag():
    class RelatedPolicyTools(FakeTools):
        def query_related_member_policies(self, arguments):
            self.arguments = arguments
            return (
                '{"sourceType":"structured_policy","memberMatch":"ambiguous",'
                '"candidates":[{"name":"王女士"},{"name":"刘女士"}],"policies":[]}'
            )

    agent = FakeAgent()
    agent.tools = RelatedPolicyTools()
    result = BaoviewPlannerExecutor(agent).run("我老婆需要护理时，哪份保单覆盖费用？")

    assert result.steps[0].tool == "query_related_member_policies"
    assert "多个家庭成员" in result.response
    assert agent.calls == []


def test_executor_fails_closed_when_self_identity_is_not_matched():
    class SelfPolicyTools(FakeTools):
        def query_self_policies(self, _arguments):
            return (
                '{"sourceType":"structured_policy","memberMatch":"ambiguous",'
                '"policies":[{"id":"policy-other","name":"他人保单"}]}'
            )

    agent = FakeAgent()
    agent.tools = SelfPolicyTools()
    result = BaoviewPlannerExecutor(agent).run("我有哪些保单能覆盖护理费用？")

    assert "无法唯一匹配" in result.response
    assert agent.calls == []


def test_executor_does_not_answer_coverage_without_linked_clause_documents():
    class SelfPolicyTools(FakeTools):
        def query_self_policies(self, _arguments):
            return (
                '{"sourceType":"structured_policy","memberMatch":"matched",'
                '"member":{"id":"member-self","name":"林先生"},'
                '"policies":[{"id":"policy-self","name":"医疗险"}],'
                '"policyDocuments":[]}'
            )

    agent = FakeAgent()
    agent.tools = SelfPolicyTools()
    result = BaoviewPlannerExecutor(agent).run("我哪份保单可以报销护理费？")

    assert "无法确认哪份保单承担护理费用" in result.response
    assert agent.calls == []


def test_executor_rejects_self_policy_plan_with_an_unscoped_response_step():
    agent = FakeAgent()
    result = BaoviewExecutor(agent).execute([
        PlanStep("step-1", "tool", "本人保单", "query_self_policies", {}),
        PlanStep("step-2", "respond", "总结"),
    ])

    assert "无法安全确认" in result.response
    assert agent.calls == []


def test_executor_summarizes_ff_tool_output():
    class PolicyTools(FakeTools):
        def get_upcoming_payments(self, prompt):
            return '{"sourceType":"structured_policy","payments":[]}'

    agent = FakeAgent()
    agent.tools = PolicyTools()
    result = BaoviewPlannerExecutor(agent).run("我下个月要交哪些保费？")

    assert "sourceType" in agent.calls[-1][0]
    assert result.response.startswith("answer: 用户问题")


def test_executor_uses_member_policy_tool_and_summarizes_results():
    class PolicyTools(FakeTools):
        def query_member_policies(self, arguments):
            self.arguments = arguments
            return (
                '{"sourceType":"structured_policy","memberMatch":"matched",'
                '"member":{"id":"member-lin","name":"林先生"},'
                '"policies":[{"id":"policy-lin","name":"安心重大疾病保险","type":"重疾险"}],'
                '"policyDocuments":[],"totalCount":1}'
            )

    agent = FakeAgent()
    agent.tools = PolicyTools()
    result = BaoviewPlannerExecutor(agent).run("林先生有哪些重疾险？")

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
    planner = BaoviewPlanner(model_call=lambda prompt: '''{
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
    planner = BaoviewPlanner(model_call=lambda prompt: '''{
      "steps": [{
        "action": "tool",
        "tool": "query_policies",
        "input": "林先生名下的保障",
        "arguments": {"query": "林先生", "limit": 10}
      }]
    }''')

    step = planner.plan("帮我看看林先生名下有哪些保障")[0]

    assert step.tool == "query_member_policies"
    assert step.arguments == {
        "memberName": "林先生",
        "policyType": "",
        "limit": 50,
    }


def test_llm_planner_rejects_unsupported_tool_and_falls_back():
    planner = BaoviewPlanner(model_call=lambda prompt: '''{
      "steps": [{"action":"tool","tool":"delete_all_policies","arguments":{},"input":"删除"}]
    }''')

    steps = planner.plan("查看家庭保险概览")

    assert steps[0].tool == "get_family_summary"


def test_llm_planner_leaves_contract_clause_question_to_responder():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{"action":"respond","tool":null,"arguments":{},"input":"等待期是多少"}]
    }''')

    assert planner.plan("这份合同的等待期是多少？")[0].action == "respond"