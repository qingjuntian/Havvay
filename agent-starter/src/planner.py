"""LLM-backed planner/executor boundary for controlled tool execution."""

from dataclasses import dataclass, field
from datetime import date
import json
import logging
import math
import re
import time
from typing import Callable, List, Optional

from .safety import SafetyLayer
from .structured_logging import (
    content_fields,
    development_payload_logging_enabled,
    event,
    model_call_stage,
    record_plan,
    record_step_completed,
    record_step_started,
    run_tool,
)


@dataclass(frozen=True)
class ToolDefinition:
    """Schema and trusted executor binding for one planner-visible tool."""

    schema: dict
    handler: str
    argument_name: Optional[str] = None
    validate_arguments: Optional[Callable[[str, dict], None]] = None
    user_task_argument: Optional[str] = None


TOOL_REGISTRY = {
    "calc": ToolDefinition(
        schema={
            "description": "计算安全数学表达式，arguments.expression 是表达式。",
            "properties": {"expression": "string"},
            "required": ["expression"],
        },
        handler="calc",
        argument_name="expression",
    ),
    "search_web": ToolDefinition(
        schema={
            "description": "搜索实时网络资料，arguments.query 是搜索词。",
            "properties": {"query": "string"},
            "required": ["query"],
        },
        handler="search_web",
        argument_name="query",
    ),
}
TOOL_SCHEMAS = {name: definition.schema for name, definition in TOOL_REGISTRY.items()}


@dataclass(frozen=True)
class PlanStep:
    """One validated action produced by the planner."""

    id: str
    action: str
    input: str
    tool: Optional[str] = None
    arguments: dict = field(default_factory=dict)
    source: str = "unavailable"
    reason: Optional[str] = None


@dataclass
class ExecutionResult:
    """Observable result of executing a plan."""

    response: str
    steps: List[PlanStep] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)


class Planner:
    """Use an LLM for semantic planning with a safe deterministic fallback."""

    def __init__(
        self,
        safety=None,
        model_call: Optional[Callable[[str], str]] = None,
        *,
        tool_schemas=None,
        tool_registry=None,
        planning_guidance: str = "",
        include_current_date: bool = False,
    ):
        self.safety = safety or SafetyLayer()
        self.model_call = model_call
        if tool_registry is not None:
            self.tool_registry = dict(tool_registry)
            self.tool_schemas = {
                name: definition.schema
                for name, definition in self.tool_registry.items()
            }
        else:
            self.tool_schemas = tool_schemas or TOOL_SCHEMAS
            self.tool_registry = {
                name: ToolDefinition(schema=schema, handler=name)
                for name, schema in self.tool_schemas.items()
            }
        self.planning_guidance = planning_guidance
        self.include_current_date = include_current_date

    def _planner_prompt(self, task: str) -> str:
        schemas = json.dumps(self.tool_schemas, ensure_ascii=False, indent=2)
        current_date = (
            f"当前日期：{date.today().isoformat()}。\n"
            if self.include_current_date else ""
        )
        return (
            "你是工具规划器。根据用户问题选择需要的工具和结构化参数。\n"
            "不要回答问题，不要编造数据；只输出一个有效 JSON 对象。\n"
            "格式：{\"steps\":[{\"action\":\"tool\",\"tool\":\"工具名\",\"arguments\":{},\"input\":\"原始子任务\"}]}\n"
            "若不需要工具，输出 action=respond、tool=null、arguments={}；若目标或意图有歧义、"
            "或无法有把握地选择工具，输出 action=clarify、tool=null、arguments={}，"
            "并在 input 中提出简短澄清问题。不要猜测用户本人或家庭成员。\n"
            f"{self.planning_guidance}\n"
            "只可使用下面列出的工具，并严格提供所需字段。steps 最多 4 个。\n"
            f"{current_date}"
            f"可用工具：\n{schemas}\n"
            f"用户问题：\n{task}"
        )

    @staticmethod
    def _extract_json(response: str) -> dict:
        text = response.strip()
        if text.startswith("```\n") and text.endswith("```"):
            text = text[3:-3].strip()
        elif text.startswith("```json") and text.endswith("```"):
            text = text[7:-3].strip()
        return json.loads(text)

    def _llm_plan(self, task: str) -> List[PlanStep]:
        if self.model_call is None:
            raise RuntimeError("LLM planner is not configured.")
        with model_call_stage("planner"):
            planned_response = self.model_call(self._planner_prompt(task))
        payload = self._extract_json(planned_response)
        raw_steps = payload.get("steps")
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 4:
            raise ValueError("Planner must return between one and four steps.")

        steps = []
        for index, raw in enumerate(raw_steps, start=1):
            if not isinstance(raw, dict):
                raise ValueError("Planner step must be an object.")
            action = raw.get("action")
            tool = raw.get("tool")
            arguments = raw.get("arguments", {})
            step_input = str(raw.get("input") or task).strip()
            development = development_payload_logging_enabled()
            event(
                logging.INFO,
                "agent.plan.llm_step",
                "LLM planner step received",
                step_id=f"step-{index}",
                action=(
                    action if development or (
                        isinstance(action, str)
                        and action in {"tool", "respond", "clarify"}
                    ) else "invalid"
                ),
                tool=(
                    tool if development or tool is None or (
                        isinstance(tool, str) and tool in self.tool_registry
                    ) else "unregistered"
                ),
                **content_fields("arguments", arguments),
                **content_fields("step_input", step_input),
            )
            self.safety.validate(step_input)
            if not isinstance(arguments, dict):
                raise ValueError("Planner arguments must be an object.")
            if action in {"respond", "clarify"}:
                if tool not in (None, "none"):
                    raise ValueError(f"{action.title()} steps cannot select a tool.")
                arguments = {}
                tool = None
            elif action == "tool":
                if tool not in self.tool_schemas:
                    raise ValueError(f"Unsupported planned tool: {tool}")
                schema = self.tool_schemas[tool]
                missing = [name for name in schema["required"] if name not in arguments]
                if missing:
                    raise ValueError(f"Missing arguments for {tool}: {missing}")
                if len(arguments) > len(schema["properties"]):
                    raise ValueError(f"Too many arguments for {tool}.")
                if any(name not in schema["properties"] for name in arguments):
                    raise ValueError(f"Unknown argument for {tool}.")
                self._validate_arguments(tool, arguments)
                definition = self.tool_registry[tool]
                if definition.validate_arguments:
                    definition.validate_arguments(tool, arguments)
            else:
                raise ValueError(f"Unsupported planned action: {action}")
            reason = raw.get("reason") or raw.get("rationale")
            steps.append(PlanStep(
                f"step-{index}",
                action,
                step_input,
                tool,
                arguments,
                "llm",
                reason if isinstance(reason, str) and reason.strip() else None,
            ))
        return steps

    @staticmethod
    def _validate_arguments(tool: str, arguments: dict) -> None:
        string_fields = ("expression", "query")
        for name in string_fields:
            if name in arguments and (not isinstance(arguments[name], str) or len(arguments[name]) > 500):
                raise ValueError(f"Invalid {name} argument for {tool}.")
        if "limit" in arguments:
            limit = arguments["limit"]
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
                raise ValueError("Invalid limit argument.")

    def _fallback_plan(self, task: str) -> List[PlanStep]:
        clauses = [
            clause.strip()
            for clause in re.split(
                r"\s*,?\s+(?:and then|then)\s+|\n+",
                task,
                flags=re.IGNORECASE,
            )
            if clause.strip()
        ]
        steps = []

        def add(index, action, clause, tool=None, arguments=None, reason=None):
            steps.append(PlanStep(
                f"step-{index}",
                action,
                clause,
                tool,
                arguments or {},
                "fallback_rule",
                reason,
            ))

        for index, clause in enumerate(clauses, start=1):
            normalized = clause.lower()
            if "calculate" in normalized:
                expression = clause.lower().split("calculate", 1)[-1].strip()
                add(index, "tool", clause, "calc", {"expression": expression},
                    "matched_rule:calculate_keyword")
            elif any(term in normalized for term in ("search", "look up", "find online", "web")):
                add(index, "tool", clause, "search_web", {"query": clause},
                    "matched_rule:web_search_keyword")
            else:
                add(index, "respond", clause, reason="no_fallback_rule_matched")
        return steps

    def plan(self, task: str) -> List[PlanStep]:
        started = time.perf_counter()
        task = self.safety.validate(task)
        fallback_reason = None
        if self.model_call is not None:
            try:
                steps = self._llm_plan(task)
            except (ValueError, TypeError, json.JSONDecodeError, RuntimeError) as exc:
                fallback_reason = f"llm_plan_failed:{type(exc).__name__}"
                steps = self._fallback_plan(task)
        else:
            fallback_reason = "llm_planner_not_configured"
            steps = self._fallback_plan(task)
        record_plan(
            steps,
            fallback_reason=fallback_reason,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return steps


class Executor:
    """Execute planner steps through the existing agent tool/model boundary."""

    def __init__(
        self,
        agent,
        tools=None,
        safety=None,
        clause_evidence_detector=None,
        tool_registry=None,
    ):
        self.agent = agent
        self.tools = tools or agent.tools
        self.safety = safety or agent.safety
        self.clause_evidence_detector = clause_evidence_detector
        self.tool_registry = {**TOOL_REGISTRY, **(tool_registry or {})}

    def execute(self, steps: List[PlanStep], session_id: str = "default", user_task: str = None) -> ExecutionResult:
        if not steps:
            raise ValueError("Plan must contain at least one step.")
        clarifications = [step for step in steps if step.action == "clarify"]
        if clarifications:
            return ExecutionResult(
                response=clarifications[0].input,
                steps=clarifications[:1],
            )
        has_self_policy_query = any(
            step.action == "tool" and step.tool == "query_self_policies"
            for step in steps
        )
        has_named_policy_query = any(
            step.action == "tool" and step.tool == "query_member_policies"
            for step in steps
        )
        has_related_policy_query = any(
            step.action == "tool" and step.tool == "query_related_member_policies"
            for step in steps
        )
        has_member_summary = any(
            step.action == "tool" and step.tool == "get_target_member_insurance_summary"
            for step in steps
        )
        has_named_single_policy_query = any(
            step.action == "tool" and step.tool == "query_named_policy"
            for step in steps
        )
        has_targeted_policy_query = (
            has_self_policy_query
            or has_named_policy_query
            or has_related_policy_query
            or has_member_summary
            or has_named_single_policy_query
        )
        if has_targeted_policy_query and (
            len(steps) != 1 or steps[0].action != "tool"
        ):
            return ExecutionResult(
                response="无法安全确认目标成员的保单信息；请稍后重试。",
                steps=list(steps),
            )

        outputs = []
        for step in steps:
            started = time.perf_counter()
            record_step_started(step)
            try:
                validated_input = self.safety.validate(step.input)
                if step.action == "respond" and outputs:
                    if len(outputs) == 1:
                        previous_outputs = outputs[0]
                    else:
                        previous_outputs = "\n\n".join(
                            f"Step {index + 1} ({steps[index].tool or steps[index].action}):\n{output}"
                            for index, output in enumerate(outputs)
                        )
                    validated_input = (
                        f"{validated_input}\n\n"
                        f"Previous step output:\n{previous_outputs}"
                    )
                if step.action == "tool":
                    output = run_tool(
                        step.tool,
                        lambda: self._execute_tool(step, validated_input, user_task),
                        arguments=step.arguments,
                    )
                elif step.action == "respond":
                    output = self.agent.run(validated_input, session_id=session_id)
                else:
                    raise ValueError(f"Unsupported plan action: {step.action}")
                record_step_completed(
                    step,
                    "succeeded",
                    round((time.perf_counter() - started) * 1000, 2),
                    output=output,
                )
            except Exception as exc:
                record_step_completed(
                    step,
                    "failed",
                    round((time.perf_counter() - started) * 1000, 2),
                    error_type=type(exc).__name__,
                )
                raise
            outputs.append(output)
            if step.action == "tool":
                memory = getattr(self.agent, "memory", None)
                if memory is not None and step.tool != "query_named_policy":
                    memory.add(session_id, validated_input, output)
                long_term_memory = getattr(self.agent, "long_term_memory", None)
                if long_term_memory is not None and step.tool not in {
                    "query_self_policies",
                    "query_member_policies",
                    "query_related_member_policies",
                    "get_target_member_insurance_summary",
                    "query_named_policy",
                }:
                    long_term_memory.add(session_id, validated_input, output)

        if has_named_single_policy_query:
            return self._answer_named_policy(steps, outputs, session_id, user_task)

        structured_policy_tools = {
            "query_policies", "query_member_policies", "query_self_policies",
            "query_related_member_policies",
            "get_target_member_insurance_summary",
            "get_family_summary", "get_family_members",
            "get_upcoming_payments"
        }
        has_structured_policy_output = any(
            step.action == "tool" and step.tool in structured_policy_tools
            for step in steps
        )
        has_final_response_step = steps[-1].action == "respond"
        response = (
            outputs[-1]
            if has_final_response_step
            else outputs[0] if len(outputs) == 1 else "\n\n".join(outputs)
        )
        targeted_policy_payload = None
        retrieval_document_ids = None
        requires_clause_context = bool(
            self.clause_evidence_detector
            and self.clause_evidence_detector(user_task or steps[0].input)
        )
        if has_targeted_policy_query:
            try:
                targeted_policy_payload = json.loads(outputs[0])
            except (TypeError, json.JSONDecodeError):
                targeted_policy_payload = None
            if (
                not isinstance(targeted_policy_payload, dict)
                or targeted_policy_payload.get("sourceType") != "structured_policy"
            ):
                return ExecutionResult(
                    response="暂时无法安全查询目标成员的保单；请稍后重试。",
                    steps=list(steps),
                    outputs=outputs,
                )
            member_match = targeted_policy_payload.get("memberMatch")
            if has_self_policy_query:
                valid_matches = {"matched"}
            elif has_named_policy_query:
                valid_matches = {"matched", "policy_name_only"}
            else:
                valid_matches = {"matched"}
            if member_match not in valid_matches:
                if has_self_policy_query and member_match == "ambiguous":
                    message = (
                        "当前登录身份无法唯一匹配到家庭成员，因此没有查询或展示任何成员保单。"
                        "请先完成身份关联，或明确说明要查询哪位成员。"
                    )
                elif has_self_policy_query and member_match in {
                    "linked", "not_found", "unmatched",
                }:
                    message = (
                        "当前登录身份尚未可靠匹配到家庭成员，因此无法安全查询本人保单。"
                        "请先完成身份关联。"
                    )
                else:
                    message = None
                messages = {
                    "ambiguous": (
                        "关系称谓或姓名匹配到多个家庭成员，未查询任何人的保单。"
                        "请明确说明要查询成员的姓名。"
                    ),
                    "linked": "当前登录身份尚未唯一关联到家庭成员，因此无法安全查询本人保单。请先完成身份关联。",
                    "not_found": (
                        "没有找到与用户指定目标对应的家庭成员或保单，"
                        "未改查当前登录用户或其他成员。请核对姓名或关系称谓。"
                    ),
                    "unmatched": "当前登录身份尚未匹配到家庭成员，因此无法安全查询本人保单。请先完成身份关联。",
                }
                return ExecutionResult(
                    response=message or messages.get(
                        str(member_match),
                        "无法安全确认目标成员的保单；请先明确目标或完成身份关联。",
                    ),
                    steps=list(steps),
                    outputs=outputs,
                )
            if has_member_summary:
                member = targeted_policy_payload.get("member")
                if (
                    not isinstance(member, dict)
                    or not member.get("id")
                    or not isinstance(member.get("name"), str)
                    or not member["name"].strip()
                    or not isinstance(member.get("policyCount"), int)
                    or isinstance(member.get("policyCount"), bool)
                    or member["policyCount"] < 0
                    or not isinstance(member.get("annualPremium"), (int, float))
                    or isinstance(member.get("annualPremium"), bool)
                    or (
                        isinstance(member["annualPremium"], float)
                        and not math.isfinite(member["annualPremium"])
                    )
                    or member["annualPremium"] < 0
                    or not isinstance(member.get("policyTypes"), list)
                    or any(not isinstance(item, str) for item in member["policyTypes"])
                ):
                    return ExecutionResult(
                        response="暂时无法安全核实目标成员的保险汇总；请稍后重试。",
                        steps=list(steps),
                        outputs=outputs,
                    )
                if requires_clause_context:
                    return ExecutionResult(
                        response="保险汇总不能确认保障责任，请明确需要查询的保单条款。",
                        steps=list(steps),
                        outputs=outputs,
                    )
                types = "、".join(item for item in member["policyTypes"] if item) or "未记录"
                response = (
                    f"{member['name']}的保险汇总：保单数量：{member['policyCount']}；"
                    f"年度保费：{member['annualPremium']}；险种：{types}。"
                    "此汇总不能确认具体保障或理赔条件。"
                )
                return ExecutionResult(
                    response=response,
                    steps=list(steps),
                    outputs=outputs + [response],
                )
            elif not isinstance(targeted_policy_payload.get("policies"), list):
                return ExecutionResult(
                    response="暂时无法安全核实目标成员的保单；请稍后重试。",
                    steps=list(steps),
                    outputs=outputs,
                )
            if member_match == "matched" and (
                not isinstance(targeted_policy_payload.get("member"), dict)
                or not targeted_policy_payload["member"].get("id")
            ):
                return ExecutionResult(
                    response="暂时无法安全核实目标成员的保单；请稍后重试。",
                    steps=list(steps),
                    outputs=outputs,
                )
            policy_ids = {
                str(policy.get("id") or "")
                for policy in targeted_policy_payload.get("policies", [])
                if isinstance(policy, dict) and policy.get("id")
            }
            policy_documents = targeted_policy_payload.get("policyDocuments")
            if not isinstance(policy_documents, list):
                policy_documents = []
            retrieval_document_ids = list(dict.fromkeys(
                str(document.get("documentId"))
                for document in policy_documents
                if isinstance(document, dict)
                and document.get("policyId") in policy_ids
                and re.fullmatch(
                    r"[0-9a-f]{32}",
                    str(document.get("documentId") or ""),
                )
            ))
            if requires_clause_context and not retrieval_document_ids:
                target_label = "本人" if has_self_policy_query else "目标成员"
                response = (
                    f"当前没有与{target_label}保单关联且已索引的条款文档，"
                    "因此无法确认哪份保单承担护理费用或相关给付条件。"
                )
                outputs.append(response)
                return ExecutionResult(
                    response=response,
                    steps=list(steps),
                    outputs=outputs,
                )
        if has_structured_policy_output and not has_final_response_step:
            structured_outputs = "\n\n".join(
                f"Step {index + 1} ({step.tool}):\n{outputs[index]}"
                for index, step in enumerate(steps)
                if step.action == "tool" and step.tool in structured_policy_tools
            )
            summary_prompt = (
                f"用户问题：{user_task or steps[0].input}\n\n"
                f"以下是 FF 查询到的结构化家庭与保单数据：\n{structured_outputs}\n\n"
                "请用自然、简洁的中文直接回答用户，不要输出 JSON 或工具数据。"
                "结构化数据只用于确认本次查询目标与保单；涉及护理、疾病或医疗费用保障时，只能结合服务端检索到且明确关联到目标保单的条款证据，不能把其他文档作为目标成员的合同证据。"
                "若没有关联文档或检索不到条款，明确说明无法确认。"
                "没有可对应条款时明确说明无法确认，不得从险种名称推断承保或理赔；数据没有给出额度、责任或理赔条件时，不得推测或编造；"
                "本人查询结果为 ambiguous、unmatched、linked 或 not_found 时，不得改用模型猜测的姓名/memberId 查询或透露其他成员的保单；请用户明确成员或说明当前登录身份无法唯一匹配；"
                "若明确成员查询结果为 ambiguous，先请用户选择成员；若无匹配保单，准确说明查询条件和结果，不要把成员未找到说成没有该险种；"
                "若 memberMatch 为 policy_name_only，保单按被保险人姓名匹配但没有成员档案，仍应依据返回的保单清单回答；"
                "涉及具体理赔资格时提醒以正式合同和保险公司核实为准。"
            )
            if has_targeted_policy_query:
                response = self.agent.run(
                    summary_prompt,
                    session_id=session_id,
                    retrieval_document_ids=(
                        retrieval_document_ids if requires_clause_context else []
                    ),
                    use_long_term_memory=False,
                    require_retrieval_context=requires_clause_context,
                )
            else:
                response = self.agent.run(summary_prompt, session_id=session_id)
            outputs.append(response)
        return ExecutionResult(response=response, steps=list(steps), outputs=outputs)

    def _answer_named_policy(self, steps, outputs, session_id, user_task):
        try:
            payload = json.loads(outputs[0])
        except (TypeError, json.JSONDecodeError):
            payload = None
        failure = "暂时无法安全查询指定保单，请稍后重试。"
        if not isinstance(payload, dict) or payload.get("sourceType") != "structured_policy":
            return ExecutionResult(response=failure, steps=list(steps), outputs=outputs)
        match = payload.get("policyMatch")
        if match == "ambiguous":
            return ExecutionResult(
                response="无法唯一确定目标保单或被保险人，请在同一个问题中写明更完整的保单名称和被保险人姓名；若仍有多份，请在保单列表中核对。",
                steps=list(steps), outputs=outputs,
            )
        if match == "not_found":
            return ExecutionResult(
                response="没有找到匹配的保单，请核对保单名称和被保险人姓名。",
                steps=list(steps), outputs=outputs,
            )
        policies = payload.get("policies")
        documents = payload.get("policyDocuments")
        if (
            match != "matched" or not isinstance(policies, list) or len(policies) != 1
            or not isinstance(policies[0], dict) or not isinstance(documents, list)
        ):
            return ExecutionResult(response=failure, steps=list(steps), outputs=outputs)
        policy = policies[0]
        name = policy.get("name")
        policy_id = policy.get("id")
        insured = policy.get("insured")
        expected = steps[0].arguments
        if (
            not isinstance(name, str) or expected["policyName"].casefold() not in name.casefold()
            or not isinstance(policy_id, str) or not policy_id
            or not isinstance(insured, str)
            or ("insuredName" in expected
                and insured.strip().casefold() != expected["insuredName"].strip().casefold())
        ):
            return ExecutionResult(response=failure, steps=list(steps), outputs=outputs)
        document_ids = list(dict.fromkeys(
            document["documentId"] for document in documents
            if isinstance(document, dict) and document.get("policyId") == policy_id
            and isinstance(document.get("documentId"), str)
            and re.fullmatch(r"[0-9a-f]{32}", document["documentId"])
        ))
        if not document_ids:
            frequency = {
                "yearly": "每年", "half-yearly": "每半年",
                "quarterly": "每季度", "monthly": "每月",
            }.get(policy.get("frequency"), "缴费频率未填写")
            premium = policy.get("premium")
            premium_text = (
                f"；每期保费：{premium}（{frequency}）"
                if isinstance(premium, (int, float)) and not isinstance(premium, bool)
                and math.isfinite(premium) else ""
            )
            response = (
                f"找到保单“{name}”（被保险人：{insured or '未填写'}"
                f"；保险公司：{policy.get('company') or '未填写'}{premium_text}）。"
                "但没有关联已索引的条款，无法确认条款内容或保障责任。"
            )
        else:
            prompt = (
                f"用户问题：{user_task}\n\n"
                f"服务端确认的唯一保单：{json.dumps(policy, ensure_ascii=False)}\n\n"
                "只根据与该保单关联的检索条款回答；不要根据保单名称或险种推断保障或理赔。"
                "未检索到足够条款证据时明确说明无法确认，并提醒以正式合同和保险公司核实为准。"
            )
            response = self.agent.run(
                prompt, session_id=session_id, retrieval_document_ids=document_ids,
                use_long_term_memory=False, require_retrieval_context=True,
                use_session_memory=False,
            )
        return ExecutionResult(response=response, steps=list(steps), outputs=outputs + [response])

    def _execute_tool(self, step, validated_input, user_task=None):
        definition = self.tool_registry.get(step.tool)
        if definition is None:
            raise ValueError(f"Unsupported tool: {step.tool}")
        handler = getattr(self.tools, definition.handler, None)
        if not callable(handler):
            raise ValueError(f"Tool handler is not available: {step.tool}")
        if definition.argument_name:
            argument = step.arguments.get(definition.argument_name, validated_input)
            return handler(argument)
        arguments = step.arguments
        if definition.user_task_argument:
            if not user_task or definition.user_task_argument in arguments:
                raise ValueError("Original user task is required for this tool.")
            arguments = {**arguments, definition.user_task_argument: user_task}
        return handler(arguments)


class PlannerExecutor:
    """Convenience facade that exposes both the plan and its result."""

    def __init__(self, agent, planner=None, executor=None):
        self.planner = planner or Planner(
            safety=agent.safety,
            model_call=getattr(agent, "model_call", None),
        )
        self.executor = executor or Executor(
            agent,
            tool_registry=self.planner.tool_registry,
        )

    def run(self, task: str, session_id: str = "default") -> ExecutionResult:
        steps = self.planner.plan(task)
        return self.executor.execute(steps, session_id=session_id, user_task=task)