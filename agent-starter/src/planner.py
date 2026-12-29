"""LLM-backed planner/executor boundary for controlled tool execution."""

from dataclasses import dataclass, field
from datetime import date
import json
import logging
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
    execution_context: Optional[str] = None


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

    def create_executor(self, agent):
        return Executor(agent, tool_registry=self.tool_registry)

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

    execution_context = None

    def __init__(
        self,
        agent,
        tools=None,
        safety=None,
        tool_registry=None,
    ):
        self.agent = agent
        self.tools = tools or agent.tools
        self.safety = safety or agent.safety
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
        validation_result = self._validate_plan(steps)
        if validation_result is not None:
            return validation_result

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
                self._record_tool_memory(step, validated_input, output, session_id)

        return self._finalize(steps, outputs, session_id, user_task)

    def _validate_plan(self, steps):
        return None

    def _tool_memory_policy(self, tool):
        return True, True

    def _record_tool_memory(self, step, validated_input, output, session_id):
        use_session_memory, use_long_term_memory = self._tool_memory_policy(step.tool)
        memory = getattr(self.agent, "memory", None)
        if memory is not None and use_session_memory:
            memory.add(session_id, validated_input, output)
        long_term_memory = getattr(self.agent, "long_term_memory", None)
        if long_term_memory is not None and use_long_term_memory:
            long_term_memory.add(session_id, validated_input, output)

    def _finalize(self, steps, outputs, session_id, user_task):
        response = (
            outputs[-1] if steps[-1].action == "respond"
            else outputs[0] if len(outputs) == 1 else "\n\n".join(outputs)
        )
        return ExecutionResult(response=response, steps=list(steps), outputs=outputs)

    def _execute_tool(self, step, validated_input, user_task=None):
        definition = self.tool_registry.get(step.tool)
        if definition is None:
            raise ValueError(f"Unsupported tool: {step.tool}")
        if (
            definition.execution_context is not None
            and definition.execution_context != self.execution_context
        ):
            raise ValueError(f"Tool {step.tool} requires its registered execution context.")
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
        if executor is not None:
            self.executor = executor
        elif hasattr(self.planner, "create_executor"):
            self.executor = self.planner.create_executor(agent)
        else:
            self.executor = Executor(agent, tool_registry=self.planner.tool_registry)

    def run(self, task: str, session_id: str = "default") -> ExecutionResult:
        steps = self.planner.plan(task)
        return self.executor.execute(steps, session_id=session_id, user_task=task)