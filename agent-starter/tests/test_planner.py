import io
import json
import pytest
import uuid

from src.agent import Agent
from src.baoview_planner import (
    BAOVIEW_MISSING_CONTEXT_RESPONSE,
    BAOVIEW_TOOL_REGISTRY,
    BAOVIEW_TOOL_SCHEMAS,
    BaoviewExecutor,
    BaoviewPlanner,
    BaoviewPlannerExecutor,
    BaoviewPolicyTargetResolver,
    PlanningError,
)
from src.planner import (
    Executor,
    PlanStep,
    Planner,
    PlannerExecutor,
    TOOL_SCHEMAS,
    ToolDefinition,
)
from src.safety import SafetyLayer, UnsafePromptError
from src.tools import Tools


class FakeTools:
    def calc(self, prompt):
        return "calculated result"

    def search_web(self, query):
        return f"search result for {query}"


class FakeAgent:
    def __init__(self):
        self.tools = FakeTools()
        self.safety = SafetyLayer()
        self.calls = []
        self.run_options = []
        self.session_memory_options = []
        self.model_call = self._semantic_plan

    @staticmethod
    def _semantic_plan(prompt):
        task = prompt.rsplit("用户问题：\n", 1)[-1]
        if any(term in task for term in ("下个月", "待缴", "要交哪些保费")):
            tool, arguments = "get_upcoming_payments", {
                "from": "2026-12-01", "to": "2026-12-31",
            }
        elif any(term in task for term in ("老婆", "妻子", "丈夫", "老公")):
            tool, arguments = "query_related_member_policies", {"relationship": "配偶"}
        elif "保单" in task and any(term in task for term in ("家庭", "我家")):
            tool, arguments = "get_family_summary", {}
        elif "侯甦丽" in task or "林先生" in task:
            name = "侯甦丽" if "侯甦丽" in task else "林先生"
            tool, arguments = "query_member_policies", {"memberName": name}
        elif any(term in task for term in ("我", "本人")) and any(
            term in task for term in ("保单", "保险", "护理", "保障")
        ):
            tool, arguments = "query_self_policies", {}
        else:
            tool, arguments = "respond", {}
        return json.dumps({
            "steps": [{
                "action": "tool" if tool != "respond" else "respond",
                "tool": tool if tool != "respond" else None,
                "arguments": arguments,
                "input": task,
            }]
        }, ensure_ascii=False)

    def run(
        self,
        prompt,
        session_id="default",
        retrieval_document_ids=None,
        use_long_term_memory=True,
        require_retrieval_context=False,
        use_session_memory=True,
        missing_context_response=None,
    ):
        self.calls.append((prompt, session_id))
        self.run_options.append((
            retrieval_document_ids,
            use_long_term_memory,
            require_retrieval_context,
        ))
        self.session_memory_options.append(use_session_memory)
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


def test_generic_executor_does_not_apply_baoview_policy_to_registered_tools():
    class CustomTools(FakeTools):
        def query_policies(self, arguments):
            return "custom query result"

    registry = {
        "query_policies": ToolDefinition(
            schema={"description": "Custom query", "properties": {}, "required": []},
            handler="query_policies",
        ),
    }
    agent = FakeAgent()
    agent.tools = CustomTools()
    result = Executor(agent, tool_registry=registry).execute([
        PlanStep("step-1", "tool", "custom query", "query_policies", {}),
    ])
    assert result.response == "custom query result"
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
    agent.model_call = None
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
    planner = BaoviewPlanner(model_call=lambda prompt: json.dumps({
        "steps": [{
            "action": "tool",
            "tool": "get_family_summary",
            "arguments": {},
            "input": "家庭保险概览",
        }]
    }))
    assert planner.plan("查看家庭保险概览")[0].tool == "get_family_summary"


def test_common_planner_has_no_baoview_policy_routes_or_prompt_rules():
    planner = Planner()

    assert set(TOOL_SCHEMAS) == {"calc", "search_web"}
    assert planner.plan("我老婆需要护理时，哪份保单覆盖费用？")[0].action == "respond"
    prompt = planner._planner_prompt("question")
    assert "query_self_policies" not in prompt
    assert "query_related_member_policies" not in prompt


def test_baoview_prompt_does_not_expose_member_id_lookup_tool():
    prompt = BaoviewPlanner()._planner_prompt("question")

    assert '"get_member_insurance_summary"' not in prompt
    assert '"memberId"' not in prompt


def _baoview_response(action, tool=None, arguments=None, input_text=""):
    return json.dumps({
        "steps": [{
            "action": action,
            "tool": tool,
            "arguments": arguments or {},
            "input": input_text,
        }]
    }, ensure_ascii=False)


def test_baoview_plans_family_policy_count_and_explicit_self_query_differently():
    family = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "get_family_summary", input_text="我家一共有多少份保单"
    )).plan("我家一共有多少份保单")[0]
    self_policy = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "query_self_policies", input_text="我本人有哪些保单"
    )).plan("我本人有哪些保单")[0]

    assert family.tool == "get_family_summary"
    assert self_policy.tool == "query_self_policies"


def test_baoview_registry_exposes_safe_member_summary_but_not_id_lookup():
    expected = {
        "query_policies", "query_named_policy", "query_self_policies", "query_member_policies",
        "query_related_member_policies", "get_family_summary", "get_family_members",
        "get_upcoming_payments", "get_target_member_insurance_summary",
        "calc", "search_web",
    }

    assert set(BAOVIEW_TOOL_SCHEMAS) == expected
    assert set(BAOVIEW_TOOL_REGISTRY) == expected
    assert "get_member_insurance_summary" not in BAOVIEW_TOOL_SCHEMAS
    assert '"get_member_insurance_summary"' not in BaoviewPlanner()._planner_prompt("question")


@pytest.mark.parametrize(
    ("question", "arguments"),
    [
        ("我本人保险汇总", {"targetType": "self"}),
        ("我的年度保费", {"targetType": "self"}),
        ("我老婆的保险汇总", {"targetType": "relationship", "relationship": "配偶"}),
        ("林先生的保险汇总", {"targetType": "name", "memberName": "林先生"}),
    ],
)
def test_member_summary_plans_explicit_target(question, arguments):
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary", arguments, question
    ))
    step = planner.plan(question)[0]
    assert step.tool == "get_target_member_insurance_summary"
    assert step.arguments == arguments


@pytest.mark.parametrize(
    "arguments",
    [
        {"targetType": "self", "memberId": "other"},
        {"targetType": "self", "memberName": "林先生"},
        {"targetType": "relationship"},
        {"targetType": "relationship", "relationship": "兄弟"},
        {"targetType": "name", "memberName": ""},
        {"targetType": "other"},
    ],
)
def test_member_summary_rejects_invalid_target_arguments(arguments):
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary", arguments, "我的保险汇总"
    ))
    with pytest.raises(PlanningError):
        planner.plan("我的保险汇总")


@pytest.mark.parametrize(
    ("question", "name"),
    [
        ("张三丰的保险汇总", "张三"),
        ("陈张三的保险汇总", "张三"),
        ("我和林先生的保险汇总", "林先生"),
        ("哪位成员的保险汇总", "王女士"),
    ],
)
def test_member_summary_clarifies_invented_partial_or_multiple_targets(question, name):
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary",
        {"targetType": "name", "memberName": name}, question,
    ))
    assert planner.plan(question)[0].action == "clarify"


def test_member_policy_query_rejects_partial_name():
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "query_member_policies", {"memberName": "张三"}, "张三丰的保单"
    ))
    assert planner.plan("张三丰的保单")[0].action == "clarify"


def test_member_summary_cannot_answer_clause_question():
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary", {"targetType": "self"},
        "我本人哪些保险可以报销护理费用？",
    ))
    assert planner.plan("我本人哪些保险可以报销护理费用？")[0].action == "clarify"


def test_member_summary_execution_forwards_original_task_and_scopes_response():
    class SummaryTools(FakeTools):
        def get_target_member_insurance_summary(self, arguments):
            self.arguments = arguments
            return json.dumps({
                "sourceType": "structured_policy",
                "memberMatch": "matched",
                "member": {
                    "id": "member-1", "name": "林先生", "policyCount": 2,
                    "annualPremium": 1200, "policyTypes": ["医疗险"],
                },
            })

    question = "林先生的保险汇总"
    agent = FakeAgent()
    agent.tools = SummaryTools()
    agent.model_call = lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary",
        {"targetType": "name", "memberName": "林先生"}, "model-generated input",
    )
    result = BaoviewPlannerExecutor(agent).run(question)
    assert agent.tools.arguments == {
        "targetType": "name", "memberName": "林先生", "targetQuery": question,
    }
    assert "林先生" in result.response
    assert "保单数量：2" in result.response
    assert "年度保费：1200" in result.response
    assert "不能确认具体保障或理赔条件" in result.response
    assert agent.calls == []

    coverage_result = BaoviewPlannerExecutor(agent).run("林先生的保险涵盖癌症吗")
    assert "不能确认具体保障或理赔条件" in coverage_result.response
    assert agent.calls == []


def test_member_summary_fails_closed_for_invalid_response():
    class SummaryTools(FakeTools):
        def get_target_member_insurance_summary(self, _arguments):
            return '{"sourceType":"structured_policy","memberMatch":"matched","member":{}}'

    agent = FakeAgent()
    agent.tools = SummaryTools()
    agent.model_call = lambda _: _baoview_response(
        "tool", "get_target_member_insurance_summary", {"targetType": "self"}, "我本人保险汇总",
    )
    result = BaoviewPlannerExecutor(agent).run("我本人保险汇总")
    assert "无法安全核实" in result.response
    assert agent.calls == []


@pytest.mark.parametrize(
    ("question", "tool", "arguments"),
    [
        ("侯甦丽的护理保险是否报销护理费用？", "query_member_policies", {"memberName": "侯甦丽"}),
        ("我老婆有哪些保单？", "query_related_member_policies", {"relationship": "配偶"}),
        ("我儿子有哪些保单？", "query_related_member_policies", {"relationship": "子女"}),
        ("我父母有哪些保单？", "query_related_member_policies", {"relationship": "父母"}),
        ("我本人有哪些保单？", "query_self_policies", {}),
    ],
)
def test_targeted_tools_require_target_evidence_in_user_words(question, tool, arguments):
    step = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", tool, arguments, input_text=question
    )).plan(question)[0]

    assert step.tool == tool
    assert step.arguments == arguments


def test_planner_clarifies_when_model_invents_name_or_relationship_target():
    named = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "query_member_policies", {"memberName": "王女士"}, "王女士"
    )).plan("哪位成员的保单能覆盖护理费用？")[0]
    relationship = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "query_related_member_policies", {"relationship": "配偶"}, "配偶"
    )).plan("哪位成员的保单能覆盖护理费用？")[0]

    assert named.action == "clarify"
    assert relationship.action == "clarify"


@pytest.mark.parametrize(
    "arguments",
    [
        {"memberName": "林先生", "memberId": "member-123"},
        {"memberName": "林先生", "policyId": "policy-123"},
    ],
)
def test_model_cannot_supply_member_or_policy_ids(arguments):
    planner = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "query_member_policies", arguments, "林先生的保单"
    ))

    with pytest.raises(PlanningError):
        planner.plan("林先生的保单")


@pytest.mark.parametrize(
    "question",
    ["我家一共有多少份保单？", "我和我老婆需要护理时，哪份保单能报销？"],
)
def test_planner_clarifies_ambiguous_target_instead_of_defaulting_to_self(question):
    step = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool",
        "query_self_policies" if "我家" in question else "query_related_member_policies",
        {} if "我家" in question else {"relationship": "配偶"},
        "查询本人",
    )).plan(question)[0]

    assert step.action == "clarify"


def test_planner_preserves_model_requested_clarification():
    step = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "clarify", input_text="你想查询家庭总数还是本人保单？"
    )).plan("有多少份保单？")[0]

    assert step.action == "clarify"
    assert "本人保单" in step.input


def test_clause_question_cannot_skip_structured_target_query_or_use_broad_summary():
    planner = BaoviewPlanner(model_call=lambda _prompt: _baoview_response(
        "tool", "get_family_summary", {}, "家庭保险概览"
    ))

    step = planner.plan("哪份保单可以报销护理费用？")[0]

    assert step.action == "clarify"
    assert "哪位家庭成员" in step.input


@pytest.mark.parametrize(
    "model_call",
    [
        lambda _prompt: "{bad json",
        lambda _prompt: (_ for _ in ()).throw(RuntimeError("model unavailable")),
        lambda _prompt: _baoview_response(
            "tool", "delete_all_policies", {}, "删除保单"
        ),
    ],
)
def test_baoview_model_errors_and_unregistered_tools_fail_without_rule_fallback(model_call):
    with pytest.raises(PlanningError, match="no tools were executed"):
        BaoviewPlanner(model_call=model_call).plan("查看家庭保险概览")


def test_baoview_missing_model_fails_explicitly():
    with pytest.raises(PlanningError, match="no tools were executed"):
        BaoviewPlanner().plan("我家一共有多少份保单")


def test_registered_custom_tool_is_planned_validated_and_executed():
    class CustomTools(FakeTools):
        def read_custom(self, arguments):
            return f"custom:{arguments['value']}"

    def validate_custom(_tool, arguments):
        if arguments["value"] != "safe":
            raise ValueError("custom argument rejected")

    registry = {
        "read_custom": ToolDefinition(
            schema={
                "description": "Read custom data.",
                "properties": {"value": "string"},
                "required": ["value"],
            },
            handler="read_custom",
            validate_arguments=validate_custom,
        )
    }
    planned = BaoviewPlanner(
        tool_registry=registry,
        model_call=lambda _prompt: _baoview_response(
            "tool", "read_custom", {"value": "safe"}, "read custom data"
        ),
    ).plan("read custom data")
    agent = FakeAgent()
    agent.tools = CustomTools()
    result = PlannerExecutor(
        agent, planner=BaoviewPlanner(tool_registry=registry)
    ).executor.execute(planned)

    assert planned[0].tool == "read_custom"
    assert result.response == "custom:safe"
    invalid_planner = BaoviewPlanner(
        tool_registry=registry,
        model_call=lambda _prompt: _baoview_response(
            "tool", "read_custom", {"value": "invented"}, "read custom data"
        ),
    )
    with pytest.raises(PlanningError):
        invalid_planner.plan("read custom data")


def test_executor_rejects_unregistered_tool_even_if_plan_is_forged():
    with pytest.raises(ValueError, match="Unsupported tool"):
        BaoviewExecutor(FakeAgent()).execute([
            PlanStep("step-1", "tool", "unsafe", "get_member_insurance_summary", {})
        ])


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


@pytest.mark.parametrize(
    ("question", "arguments", "expected_action"),
    [
        ("平安福的等待期多久？", {"policyName": "平安福"}, "tool"),
        ("林先生的平安福能报销吗？", {"policyName": "平安福", "insuredName": "林先生"}, "tool"),
        ("平安福-林先生能保障什么？", {"policyName": "平安福", "insuredName": "林先生"}, "tool"),
        ("我的问题是平安福（林先生）能保障什么？", {"policyName": "平安福", "insuredName": "林先生"}, "tool"),
        ("平安福能报销吗？", {"policyName": "康宁"}, "clarify"),
        ("林先生的平安福能报销吗？", {"policyName": "平安福", "insuredName": "王女士"}, "clarify"),
        ("林先生的平安福能报销吗？", {"policyName": "平安福", "insuredName": "林"}, "tool"),
        ("平安福林先生能报销吗？", {"policyName": "平安福林先生", "insuredName": "林先生"}, "clarify"),
        ("我老婆的平安福能报销吗？", {"policyName": "平安福"}, "clarify"),
        ("我老婆林先生的平安福能报销吗？", {"policyName": "平安福", "insuredName": "林先生"}, "clarify"),
        ("我的平安福林先生能报销吗？", {"policyName": "平安福", "insuredName": "林先生"}, "clarify"),
        ("我的平安福能报销吗？", {"policyName": "平安福"}, "clarify"),
    ],
)
def test_named_policy_plan_validates_original_target(question, arguments, expected_action):
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "query_named_policy", arguments, question,
    ))
    step = planner.plan(question)[0]
    assert step.action == expected_action


def test_named_policy_validation_logs_safe_reason_in_production(caplog, monkeypatch):
    import logging

    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    handlers = logger.handlers
    logger.handlers = []
    logger.propagate = True
    try:
        planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
            "tool", "query_named_policy",
            {"policyName": "平安福", "insuredName": "王女士"}, "平安福",
        ))
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            planner.plan("林先生的平安福能保障什么？")
    finally:
        logger.propagate = propagate
        logger.handlers = handlers
    event = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "agent.plan.step"
    )
    assert event.fields["reason"] == "named_policy_target_not_in_question"
    assert "林先生" not in str(event.fields)
    assert "王女士" not in str(event.fields)


def test_named_policy_preserves_model_clarification_for_ambiguous_intent():
    question = "不是林先生的平安福，保障责任是什么？"
    clarification = "请确认要查询哪位被保险人的保单。"
    agent = FakeAgent()
    agent.model_call = lambda _: _baoview_response("clarify", None, {}, clarification)
    result = BaoviewPlannerExecutor(agent).run(question)
    assert result.response == clarification
    assert agent.calls == []


def test_named_policy_retrieves_only_matched_policy_documents():
    class PolicyTools(FakeTools):
        def query_named_policy(self, arguments):
            self.arguments = arguments
            return json.dumps({
                "sourceType": "structured_policy",
                "policyMatch": "matched",
                "policies": [{"id": "policy-a", "name": "平安福2025", "insured": "林先生"}],
                "policyDocuments": [
                    {"policyId": "policy-a", "documentId": "a" * 32},
                    {"policyId": "policy-b", "documentId": "b" * 32},
                ],
            }, ensure_ascii=False)

    question = "林先生的平安福等待期多久？"
    agent = FakeAgent()
    agent.tools = PolicyTools()
    agent.model_call = lambda _: _baoview_response(
        "tool", "query_named_policy",
        {"policyName": "平安福", "insuredName": "林先生"}, question,
    )
    result = BaoviewPlannerExecutor(agent).run(question)

    assert agent.tools.arguments == {
        "policyName": "平安福", "insuredName": "林先生", "targetQuery": question,
    }
    assert agent.run_options == [(["a" * 32], False, True)]
    assert agent.session_memory_options == [False]
    assert "只根据与该保单关联的检索条款" in result.response


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"policyMatch": "ambiguous", "policies": [], "policyDocuments": []}, "无法唯一确定"),
        ({"policyMatch": "not_found", "policies": [], "policyDocuments": []}, "没有找到"),
        ({"policyMatch": "matched", "policies": [{"id": "p", "name": "平安福", "insured": "林先生"}],
          "policyDocuments": []}, "没有关联已索引的条款"),
        ({"policyMatch": "matched", "policies": [{"id": "p", "name": "康宁", "insured": "林先生"}],
          "policyDocuments": [{"policyId": "p", "documentId": "a" * 32}]}, "无法安全"),
        ({"policyMatch": "matched", "policies": [], "policyDocuments": []}, "无法安全"),
    ],
)
def test_named_policy_without_verified_evidence_does_not_call_model(payload, message):
    class PolicyTools(FakeTools):
        def query_named_policy(self, _arguments):
            return json.dumps({"sourceType": "structured_policy", **payload}, ensure_ascii=False)

    agent = FakeAgent()
    agent.tools = PolicyTools()
    agent.model_call = lambda _: _baoview_response(
        "tool", "query_named_policy", {"policyName": "平安福"}, "平安福的等待期",
    )
    result = BaoviewPlannerExecutor(agent).run("平安福的等待期")

    assert message in result.response
    assert agent.calls == []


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


def test_planner_executor_uses_baoview_policy_executor_for_baoview_planner():
    class SelfPolicyTools(FakeTools):
        def query_self_policies(self, _arguments):
            return json.dumps({
                "sourceType": "structured_policy",
                "memberMatch": "ambiguous",
                "policies": [{"id": "other", "name": "another person's policy"}],
            })

    agent = FakeAgent()
    agent.tools = SelfPolicyTools()
    planner = BaoviewPlanner(model_call=lambda _: _baoview_response(
        "tool", "query_self_policies", {}, "我有哪些保单",
    ))
    result = PlannerExecutor(agent, planner=planner).run("我有哪些保单")
    assert "无法唯一匹配" in result.response
    assert "another person's policy" not in result.response
    assert agent.calls == []


def test_generic_executor_cannot_execute_baoview_tools():
    class PolicyTools(FakeTools):
        def query_self_policies(self, _arguments):
            raise AssertionError("Baoview tool must not run outside its policy executor")

    agent = FakeAgent()
    agent.tools = PolicyTools()
    with pytest.raises(ValueError, match="requires its registered execution context"):
        Executor(agent, tool_registry=BAOVIEW_TOOL_REGISTRY).execute([
            PlanStep("step-1", "tool", "我的保单", "query_self_policies", {}),
        ])


@pytest.mark.parametrize("tool", ["query_named_policy", "query_member_policies"])
def test_baoview_scoped_empty_retrieval_keeps_business_response_and_skips_model(tool):
    class EmptyRetriever:
        def __init__(self):
            self.document_scopes = []

        def retrieve(self, _query, top_k=3, document_ids=None):
            self.document_scopes.append(document_ids)
            return []

    class UnusedLongTermMemory:
        def search(self, *_args, **_kwargs):
            raise AssertionError("Scoped policy answers must not search global memory")

        def add(self, *_args, **_kwargs):
            raise AssertionError("Scoped policy answers must not write global memory")

    class PolicyTools(FakeTools):
        def query_named_policy(self, _arguments):
            return json.dumps({
                "sourceType": "structured_policy", "policyMatch": "matched",
                "policies": [{"id": "p", "name": "平安福", "insured": "林先生"}],
                "policyDocuments": [{"policyId": "p", "documentId": "a" * 32}],
            }, ensure_ascii=False)

        def query_member_policies(self, _arguments):
            return json.dumps({
                "sourceType": "structured_policy", "memberMatch": "matched",
                "member": {"id": "m", "name": "林先生"},
                "policies": [{"id": "p", "name": "平安福"}],
                "policyDocuments": [{"policyId": "p", "documentId": "a" * 32}],
            }, ensure_ascii=False)

    question = (
        "林先生的平安福能保障什么？" if tool == "query_named_policy"
        else "林先生需要护理时用哪个保单覆盖费用？"
    )
    arguments = (
        {"policyName": "平安福", "insuredName": "林先生"}
        if tool == "query_named_policy" else {"memberName": "林先生"}
    )
    retriever = EmptyRetriever()
    agent = Agent(
        retriever=retriever, tools=PolicyTools(),
        long_term_memory=UnusedLongTermMemory(),
    )
    model_calls = []

    def model_call(prompt):
        model_calls.append(prompt)
        if len(model_calls) > 1:
            raise AssertionError("The answer model must not run without clause evidence")
        return _baoview_response("tool", tool, arguments, question)

    agent.model_call = model_call
    result = BaoviewPlannerExecutor(agent).run(question)
    assert result.response == BAOVIEW_MISSING_CONTEXT_RESPONSE
    assert retriever.document_scopes == [["a" * 32]]
    assert len(model_calls) == 1
    if tool == "query_named_policy":
        assert agent.memory.get("default") == []
    else:
        assert agent.memory.get("default")[-1]["content"] == result.response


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
    result = BaoviewExecutor(agent).execute([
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
    result = BaoviewExecutor(agent).execute([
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
        "tool": "query_member_policies",
        "input": "林先生名下的保障",
        "arguments": {"memberName": "林先生"}
      }]
    }''')

    step = planner.plan("帮我看看林先生名下有哪些保障")[0]

    assert step.tool == "query_member_policies"
    assert step.arguments == {"memberName": "林先生"}


def test_llm_planner_rejects_unsupported_tool_without_fallback():
    planner = BaoviewPlanner(model_call=lambda prompt: '''{
      "steps": [{"action":"tool","tool":"delete_all_policies","arguments":{},"input":"删除"}]
    }''')

    with pytest.raises(PlanningError):
        planner.plan("查看家庭保险概览")


def test_llm_planner_leaves_contract_clause_question_to_responder():
    planner = Planner(model_call=lambda prompt: '''{
      "steps": [{"action":"respond","tool":null,"arguments":{},"input":"等待期是多少"}]
    }''')

    assert planner.plan("这份合同的等待期是多少？")[0].action == "respond"