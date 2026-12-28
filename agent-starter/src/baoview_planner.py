"""Baoview semantic tool planning and policy-safe execution wiring."""

from datetime import date
import json
import re
import time

from .planner import (
    Executor,
    PlanStep,
    Planner,
    PlannerExecutor,
    TOOL_REGISTRY,
    ToolDefinition,
)
from .structured_logging import record_plan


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

    @staticmethod
    def explicit_insured_target(task: str, name: str) -> bool:
        prefix = (
            r"(?:^|[\s,，。？！?!:：、\"'“”‘’]|请问|查询|查看|看看|关于|"
            r"帮我查一下|帮我查询|被保险人(?:是|为)?|我老婆|我妻子|我老公|我丈夫)"
        )
        suffix = r"(?=$|[\s,，。？！?!:：、\"'“”‘’]|的|投保|被保|购买|买的|名下|有没有)"
        return bool(re.search(prefix + re.escape(name) + suffix, task))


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

    @staticmethod
    def _clarify(message=None):
        return PlanStep(
            "step-1",
            "clarify",
            message or BaoviewPolicyTargetResolver.CLARIFY_TARGET,
            source="target_validation",
        )

    def _validate_target_evidence(self, task, steps):
        targeted_tools = {
            "query_member_policies",
            "query_self_policies",
            "query_related_member_policies",
            "get_target_member_insurance_summary",
            "query_named_policy",
        }
        targeted = [
            step for step in steps
            if step.action == "tool" and step.tool in targeted_tools
        ]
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
                return [self._clarify("请在问题中明确写出保单名称和被保险人姓名。")]
            if (
                "insuredName" in step.arguments
                and not BaoviewPolicyTargetResolver.explicit_insured_target(
                    task, step.arguments["insuredName"]
                )
            ):
                return [self._clarify("请写出完整的被保险人姓名。")]
            remaining = task.replace(step.arguments["policyName"], "")
            if "insuredName" not in step.arguments and (
                BaoviewPolicyTargetResolver.related_policy_target(remaining) is not None
                or re.search(r"我的|我本人|我自己", remaining)
            ):
                return [self._clarify("请写出这份保单的被保险人姓名。")]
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
    """Provide Baoview policy registry and clause-evidence handling."""

    def __init__(self, agent, tool_registry=None):
        super().__init__(
            agent,
            clause_evidence_detector=(
                BaoviewPolicyTargetResolver.is_clause_evidence_question
            ),
            tool_registry={**BAOVIEW_TOOL_REGISTRY, **(tool_registry or {})},
        )


class BaoviewPlannerExecutor(PlannerExecutor):
    """Explicitly wire the semantic Baoview planner and policy workflow."""

    def __init__(self, agent, tool_registry=None):
        registry = {**BAOVIEW_TOOL_REGISTRY, **(tool_registry or {})}
        planner = BaoviewPlanner(
            safety=agent.safety,
            model_call=getattr(agent, "model_call", None),
            tool_registry=registry,
        )
        executor = BaoviewExecutor(agent, tool_registry=registry)
        super().__init__(agent, planner=planner, executor=executor)
