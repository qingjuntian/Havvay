"""Baoview-specific policy intent resolution and planner wiring."""

from datetime import date
import json
import re
from typing import Optional

from .planner import (
    Executor,
    PlanStep,
    Planner,
    PlannerExecutor,
    TOOL_SCHEMAS,
)


BAOVIEW_TOOL_SCHEMAS = {
    **TOOL_SCHEMAS,
    "query_policies": {
        "description": "查询 FF 中的结构化保单；可按被保险人、产品、公司或保单号片段筛选。",
        "properties": {"query": "string", "limit": "integer 1-50"},
        "required": ["query"],
    },
    "query_member_policies": {
        "description": "按用户问题中明确提到的成员姓名查询其具体保单。memberName 只能是用户原话中的目标成员姓名；不要传 memberId。",
        "properties": {
            "memberName": "string",
            "policyType": "string",
            "limit": "integer 1-50",
        },
        "required": ["memberName"],
    },
    "query_self_policies": {
        "description": "查询当前 Baoview 登录用户本人匹配到的全部保单。身份只能由 request-bound delegation 中已验证的 member_id 确定；不要传姓名或 memberId。",
        "properties": {},
        "required": [],
    },
    "query_related_member_policies": {
        "description": "按当前已验证家庭成员的关系唯一解析配偶、子女或父母，并查询该成员保单。只传关系类别，不要传姓名或 memberId。",
        "properties": {"relationship": "配偶、子女或父母"},
        "required": ["relationship"],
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
    "get_upcoming_payments": {
        "description": "查询指定起止日期内即将到期的保费；日期必须是 YYYY-MM-DD。",
        "properties": {"from": "string date", "to": "string date"},
        "required": ["from", "to"],
    },
}

BAOVIEW_PLANNER_GUIDANCE = (
    "先按用户原话识别保单目标：明确姓名优先按该姓名查询；“我老婆/妻子/丈夫/孩子/父母”等关系称谓使用 query_related_member_policies，由 FF 根据已验证 principal 的家庭关系唯一解析；只有明确自指“我/本人/自己/my”才使用 query_self_policies，身份由请求绑定的 Baoview delegation 确定。绝不能用模型猜测或传入的 memberId 覆盖用户目标或签名身份。\n"
    "护理、疾病或医疗费用保障问题必须先查询对应目标成员的保单，再只结合明确关联到这些保单的检索条款；没有目标且无法确定对象时先澄清，不要默认查询当前登录用户。没有可对应条款时说明无法确认，不得根据险种名称推断承保或理赔。\n"
    "只有用户明确询问待缴保费或缴费日期时才使用 get_upcoming_payments；不能将保障/护理费用问题路由为缴费提醒。\n"
    "其他合同等待期、除外责任、理赔条件等条款问题不应交给 FF 结构化保单工具；选择 respond."
)


class BaoviewPolicyTargetResolver:
    """Resolve policy targets from the user's words, never from model-supplied IDs."""

    CLARIFY_TARGET = (
        "请明确要查询哪位家庭成员的保单；如果有多位对象，请分别说明姓名。"
    )

    @staticmethod
    def fallback_policy_type(clause: str) -> str:
        policy_types = (
            "重大疾病保险", "重大疾病险", "重疾保险", "重疾险",
            "住院医疗险", "医疗保险", "医疗险", "定期寿险",
            "终身寿险", "寿险", "意外险", "年金险", "护理险", "防癌险",
        )
        return next((value for value in policy_types if value in clause), "")

    @staticmethod
    def is_self_policy_question(task: str) -> bool:
        normalized = re.sub(
            r"^(?:(?:请问|麻烦|请|帮忙|帮我|查询|查一下|查|列出|告诉我|看看)\s*)+",
            "",
            task.strip(),
            flags=re.IGNORECASE,
        ).casefold()
        nonself_family_reference = re.search(
            r"(?:我|我的)(?:妈妈|母亲|爸爸|父亲|父母|丈夫|妻子|配偶|"
            r"儿子|女儿|孩子|家人|亲人|亲属|家属|女朋友|男朋友|姐姐|妹妹|哥哥|弟弟)",
            normalized,
        )
        self_reference = not nonself_family_reference and any(
            marker in normalized for marker in ("我", "本人", "自己", "my ", "myself")
        )
        coverage_question = any(
            marker in normalized
            for marker in (
                "保单", "保险", "保障", "覆盖", "护理", "生病", "疾病",
                "医疗", "理赔", "报销", "policy", "insurance",
                "coverage", "cover", "care", "nursing", "medical", "ill",
                "hospital", "claim",
            )
        )
        payment_question = any(
            marker in normalized
            for marker in (
                "下个月", "待缴", "缴费", "保费", "upcoming payment",
                "payment due", "premium due",
            )
        )
        return self_reference and coverage_question and not payment_question

    @staticmethod
    def is_clause_evidence_question(task: str) -> bool:
        normalized = task.casefold()
        return any(
            marker in normalized
            for marker in (
                "护理费用", "护理费", "覆盖费用", "承担费用", "报销", "理赔",
                "保障责任", "能覆盖", "是否保障", "护理时", "需要护理",
                "coverage for", "cover the cost", "claim",
            )
        )

    @staticmethod
    def _has_ambiguous_care_target(task: str) -> bool:
        text = re.sub(
            r"^(?:(?:请问|麻烦|请|帮忙|帮我|查询|查一下|查|列出|告诉我|看看)\s*)+",
            "",
            task.strip(),
        )
        care_markers = (
            "需要护理", "护理时", "护理费用", "护理费", "护理保险",
            "护理险", "生病", "患病", "需要照护", "需要住院",
        )
        positions = [
            text.find(marker)
            for marker in care_markers
            if text.find(marker) >= 0
        ]
        if not positions:
            return False
        subject = text[:min(positions)]
        for prefix in ("如果", "假如", "若", "当", "关于", "对于", "针对"):
            if subject.startswith(prefix):
                subject = subject[len(prefix):].strip()
        return any(joiner in subject for joiner in ("和", "与", "及"))

    @staticmethod
    def related_policy_target(task: str) -> Optional[str]:
        normalized = task.casefold()
        relationship_phrases = {
            "配偶": (
                "我老婆", "我的老婆", "我妻子", "我的妻子", "我老公",
                "我的老公", "我丈夫", "我的丈夫", "我配偶", "我的配偶",
                "我爱人", "我的爱人", "我先生", "我的先生",
            ),
            "子女": (
                "我孩子", "我的孩子", "我小孩", "我的小孩", "我儿子",
                "我的儿子", "我女儿", "我的女儿", "我子女", "我的子女",
            ),
            "父母": (
                "我父母", "我的父母", "我爸", "我爸爸", "我的爸爸",
                "我父亲", "我的父亲", "我妈", "我妈妈", "我的妈妈",
                "我母亲", "我的母亲",
            ),
        }
        matches = {
            relationship: [phrase for phrase in phrases if phrase in normalized]
            for relationship, phrases in relationship_phrases.items()
        }
        selected = [
            relationship for relationship, phrases in matches.items() if phrases
        ]
        if not selected:
            family_role = (
                "老婆", "妻子", "老公", "丈夫", "配偶", "孩子", "小孩",
                "儿子", "女儿", "父母", "爸爸", "父亲", "妈妈", "母亲",
            )
            if (
                re.search(
                    r"我.{0,2}(?:和|与).{0,2}(?:" + "|".join(family_role) + r")",
                    normalized,
                )
                and any(
                    marker in normalized
                    for marker in ("保单", "保险", "保障", "覆盖", "护理", "报销", "理赔")
                )
            ):
                return "ambiguous"
            return None
        if len(selected) > 1:
            return "ambiguous"
        if not any(
            marker in normalized
            for marker in (
                "保单", "保险", "保障", "覆盖", "护理", "生病", "疾病",
                "医疗", "理赔", "报销", "policy", "insurance", "coverage",
                "cover", "care", "nursing", "medical", "claim",
            )
        ):
            return None
        remainder = normalized
        for phrase in matches[selected[0]]:
            remainder = remainder.replace(phrase, "")
        for filler in ("我想知道", "我想问", "我想了解", "我想查", "想知道", "想问"):
            remainder = remainder.replace(filler, "")
        if any(joiner in remainder for joiner in ("和", "与", "及")) or any(
            marker in remainder for marker in ("我", "本人", "自己")
        ):
            return "ambiguous"
        return selected[0]

    @classmethod
    def fallback_member_policy_arguments(cls, clause: str) -> Optional[dict]:
        text = re.sub(
            r"^(?:(?:请问|麻烦|请|帮我|查询|查一下|查|列出|告诉我|看看)\s*)+",
            "",
            clause.strip(),
        ).rstrip("？?。！!")
        policy_type = cls.fallback_policy_type(text)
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
        care_markers = (
            "需要护理", "护理时", "护理费用", "护理费", "护理保险",
            "护理险", "生病", "患病", "需要照护", "需要住院",
        )
        care_positions = [
            (text.find(marker), marker)
            for marker in care_markers
            if text.find(marker) >= 0
        ]
        if policy_list_position > 0 and (
            first_question_marker is None or policy_list_position < first_question_marker[0]
        ):
            member_name = text[:policy_list_position].strip(" ，,：:")
            for prefix in ("我想知道", "我想问", "我想查", "想知道", "想问"):
                if member_name.startswith(prefix):
                    member_name = member_name[len(prefix):].strip()
            member_name = member_name.removesuffix("的").strip()
            if policy_type and member_name.endswith(policy_type):
                return None
        elif care_positions:
            marker_position, _marker = min(care_positions, key=lambda match: match[0])
            member_name = text[:marker_position].strip(" ，,：:")
            for prefix in (
                "我的朋友", "我朋友", "我的家人", "我家人", "我想知道",
                "我想问", "想知道", "想问", "如果", "假如", "若", "当",
                "关于", "对于", "针对", "为", "给", "替",
            ):
                if member_name.startswith(prefix):
                    member_name = member_name[len(prefix):].strip()
            for suffix in ("如果", "假如", "若", "当", "在"):
                if member_name.endswith(suffix):
                    member_name = member_name[:-len(suffix)].strip()
            member_name = member_name.removesuffix("的").strip()
            if any(joiner in member_name for joiner in ("和", "与", "及")):
                return None
        elif first_question_marker is None and text.find("保单") > 0:
            member_name = text[:text.find("保单")].strip(" ，,：:")
            for prefix in ("我想知道", "我想问", "我想查", "想知道", "想问"):
                if member_name.startswith(prefix):
                    member_name = member_name[len(prefix):].strip()
            member_name = member_name.removesuffix("的").strip()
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
        if (
            not member_name
            or len(member_name) > 60
            or any(marker in member_name for marker in ("我", "本人", "自己", "你", "他", "她"))
            or any(marker in member_name for marker in (
                "保单", "保险", "保障", "护理", "覆盖", "费用", "报销", "理赔",
                "哪个", "哪份", "哪种", "什么", "谁", "可以", "需要",
                "这个月", "下个月", "之后", "结束", "还有", "保费",
            ))
            or member_name in {
                "家人", "老人", "孩子", "父母", "配偶", "丈夫", "妻子",
                "妈妈", "母亲", "爸爸", "父亲", "儿子", "女儿",
            }
        ):
            return None
        return {"memberName": member_name, "policyType": policy_type, "limit": 50}

    @classmethod
    def resolve(cls, task: str) -> Optional[PlanStep]:
        member_policy_arguments = cls.fallback_member_policy_arguments(task)
        if member_policy_arguments:
            return PlanStep(
                "step-1", "tool", task,
                "query_member_policies", member_policy_arguments,
            )
        if cls._has_ambiguous_care_target(task):
            return PlanStep("step-1", "clarify", cls.CLARIFY_TARGET)
        related_target = cls.related_policy_target(task)
        if related_target == "ambiguous":
            return PlanStep(
                "step-1",
                "clarify",
                "请说明要查询哪位家庭成员的保单；如果是本人，请直接说明“我”或“本人”。",
            )
        if related_target:
            return PlanStep(
                "step-1", "tool", task,
                "query_related_member_policies",
                {"relationship": related_target},
            )
        if cls.is_self_policy_question(task):
            return PlanStep("step-1", "tool", task, "query_self_policies", {})
        if cls.is_clause_evidence_question(task):
            return PlanStep("step-1", "clarify", cls.CLARIFY_TARGET)
        return None


class BaoviewPlanner(Planner):
    """Planner for Baoview policy tools and target-resolution rules."""

    def __init__(self, safety=None, model_call=None):
        super().__init__(
            safety=safety,
            model_call=model_call,
            tool_schemas=BAOVIEW_TOOL_SCHEMAS,
            planning_guidance=BAOVIEW_PLANNER_GUIDANCE,
            include_current_date=True,
        )

    @staticmethod
    def _validate_arguments(tool: str, arguments: dict) -> None:
        Planner._validate_arguments(tool, arguments)
        for name in ("from", "to", "memberName", "policyType", "relationship"):
            if name in arguments and (
                not isinstance(arguments[name], str) or len(arguments[name]) > 500
            ):
                raise ValueError(f"Invalid {name} argument for {tool}.")
        if tool == "get_upcoming_payments":
            start = date.fromisoformat(arguments["from"])
            end = date.fromisoformat(arguments["to"])
            if end < start or (end - start).days > 366:
                raise ValueError("Payment date range is invalid.")

    def _fallback_plan(self, task: str):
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
        for index, clause in enumerate(clauses, start=1):
            normalized = clause.lower()
            member_policy_arguments = (
                BaoviewPolicyTargetResolver.fallback_member_policy_arguments(clause)
            )
            if member_policy_arguments:
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause,
                    "query_member_policies", member_policy_arguments,
                ))
            elif BaoviewPolicyTargetResolver.fallback_policy_type(clause) and any(
                marker in clause for marker in ("有哪些", "有什么", "有哪几份", "有哪几种")
            ):
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause, "query_policies",
                    {
                        "query": BaoviewPolicyTargetResolver.fallback_policy_type(clause),
                        "limit": 50,
                    },
                ))
            elif "calculate" in normalized:
                expression = clause.lower().split("calculate", 1)[-1].strip()
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause, "calc",
                    {"expression": expression},
                ))
            elif any(term in normalized for term in (
                "下个月", "待缴", "缴费提醒", "upcoming payment", "next month",
            )):
                start = date.today().replace(day=1)
                if start.month == 12:
                    start = date(start.year + 1, 1, 1)
                else:
                    start = date(start.year, start.month + 1, 1)
                if start.month == 12:
                    end = date(start.year + 1, 1, 1)
                else:
                    end = date(start.year, start.month + 1, 1)
                steps.append(PlanStep(f"step-{index}", "tool", clause, "get_upcoming_payments", {
                    "from": start.isoformat(),
                    "to": date.fromordinal(end.toordinal() - 1).isoformat(),
                }))
            elif any(term in normalized for term in (
                "家庭保单", "保险概览", "保障概览", "family policy", "insurance summary",
            )):
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause, "get_family_summary", {},
                ))
            elif any(term in normalized for term in (
                "保单", "被保险人", "受益人", "policy", "insured", "beneficiary",
            )):
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause, "query_policies",
                    {"query": clause, "limit": 50},
                ))
            elif any(term in normalized for term in (
                "search", "look up", "find online", "web",
            )):
                steps.append(PlanStep(
                    f"step-{index}", "tool", clause, "search_web",
                    {"query": clause},
                ))
            else:
                steps.append(PlanStep(f"step-{index}", "respond", clause))
        return steps

    def plan(self, task: str):
        task = self.safety.validate(task)
        resolved = BaoviewPolicyTargetResolver.resolve(task)
        if resolved is not None:
            return [resolved]
        if self.model_call is not None:
            try:
                steps = self._llm_plan(task)
                if any(
                    step.action == "tool"
                    and step.tool in {
                        "query_member_policies",
                        "query_self_policies",
                        "query_related_member_policies",
                    }
                    for step in steps
                ):
                    return [PlanStep(
                        "step-1", "clarify",
                        "请明确要查询哪位家庭成员；关系称谓必须能唯一对应到家庭成员。",
                    )]
                return steps
            except (ValueError, TypeError, json.JSONDecodeError, RuntimeError):
                pass
        return self._fallback_plan(task)


class BaoviewExecutor(Executor):
    """Provide Baoview clause-evidence detection to the shared executor."""

    def __init__(self, agent):
        super().__init__(
            agent,
            clause_evidence_detector=(
                BaoviewPolicyTargetResolver.is_clause_evidence_question
            ),
        )


class BaoviewPlannerExecutor(PlannerExecutor):
    """Explicitly wire the Baoview planner and policy workflow."""

    def __init__(self, agent):
        planner = BaoviewPlanner(
            safety=agent.safety,
            model_call=getattr(agent, "model_call", None),
        )
        executor = BaoviewExecutor(agent)
        super().__init__(agent, planner=planner, executor=executor)
