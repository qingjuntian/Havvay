"""LLM-backed planner/executor boundary for controlled tool execution."""

from dataclasses import dataclass, field
from datetime import date
import json
import logging
import re
import time
from typing import Callable, List, Optional

from .safety import SafetyLayer
from .structured_logging import content_fields, log_event, model_stage_context


TOOL_SCHEMAS = {
    "calc": {
        "description": "计算安全数学表达式，arguments.expression 是表达式。",
        "properties": {"expression": "string"},
        "required": ["expression"],
    },
    "search_web": {
        "description": "搜索实时网络资料，arguments.query 是搜索词。",
        "properties": {"query": "string"},
        "required": ["query"],
    },
    "query_policies": {
        "description": "查询 FF 中的结构化保单；可按被保险人、产品、公司或保单号片段筛选。",
        "properties": {"query": "string", "limit": "integer 1-50"},
        "required": ["query"],
    },
    "query_member_policies": {
        "description": "查询某位家庭成员的具体保单清单。询问某成员有哪些保单或某险种时优先使用；memberName 只填成员姓名，不要填整句，可选提供 policyType 筛选险种。",
        "properties": {
            "memberName": "string",
            "memberId": "string",
            "policyType": "string",
            "limit": "integer 1-50",
        },
        "required": ["memberName"],
    },
    "get_family_summary": {
        "description": "查询家庭保单总览、缴费中保单数和年度保费。",
        "properties": {},
        "required": [],
    },
    "get_family_members": {
        "description": "查询家庭成员的姓名、关系、当前年龄与职业类别；不返回出生日期。",
        "properties": {},
        "required": [],
    },
    "get_member_insurance_summary": {
        "description": "按家庭成员 ID 查询该成员的保单数、年度保费和险种。",
        "properties": {"memberId": "string"},
        "required": ["memberId"],
    },
    "get_upcoming_payments": {
        "description": "查询指定起止日期内即将到期的保费；日期必须是 YYYY-MM-DD。",
        "properties": {"from": "string date", "to": "string date"},
        "required": ["from", "to"],
    },
}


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
    rule_id: Optional[str] = None
    reason_available: bool = False


@dataclass
class ExecutionResult:
    """Observable result of executing a plan."""

    response: str
    steps: List[PlanStep] = field(default_factory=list)
    outputs: List[str] = field(default_factory=list)


class Planner:
    """Use an LLM for semantic planning with a safe deterministic fallback."""

    def __init__(self, safety=None, model_call: Optional[Callable[[str], str]] = None):
        self.safety = safety or SafetyLayer()
        self.model_call = model_call

    def _planner_prompt(self, task: str) -> str:
        schemas = json.dumps(TOOL_SCHEMAS, ensure_ascii=False, indent=2)
        return (
            "你是工具规划器。根据用户问题选择需要的工具和结构化参数。\n"
            "不要回答问题，不要编造数据；只输出一个有效 JSON 对象。\n"
            "格式：{\"steps\":[{\"action\":\"tool\",\"tool\":\"工具名\",\"arguments\":{},\"input\":\"原始子任务\"}]}\n"
            "若不需要工具，输出 action=respond、tool=null、arguments={}。\n"
            "合同等待期、除外责任、理赔条件等条款问题不应交给 FF 结构化保单工具；选择 respond。\n"
            "只可使用下面列出的工具，并严格提供所需字段。steps 最多 4 个。\n"
            f"当前日期：{date.today().isoformat()}。\n"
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
        token = model_stage_context.set("planner")
        try:
            payload = self._extract_json(self.model_call(self._planner_prompt(task)))
        finally:
            model_stage_context.reset(token)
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
            self.safety.validate(step_input)
            if not isinstance(arguments, dict):
                raise ValueError("Planner arguments must be an object.")
            if action == "respond":
                if tool not in (None, "none"):
                    raise ValueError("Respond steps cannot select a tool.")
                arguments = {}
                tool = None
            elif action == "tool":
                if tool not in TOOL_SCHEMAS:
                    raise ValueError(f"Unsupported planned tool: {tool}")
                schema = TOOL_SCHEMAS[tool]
                missing = [name for name in schema["required"] if name not in arguments]
                if missing:
                    raise ValueError(f"Missing arguments for {tool}: {missing}")
                if len(arguments) > len(schema["properties"]):
                    raise ValueError(f"Too many arguments for {tool}.")
                if any(name not in schema["properties"] for name in arguments):
                    raise ValueError(f"Unknown argument for {tool}.")
                self._validate_arguments(tool, arguments)
            else:
                raise ValueError(f"Unsupported planned action: {action}")
            reason = raw.get("reason")
            reason = reason.strip()[:500] if isinstance(reason, str) else ""
            steps.append(PlanStep(
                f"step-{index}", action, step_input, tool, arguments,
                source="llm",
                reason=reason or None,
                reason_available=bool(reason),
            ))
        return steps

    @staticmethod
    def _validate_arguments(tool: str, arguments: dict) -> None:
        string_fields = (
            "expression", "query", "from", "to", "memberName", "memberId", "policyType"
        )
        for name in string_fields:
            if name in arguments and (not isinstance(arguments[name], str) or len(arguments[name]) > 500):
                raise ValueError(f"Invalid {name} argument for {tool}.")
        if "limit" in arguments:
            limit = arguments["limit"]
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
                raise ValueError("Invalid limit argument.")
        if tool == "get_upcoming_payments":
            start = date.fromisoformat(arguments["from"])
            end = date.fromisoformat(arguments["to"])
            if end < start or (end - start).days > 366:
                raise ValueError("Payment date range is invalid.")

    @staticmethod
    def _fallback_policy_type(clause: str) -> str:
        policy_types = (
            "重大疾病保险", "重大疾病险", "重疾保险", "重疾险",
            "住院医疗险", "医疗保险", "医疗险", "定期寿险",
            "终身寿险", "寿险", "意外险", "年金险", "护理险", "防癌险",
        )
        return next((value for value in policy_types if value in clause), "")

    @classmethod
    def _fallback_member_policy_arguments(cls, clause: str) -> Optional[dict]:
        text = re.sub(
            r"^(?:(?:请问|麻烦|请|帮我|查询|查一下|查|列出|告诉我|看看)\s*)+",
            "",
            clause.strip(),
        ).rstrip("？?。！!")
        policy_type = cls._fallback_policy_type(text)
        question_markers = (
            "名下有哪些", "名下有什么", "买了哪些", "买了什么", "有哪些",
            "有哪几份", "有哪几种", "有什么", "有几份", "是否有", "有无",
        )
        markers = [
            (text.find(marker), marker)
            for marker in question_markers
            if text.find(marker) >= 0
        ]
        policy_list_position = text.find("的保单")
        first_question_marker = min(markers, key=lambda match: match[0]) if markers else None
        if policy_list_position > 0 and (
            first_question_marker is None or policy_list_position < first_question_marker[0]
        ):
            member_name = text[:policy_list_position].strip(" ，,：:")
            if policy_type and member_name.endswith(policy_type):
                return None
        elif not first_question_marker:
            return None
        else:
            marker_position, _marker = first_question_marker
            type_position = text.find(policy_type) if policy_type else -1
            if type_position >= 0 and type_position < marker_position:
                member_name = text[:type_position].strip(" ，,：:")
                if member_name.endswith("的"):
                    member_name = member_name[:-1].strip()
            else:
                member_name = text[:marker_position].strip(" ，,：:")
                if member_name.endswith("名下"):
                    member_name = member_name[:-2].strip()
        if not member_name or len(member_name) > 60:
            return None
        return {"memberName": member_name, "policyType": policy_type, "limit": 50}

    def _fallback_plan(self, task: str) -> List[PlanStep]:
        clauses = [clause.strip() for clause in re.split(r"\s*,?\s+(?:and then|then)\s+|\n+", task, flags=re.IGNORECASE) if clause.strip()]
        steps = []

        def add_step(index, clause, action, tool=None, arguments=None, *, rule_id, reason):
            steps.append(PlanStep(
                f"step-{index}",
                action,
                clause,
                tool,
                arguments or {},
                source="generic_fallback",
                reason=reason,
                rule_id=rule_id,
                reason_available=True,
            ))

        for index, clause in enumerate(clauses, start=1):
            normalized = clause.lower()
            member_policy_arguments = self._fallback_member_policy_arguments(clause)
            if member_policy_arguments:
                add_step(
                    index, clause, "tool", "query_member_policies",
                    member_policy_arguments,
                    rule_id="member-policy-list",
                    reason="Matched a member name followed by a policy-list question.",
                )
            elif self._fallback_policy_type(clause) and any(
                marker in clause for marker in ("有哪些", "有什么", "有哪几份", "有哪几种")
            ):
                add_step(
                    index, clause, "tool", "query_policies",
                    {"query": self._fallback_policy_type(clause), "limit": 50},
                    rule_id="policy-type-list",
                    reason="Matched a known policy type and a policy-list question.",
                )
            elif "calculate" in normalized:
                expression = clause.lower().split("calculate", 1)[-1].strip()
                add_step(
                    index, clause, "tool", "calc", {"expression": expression},
                    rule_id="calculation-keyword",
                    reason="Matched the deterministic calculation keyword.",
                )
            elif any(term in normalized for term in ("下个月", "待缴", "缴费提醒", "upcoming payment", "next month")):
                start = date.today().replace(day=1)
                if start.month == 12:
                    start = date(start.year + 1, 1, 1)
                else:
                    start = date(start.year, start.month + 1, 1)
                if start.month == 12:
                    end = date(start.year + 1, 1, 1)
                else:
                    end = date(start.year, start.month + 1, 1)
                add_step(
                    index, clause, "tool", "get_upcoming_payments",
                    {
                        "from": start.isoformat(),
                        "to": date.fromordinal(end.toordinal() - 1).isoformat(),
                    },
                    rule_id="upcoming-payments",
                    reason="Matched an upcoming-payment phrase and derived the next calendar month.",
                )
            elif any(term in normalized for term in ("家庭保单", "保险概览", "保障概览", "family policy", "insurance summary")):
                add_step(
                    index, clause, "tool", "get_family_summary", {},
                    rule_id="family-summary",
                    reason="Matched a family insurance overview phrase.",
                )
            elif any(term in normalized for term in ("保单", "被保险人", "受益人", "policy", "insured", "beneficiary")):
                add_step(
                    index, clause, "tool", "query_policies",
                    {"query": clause, "limit": 50},
                    rule_id="general-policy-query",
                    reason="Matched a policy-related term and routed to structured policy search.",
                )
            elif any(term in normalized for term in ("search", "look up", "find online", "web")):
                add_step(
                    index, clause, "tool", "search_web", {"query": clause},
                    rule_id="web-search-keyword",
                    reason="Matched a deterministic web-search phrase.",
                )
            else:
                add_step(
                    index, clause, "respond",
                    rule_id="no-deterministic-tool-rule",
                    reason="No deterministic tool rule matched; route to answer generation.",
                )
        return steps

    def plan(self, task: str) -> List[PlanStep]:
        task = self.safety.validate(task)
        started = time.perf_counter()
        source = "generic_fallback"
        fallback_reason = "llm_not_configured" if self.model_call is None else None
        if self.model_call is not None:
            try:
                steps = self._llm_plan(task)
                source = "llm"
            except (ValueError, TypeError, json.JSONDecodeError, RuntimeError) as exc:
                fallback_reason = type(exc).__name__
                log_event(
                    logging.WARNING,
                    "agent.plan.fallback",
                    source="generic_fallback",
                    fallback_reason=fallback_reason,
                )
                steps = self._fallback_plan(task)
        else:
            steps = self._fallback_plan(task)
        step_summaries = [
            {
                "step_id": step.id,
                "action": step.action,
                "tool": step.tool,
                "source": step.source,
                "rule_id": step.rule_id or "unavailable",
                "reason_available": step.reason_available,
                "reason": step.reason or "unavailable",
                "input_chars": len(step.input),
                "argument_names": sorted(step.arguments),
            }
            for step in steps
        ]
        log_event(
            logging.INFO,
            "agent.plan.completed",
            source=source,
            fallback_reason=fallback_reason or "unavailable",
            step_count=len(steps),
            steps=step_summaries,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return steps


class Executor:
    """Execute planner steps through the existing agent tool/model boundary."""

    def __init__(self, agent, tools=None, safety=None):
        self.agent = agent
        self.tools = tools or agent.tools
        self.safety = safety or agent.safety

    def execute(self, steps: List[PlanStep], session_id: str = "default", user_task: str = None) -> ExecutionResult:
        if not steps:
            raise ValueError("Plan must contain at least one step.")

        outputs = []
        for step in steps:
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
                output = self._execute_tool(step, validated_input)
            elif step.action == "respond":
                output = self.agent.run(validated_input, session_id=session_id)
            else:
                raise ValueError(f"Unsupported plan action: {step.action}")
            outputs.append(output)
            if step.action == "tool":
                memory = getattr(self.agent, "memory", None)
                if memory is not None:
                    memory.add(session_id, validated_input, output)
                long_term_memory = getattr(self.agent, "long_term_memory", None)
                if long_term_memory is not None:
                    long_term_memory.add(session_id, validated_input, output)

        structured_policy_tools = {
            "query_policies", "query_member_policies", "get_family_summary", "get_family_members",
            "get_member_insurance_summary", "get_upcoming_payments"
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
        if has_structured_policy_output and not has_final_response_step:
            structured_outputs = "\n\n".join(
                f"Step {index + 1} ({step.tool}):\n{outputs[index]}"
                for index, step in enumerate(steps)
                if step.action == "tool" and step.tool in structured_policy_tools
            )
            summary_prompt = (
                f"用户问题：{user_task or steps[0].input}\n\n"
                f"以下是 FF 查询到的结构化家庭与保单数据（仅可据此回答）：\n{structured_outputs}\n\n"
                "请用自然、简洁的中文直接回答用户，不要输出 JSON 或工具数据。"
                "指出匹配的保单及其已有保障信息；数据没有给出额度、责任或理赔条件时，明确说明无法从现有资料确认，不得推测或编造；"
                "若成员查询结果为 ambiguous，先请用户选择成员；若无匹配保单，准确说明查询条件和结果，不要把成员未找到说成没有该险种；"
                "若 memberMatch 为 policy_name_only，保单按被保险人姓名匹配但没有成员档案，仍应依据返回的保单清单回答；"
                "涉及具体理赔资格时提醒以正式合同和保险公司核实为准。"
            )
            response = self.agent.run(summary_prompt, session_id=session_id)
            outputs.append(response)
        return ExecutionResult(response=response, steps=list(steps), outputs=outputs)

    def _execute_tool(self, step: PlanStep, validated_input: str) -> str:
        methods = {
            "calc": lambda: self.tools.calc(
                step.arguments.get("expression", validated_input)
            ),
            "search_web": lambda: self.tools.search_web(
                step.arguments.get("query", validated_input)
            ),
            "query_policies": lambda: self.tools.query_policies(step.arguments),
            "query_member_policies": lambda: self.tools.query_member_policies(step.arguments),
            "get_family_summary": lambda: self.tools.get_family_summary(step.arguments),
            "get_family_members": lambda: self.tools.get_family_members(step.arguments),
            "get_member_insurance_summary": lambda: self.tools.get_member_insurance_summary(step.arguments),
            "get_upcoming_payments": lambda: self.tools.get_upcoming_payments(step.arguments),
        }
        method = methods.get(step.tool)
        if method is None:
            log_event(
                logging.ERROR,
                "agent.tool.failed",
                step_id=step.id,
                tool=step.tool or "unavailable",
                status="failed",
                error_type="UnsupportedTool",
                **content_fields("arguments", step.arguments),
            )
            raise ValueError(f"Unsupported tool: {step.tool}")
        started = time.perf_counter()
        log_event(
            logging.INFO,
            "agent.tool.started",
            step_id=step.id,
            tool=step.tool,
            source=step.source,
            **content_fields("arguments", step.arguments),
        )
        try:
            output = method()
        except Exception as exc:
            log_event(
                logging.ERROR,
                "agent.tool.failed",
                step_id=step.id,
                tool=step.tool,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **content_fields("error", str(exc)),
            )
            raise
        failed_result = isinstance(output, str) and bool(re.match(
            r"^\s*(?:.*\b(?:failed|unavailable|error)\b.*)$",
            output,
            re.IGNORECASE,
        ))
        structured_policy_tool = step.tool in {
            "query_policies",
            "query_member_policies",
            "get_family_summary",
            "get_family_members",
            "get_member_insurance_summary",
            "get_upcoming_payments",
        }
        result_fields = (
            {
                "result_available": True,
                "result_chars": len(output),
                "result_logged_by": "baoview.agent.tool.completed",
            }
            if structured_policy_tool and not failed_result
            else content_fields("result", output)
        )
        log_event(
            logging.ERROR if failed_result else logging.INFO,
            "agent.tool.failed" if failed_result else "agent.tool.completed",
            step_id=step.id,
            tool=step.tool,
            status="failed" if failed_result else "completed",
            error_type="ToolResultError" if failed_result else "unavailable",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **result_fields,
        )
        return output


class PlannerExecutor:
    """Convenience facade that exposes both the plan and its result."""

    def __init__(self, agent, planner=None, executor=None):
        self.planner = planner or Planner(
            safety=agent.safety,
            model_call=getattr(agent, "model_call", None),
        )
        self.executor = executor or Executor(agent)

    def run(self, task: str, session_id: str = "default") -> ExecutionResult:
        steps = self.planner.plan(task)
        return self.executor.execute(steps, session_id=session_id, user_task=task)