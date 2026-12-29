"""Baoview semantic tool planning and policy-safe execution wiring."""

from datetime import date
import json
import math
import re
import time

from .planner import (
    ExecutionResult,
    Executor,
    PlanStep,
    Planner,
    PlannerExecutor,
    TOOL_REGISTRY,
    ToolDefinition,
)
from .structured_logging import record_plan


BAOVIEW_MISSING_CONTEXT_RESPONSE = (
    "没有检索到与当前目标保单明确关联的条款文档，"
    "因此无法确认护理费用或其他合同事项的保障责任和理赔条件。"
)

BAOVIEW_TARGETED_POLICY_TOOLS = frozenset({
    "query_member_policies",
    "query_self_policies",
    "query_related_member_policies",
    "get_target_member_insurance_summary",
    "query_named_policy",
})

BAOVIEW_PLANNER_GUIDANCE = (
    "理解用户问题的语义后，从注册工具中选择最匹配的工具，不要按关键词机械匹配。"
    "家庭整体保单数量、总览、缴费中数量或年度保费使用 get_family_summary；"
    "询问某一个人的保单数量、险种或年度保费汇总时使用 get_target_member_insurance_summary；"
    "targetType 只能为 self、relationship 或 name，并只提供该目标类型对应的参数。"
    "询问当前用户本人的具体保单列表时使用 query_self_policies；"
    "按明确姓名查询具体保单列表时使用 query_member_policies，memberName 必须逐字来自用户原话；"
    "按配偶、子女或父母查询具体保单列表时使用 query_related_member_policies，只传允许的关系类别，"
    "由服务端按已验证 principal 唯一解析。不要编造、传入或推断 memberId、policyId、身份或授权。"
    "询问指定名称的单份保单信息或条款时使用 query_named_policy；policyName 必须逐字来自问题，"
    "用户明确提供被保险人姓名时必须同时传 insuredName，姓名也必须逐字来自问题。"
    "根据语义提取完整姓名，不要依赖姓名与保单名称之间的标点或固定句式；"
    "不要把保单名称内的文字当作被保险人姓名，也不要截取姓名的一部分。"
    "若提及多名被保险人、排除或否定某个目标，或无法确定姓名与保单的关系，先澄清，不要猜测。"
    "用户询问多份保单、对象不明确或无法确认单份目标时先澄清。"
    "若用户目标/意图歧义、工具选择信心不足或目标无法从原话确认，输出 action=clarify 并提出简短问题；"
    "绝不能把不明确的家庭请求默认当成本人查询。"
    "护理、疾病或医疗费用保障问题必须先查询指定保单或对应目标成员的保单，再只结合明确关联到这些保单的检索条款；"
    "没有目标且无法确定对象时先澄清。没有可对应条款时说明无法确认，不得根据险种名称推断承保或理赔。"
    "只有用户询问待缴保费或缴费日期时才使用 get_upcoming_payments。"
    "未指定保单名称的其他合同等待期、除外责任、理赔条件等条款问题选择 respond。"
)


def _validate_baoview_arguments(tool: str, arguments: dict) -> None:
    for name, value in arguments.items():
        if name in {"from", "to", "memberName", "policyType", "relationship", "policyName", "insuredName"}:
            if not isinstance(value, str) or len(value) > 500:
                raise ValueError(f"Invalid {name} argument for {tool}.")
    if "relationship" in arguments and arguments["relationship"] not in {
        "配偶", "子女", "父母",
    }:
        raise ValueError("Invalid family relationship.")
    if tool == "query_named_policy":
        fields = [("policyName", 200), ("insuredName", 60)]
        if any(
            not arguments[name] or arguments[name] != arguments[name].strip()
            or len(arguments[name]) > limit
            for name, limit in fields if name in arguments
        ):
            raise ValueError("Invalid policy name or insured name.")
    if tool == "get_target_member_insurance_summary":
        required_fields = {
            "self": {"targetType"},
            "relationship": {"targetType", "relationship"},
            "name": {"targetType", "memberName"},
        }
        target_type = arguments.get("targetType")
        if not isinstance(target_type, str) or set(arguments) != required_fields.get(target_type):
            raise ValueError("Invalid member summary target.")
        if target_type == "name" and not arguments["memberName"].strip():
            raise ValueError("Member name must not be blank.")
    if tool == "get_upcoming_payments":
        start = date.fromisoformat(arguments["from"])
        end = date.fromisoformat(arguments["to"])
        if end < start or (end - start).days > 366:
            raise ValueError("Payment date range is invalid.")


def _baoview_tool(handler, schema, argument_name=None, user_task_argument=None):
    return ToolDefinition(
        schema=schema,
        handler=handler,
        argument_name=argument_name,
        validate_arguments=_validate_baoview_arguments,
        user_task_argument=user_task_argument,
        execution_context="baoview",
    )


BAOVIEW_TOOL_REGISTRY = {
    **TOOL_REGISTRY,
    "query_policies": _baoview_tool(
        "query_policies",
        {
            "description": "查询 FF 中的结构化保单；可按被保险人、产品、公司或保单号片段筛选。",
            "properties": {"query": "string", "limit": "integer 1-50"},
            "required": ["query"],
        },
    ),
    "query_named_policy": _baoview_tool(
        "query_named_policy",
        {
            "description": "按问题中的保单名称片段唯一匹配单份保单及其已关联条款；如明确提到被保险人姓名，提供 insuredName，不得提供保单 ID。",
            "properties": {
                "policyName": "用户原话中的保单名称或名称片段",
                "insuredName": "用户原话中明确指定的被保险人姓名，可选",
            },
            "required": ["policyName"],
        },
        user_task_argument="targetQuery",
    ),
    "query_member_policies": _baoview_tool(
        "query_member_policies",
        {
            "description": "按用户问题中明确提到的成员姓名查询其具体保单。memberName 只能是用户原话中的目标成员姓名；不要传 memberId。",
            "properties": {
                "memberName": "string",
                "policyType": "string",
                "limit": "integer 1-50",
            },
            "required": ["memberName"],
        },
    ),
    "query_self_policies": _baoview_tool(
        "query_self_policies",
        {
            "description": "查询当前 Baoview 登录用户本人匹配到的全部保单。身份只能由 request-bound delegation 中已验证的 member_id 确定；不要传姓名或 memberId。",
            "properties": {},
            "required": [],
        },
    ),
    "query_related_member_policies": _baoview_tool(
        "query_related_member_policies",
        {
            "description": "按当前已验证家庭成员的关系唯一解析配偶、子女或父母，并查询该成员保单。只传关系类别，不要传姓名或 memberId。",
            "properties": {"relationship": "配偶、子女或父母"},
            "required": ["relationship"],
        },
    ),
    "get_target_member_insurance_summary": _baoview_tool(
        "get_target_member_insurance_summary",
        {
            "description": "查询明确指定的单个成员的保单数量、险种和年度保费汇总，不用于判断承保或理赔。本人用 self，关系用 relationship，明确姓名用 name；不得提供成员 ID。",
            "properties": {
                "targetType": "self、relationship 或 name",
                "relationship": "配偶、子女或父母",
                "memberName": "用户原话中的完整成员姓名",
            },
            "required": ["targetType"],
        },
        user_task_argument="targetQuery",
    ),
    "get_family_summary": _baoview_tool(
        "get_family_summary",
        {
            "description": "查询家庭保单总览、缴费中保单数和年度保费。",
            "properties": {},
            "required": [],
        },
    ),
    "get_family_members": _baoview_tool(
        "get_family_members",
        {
            "description": "查询家庭成员的姓名、关系、当前年龄与职业类别；不返回出生日期。",
            "properties": {},
            "required": [],
        },
    ),
    "get_upcoming_payments": _baoview_tool(
        "get_upcoming_payments",
        {
            "description": "查询指定起止日期内即将到期的保费；日期必须是 YYYY-MM-DD。",
            "properties": {"from": "string date", "to": "string date"},
            "required": ["from", "to"],
        },
    ),
}
BAOVIEW_TOOL_SCHEMAS = {
    name: definition.schema for name, definition in BAOVIEW_TOOL_REGISTRY.items()
}


class PlanningError(RuntimeError):
    """The semantic planner failed; the request must not be executed."""


class BaoviewPolicyTargetResolver:
    """Validate target evidence without using it to route user intent."""

    CLARIFY_TARGET = (
        "请明确要查询哪位家庭成员的保单；如果有多位对象，请分别说明姓名。"
    )

    _RELATIONSHIP_PHRASES = {
        "配偶": (
            "我老婆", "我的老婆", "老婆", "我妻子", "我的妻子", "妻子",
            "我老公", "我的老公", "老公", "我丈夫", "我的丈夫", "丈夫",
            "我配偶", "我的配偶", "配偶", "我爱人", "我的爱人", "爱人",
            "我先生", "我的先生",
        ),
        "子女": (
            "我孩子", "我的孩子", "孩子", "我小孩", "我的小孩", "小孩",
            "我儿子", "我的儿子", "儿子", "我女儿", "我的女儿", "女儿",
            "我子女", "我的子女", "子女",
        ),
        "父母": (
            "我父母", "我的父母", "父母", "我爸", "我爸爸", "我的爸爸",
            "爸爸", "我父亲", "我的父亲", "父亲", "我妈", "我妈妈",
            "我的妈妈", "妈妈", "我母亲", "我的母亲", "母亲",
        ),
    }
    _SELF_REFERENCE = re.compile(
        r"我(?:本人|自己|和|与|有|有哪些|有什么|哪份|名下|"
        r"(?:的)?(?:保单|保险|年度保费|年保费|保费汇总|险种)|"
        r"生病|需要护理|需要住院)|(?:和|与)我(?:自己|本人|生病|需要)|"
        r"本人|自己|for myself|my (?:polic|insurance)",
        re.IGNORECASE,
    )

    @classmethod
    def explicit_self_target(cls, task: str) -> bool:
        text = task.casefold()
        for phrases in cls._RELATIONSHIP_PHRASES.values():
            for phrase in phrases:
                text = text.replace(phrase.casefold(), "")
        return bool(cls._SELF_REFERENCE.search(text))

    @classmethod
    def related_policy_target(cls, task: str):
        normalized = task.casefold()
        selected = [
            relationship
            for relationship, phrases in cls._RELATIONSHIP_PHRASES.items()
            if any(phrase.casefold() in normalized for phrase in phrases)
        ]
        if len(selected) > 1:
            return "ambiguous"
        if selected and cls.explicit_self_target(task):
            return "ambiguous"
        return selected[0] if selected else None

    @staticmethod
    def is_clause_evidence_question(task: str) -> bool:
        normalized = task.casefold()
        return any(
            marker in normalized
            for marker in (
                "护理费用", "护理费", "覆盖费用", "承担费用", "报销", "理赔",
                "保障责任", "能覆盖", "是否保障", "护理时", "需要护理",
                "医疗费用", "医疗费", "治疗费", "住院费", "手术费", "赔付",
                "赔偿", "是否承保", "能否保障", "能保障", "保不保",
                "能不能保", "能否覆盖", "是否覆盖", "医疗保障",
                "coverage for", "cover the cost", "claim",
            )
        )

    @staticmethod
    def explicit_named_target(task: str, name: str) -> bool:
        if not name or name.strip() != name:
            return False
        prefix = r"(?:^|[\s,，。？！?!:：、\"'“”‘’]|请问|查询|查看|看看|关于|帮我查一下|帮我查询)"
        suffix = (
            r"(?=$|[\s,，。？！?!:：、\"'“”‘’]|"
            r"的(?:保单|保险|保障|年度保费|年保费|保费|医疗|重疾|护理)|"
            r"有哪些|有多少|有几|有没有|名下|需要|买了|投保)"
        )
        return bool(re.search(prefix + re.escape(name) + suffix, task, re.IGNORECASE))


class BaoviewPlanner(Planner):
    """Use the LLM as the only Baoview semantic routing entry point."""

    def __init__(self, safety=None, model_call=None, tool_registry=None):
        registry = {**BAOVIEW_TOOL_REGISTRY, **(tool_registry or {})}
        super().__init__(
            safety=safety,
            model_call=model_call,
            tool_registry=registry,
            planning_guidance=BAOVIEW_PLANNER_GUIDANCE,
            include_current_date=True,
        )

    def create_executor(self, agent):
        return BaoviewExecutor(agent, tool_registry=self.tool_registry)

    @staticmethod
    def _clarify(message=None, reason=None):
        return PlanStep(
            "step-1",
            "clarify",
            message or BaoviewPolicyTargetResolver.CLARIFY_TARGET,
            source="target_validation",
            reason=reason,
        )

    def _validate_target_evidence(self, task, steps):
        targeted = [
            step for step in steps
            if step.action == "tool" and step.tool in BAOVIEW_TARGETED_POLICY_TOOLS
        ]
        if len(steps) == 1 and steps[0].action == "clarify":
            return steps
        if (
            BaoviewPolicyTargetResolver.is_clause_evidence_question(task)
            and (not targeted or any(
                step.tool == "get_target_member_insurance_summary" for step in targeted
            ))
        ):
            return [self._clarify()]
        if not targeted:
            return steps
        if len(steps) != 1 or len(targeted) != 1:
            return [self._clarify()]

        step = targeted[0]
        summary_target = (
            step.arguments.get("targetType")
            if step.tool == "get_target_member_insurance_summary" else None
        )
        if step.tool == "query_named_policy":
            if any(value not in task for value in step.arguments.values()):
                return [self._clarify(
                    "请在问题中明确写出保单名称和被保险人姓名。",
                    reason="named_policy_target_not_in_question",
                )]
            remaining = task.replace(step.arguments["policyName"], "")
            if "insuredName" in step.arguments and step.arguments["insuredName"] not in remaining:
                return [self._clarify(
                    "请在保单名称以外明确写出被保险人姓名。",
                    reason="insured_name_only_in_policy_name",
                )]
            if (
                BaoviewPolicyTargetResolver.related_policy_target(remaining) is not None
                or BaoviewPolicyTargetResolver.explicit_self_target(remaining)
                or re.search(
                    r"我的\s*(?:这份|那份)?\s*" + re.escape(step.arguments["policyName"]),
                    task,
                )
                or ("insuredName" not in step.arguments and "我的" in remaining)
            ):
                return [self._clarify(
                    "请只写出这份保单的被保险人姓名，不使用本人或亲属称谓。",
                    reason="named_policy_identity_reference",
                )]
        elif step.tool == "query_member_policies" or summary_target == "name":
            name = step.arguments["memberName"]
            if (
                not BaoviewPolicyTargetResolver.explicit_named_target(task, name)
                or BaoviewPolicyTargetResolver.related_policy_target(task) is not None
            ):
                return [self._clarify(
                    "请在问题中明确写出要查询的成员姓名；我不会推测姓名。"
                )]
        elif step.tool == "query_related_member_policies" or summary_target == "relationship":
            relationship = step.arguments["relationship"]
            if BaoviewPolicyTargetResolver.related_policy_target(task) != relationship:
                return [self._clarify()]
        elif (
            not BaoviewPolicyTargetResolver.explicit_self_target(task)
            or BaoviewPolicyTargetResolver.related_policy_target(task) == "ambiguous"
        ):
            return [self._clarify()]
        return steps

    def plan(self, task: str):
        started = time.perf_counter()
        task = self.safety.validate(task)
        try:
            steps = self._llm_plan(task)
        except Exception as exc:
            record_plan(
                [],
                fallback_reason=f"llm_plan_failed:{type(exc).__name__}",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            raise PlanningError(
                "Baoview semantic planning failed; no tools were executed."
            ) from exc
        steps = self._validate_target_evidence(task, steps)
        record_plan(
            steps,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return steps


class BaoviewExecutor(Executor):
    """Apply Baoview policy and evidence rules to generic execution."""

    execution_context = "baoview"

    def __init__(self, agent, tool_registry=None):
        super().__init__(
            agent,
            tool_registry={**BAOVIEW_TOOL_REGISTRY, **(tool_registry or {})},
        )
        self.clause_evidence_detector = BaoviewPolicyTargetResolver.is_clause_evidence_question

    def _validate_plan(self, steps):
        has_targeted_policy_query = any(
            step.action == "tool" and step.tool in BAOVIEW_TARGETED_POLICY_TOOLS
            for step in steps
        )
        if has_targeted_policy_query and (
            len(steps) != 1 or steps[0].action != "tool"
        ):
            return ExecutionResult(
                response="无法安全确认目标成员的保单信息；请稍后重试。",
                steps=list(steps),
            )

        return None

    def _tool_memory_policy(self, tool):
        return (
            tool != "query_named_policy",
            tool not in BAOVIEW_TARGETED_POLICY_TOOLS,
        )

    def _finalize(self, steps, outputs, session_id, user_task):
        tool_names = {step.tool for step in steps if step.action == "tool"}
        has_self_policy_query = "query_self_policies" in tool_names
        has_named_policy_query = "query_member_policies" in tool_names
        has_member_summary = "get_target_member_insurance_summary" in tool_names
        has_named_single_policy_query = "query_named_policy" in tool_names
        has_targeted_policy_query = bool(tool_names & BAOVIEW_TARGETED_POLICY_TOOLS)
        if has_named_single_policy_query:
            return self._answer_named_policy(steps, outputs, session_id, user_task)

        structured_policy_tools = {
            "query_policies", "query_member_policies", "query_self_policies",
            "query_related_member_policies",
            "get_target_member_insurance_summary",
            "get_family_summary", "get_family_members",
            "get_upcoming_payments"
        }
        has_structured_policy_output = bool(tool_names & structured_policy_tools)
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
                    missing_context_response=BAOVIEW_MISSING_CONTEXT_RESPONSE,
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
                missing_context_response=BAOVIEW_MISSING_CONTEXT_RESPONSE,
            )
        return ExecutionResult(response=response, steps=list(steps), outputs=outputs + [response])


class BaoviewPlannerExecutor(PlannerExecutor):
    """Explicitly wire the semantic Baoview planner and policy workflow."""

    def __init__(self, agent, tool_registry=None):
        registry = {**BAOVIEW_TOOL_REGISTRY, **(tool_registry or {})}
        planner = BaoviewPlanner(
            safety=agent.safety,
            model_call=getattr(agent, "model_call", None),
            tool_registry=registry,
        )
        super().__init__(agent, planner=planner)
