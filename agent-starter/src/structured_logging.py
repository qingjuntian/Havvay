"""Request-scoped structured logging for Agent operations."""

import contextvars
from contextlib import contextmanager
import json
import logging
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone


request_id_context = contextvars.ContextVar("agent_request_id", default=None)
_metrics_context = contextvars.ContextVar("agent_request_metrics", default=None)
_ff_model_diagnostics_context = contextvars.ContextVar(
    "agent_ff_model_diagnostics", default=None
)
_model_stage_context = contextvars.ContextVar("agent_model_stage", default="answer")
_TOOL_NAMES = frozenset({
    "calc",
    "search_web",
    "query_policies",
    "query_member_policies",
    "get_family_summary",
    "get_family_members",
    "get_member_insurance_summary",
    "get_upcoming_payments",
    "load_skill",
    "list_categories",
    "search_catalog",
    "analyze_collections",
    "analyze_reading_history",
    "recommend_books",
})
logger = logging.getLogger("agent_starter")
_configured = False
_configuration_lock = threading.Lock()


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        fields = getattr(record, "fields", {})
        if not isinstance(fields, dict):
            fields = {}
        payload = {
            "timestamp": datetime.fromtimestamp(
                record.created, timezone.utc
            ).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "service": "agent",
            "environment": os.getenv("AGENT_ENVIRONMENT", os.getenv("ENV", "development")),
            "event": getattr(record, "event", "application.log"),
            "message": record.getMessage(),
        }
        correlation_id = fields.get("request_id") or request_id_context.get()
        if correlation_id:
            payload["request_id"] = correlation_id
        payload.update({key: value for key, value in fields.items() if key != "request_id"})
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging():
    global _configured
    with _configuration_lock:
        if _configured:
            return
        level = os.getenv("AGENT_LOG_LEVEL", os.getenv("LOG_LEVEL", "INFO")).upper()
        if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("AGENT_LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLogFormatter())
        logger.handlers = [handler]
        logger.setLevel(level)
        logger.propagate = False
        _configured = True


def event(level, name, message, **fields):
    correlation_id = request_id_context.get()
    if correlation_id and "request_id" not in fields:
        fields["request_id"] = correlation_id
    logger.log(level, message, extra={"event": name, "fields": fields})


class _RequestMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.tools = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.estimated_cost_usd = 0.0
        self.cost_known = True


@contextmanager
def query_scope(correlation_id, operation, query=None):
    if not isinstance(correlation_id, str) or not re.fullmatch(
        r"[A-Za-z0-9._-]{1,128}", correlation_id
    ):
        correlation_id = None
    request_token = request_id_context.set(correlation_id)
    metrics = _RequestMetrics()
    metrics_token = _metrics_context.set(metrics)
    started = time.perf_counter()
    outcome = {"status": "completed"}
    fields = {"operation": operation}
    if query is not None:
        fields["query"] = query
    event(logging.INFO, "agent.query.started", "Agent query started", **fields)
    try:
        yield outcome
    except Exception:
        outcome["status"] = "failed"
        raise
    finally:
        with metrics.lock:
            cost = metrics.estimated_cost_usd if metrics.cost_known else None
            summary_tools = list(metrics.tools)
            input_tokens = metrics.input_tokens
            output_tokens = metrics.output_tokens
        event(
            logging.INFO if outcome["status"] == "completed" else logging.ERROR,
            "agent.query.completed",
            "Agent query completed",
            operation=operation,
            status=outcome["status"],
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            tool_sequence=summary_tools,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            estimated_cost_usd=cost,
            cost_status="estimated" if cost is not None else "unknown",
        )
        _metrics_context.reset(metrics_token)
        request_id_context.reset(request_token)


@contextmanager
def ff_model_diagnostics_scope(correlation_id, service_id="baoview"):
    state = {
        "request_id": correlation_id,
        "service_id": service_id,
        "call_index": 0,
    }
    token = _ff_model_diagnostics_context.set(state)
    try:
        yield
    finally:
        _ff_model_diagnostics_context.reset(token)


@contextmanager
def model_call_stage(stage):
    token = _model_stage_context.set(stage)
    try:
        yield
    finally:
        _model_stage_context.reset(token)


def begin_ff_model_call(provider, model):
    state = _ff_model_diagnostics_context.get()
    if state is None:
        return None
    state["call_index"] += 1
    return {
        "request_id": state["request_id"],
        "service_id": state["service_id"],
        "model_call_index": state["call_index"],
        "stage": _model_stage_context.get(),
        "provider": provider,
        "model": model,
        "started": time.perf_counter(),
        "input_logged": False,
    }


def log_ff_model_input(call, normalized_input):
    if call is None:
        return
    development = os.getenv(
        "AGENT_ENVIRONMENT", os.getenv("ENV", "development")
    ).strip().lower() == "development"
    fields = {
        key: call[key]
        for key in ("request_id", "model_call_index", "stage", "provider", "model")
    }
    fields["input_chars"] = (
        len(normalized_input)
        if isinstance(normalized_input, str)
        else len(json.dumps(normalized_input, ensure_ascii=False, default=str))
    )
    fields["status"] = "started"
    if development:
        fields["input"] = normalized_input
    service_id = call["service_id"]
    event(
        logging.INFO,
        f"agent.{service_id}.model.request",
        f"{service_id.title()} Agent model request",
        **fields,
    )
    call["input_logged"] = True


def _ff_model_cost(provider, prompt_tokens, completion_tokens):
    input_rate_raw = os.getenv(f"{provider.upper()}_INPUT_COST_PER_1M_TOKENS")
    output_rate_raw = os.getenv(f"{provider.upper()}_OUTPUT_COST_PER_1M_TOKENS")
    try:
        input_rate = float(input_rate_raw) if input_rate_raw is not None else None
        output_rate = float(output_rate_raw) if output_rate_raw is not None else None
    except (TypeError, ValueError):
        input_rate = output_rate = None
    known = (
        input_rate is not None
        and output_rate is not None
        and input_rate >= 0
        and output_rate >= 0
    )
    estimated = (
        (
            prompt_tokens * input_rate + completion_tokens * output_rate
        ) / 1_000_000
        if known
        and isinstance(prompt_tokens, int)
        and isinstance(completion_tokens, int)
        else None
    )
    return input_rate_raw, output_rate_raw, estimated


def complete_ff_model_call(
    call,
    response,
    *,
    finish_reason=None,
    refusal=None,
    usage=None,
    token_source="unavailable",
):
    if call is None:
        return
    prompt_tokens = _usage_field(usage, "prompt_tokens")
    completion_tokens = _usage_field(usage, "completion_tokens")
    if prompt_tokens is None:
        prompt_tokens = 0
    if completion_tokens is None:
        completion_tokens = 0
    input_rate, output_rate, estimated_cost = _ff_model_cost(
        call["provider"], prompt_tokens, completion_tokens
    )
    development = os.getenv(
        "AGENT_ENVIRONMENT", os.getenv("ENV", "development")
    ).strip().lower() == "development"
    response_text = response if isinstance(response, str) else ""
    fields = {
        key: call[key]
        for key in ("request_id", "model_call_index", "stage", "provider", "model")
    }
    fields.update(
        status="succeeded",
        duration_ms=round((time.perf_counter() - call["started"]) * 1000, 2),
        finish_reason=finish_reason,
        output_type=type(response).__name__,
        output_chars=len(response_text),
        refusal_present=refusal is not None,
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        token_source=token_source,
        input_cost_per_1m_tokens=input_rate,
        output_cost_per_1m_tokens=output_rate,
        estimated_cost_usd=estimated_cost,
        cost_status="estimated" if estimated_cost is not None else "unknown",
    )
    if development:
        fields["output"] = response
        fields["refusal"] = refusal
    service_id = call["service_id"]
    event(
        logging.INFO,
        f"agent.{service_id}.model.completed",
        f"{service_id.title()} Agent model call completed",
        **fields,
    )


def fail_ff_model_call(call, error):
    if call is None:
        return
    fields = {
        key: call[key]
        for key in ("request_id", "model_call_index", "stage", "provider", "model")
    }
    fields.update(
        status="failed",
        failure_reason="provider_call_failed",
        error_type=type(error).__name__,
        duration_ms=round((time.perf_counter() - call["started"]) * 1000, 2),
        input_tokens=0,
        output_tokens=0,
        total_tokens=0,
        estimated_cost_usd=None,
        cost_status="unknown",
    )
    service_id = call["service_id"]
    event(
        logging.ERROR,
        f"agent.{service_id}.model.failed",
        f"{service_id.title()} Agent model call failed",
        **fields,
    )


def _result_succeeded(result):
    if isinstance(result, dict):
        return not any(key in result for key in ("error", "errors"))
    if isinstance(result, str):
        return not re.match(
            r"^\s*(?:calculation failed|web search failed|web search is unavailable|"
            r"ff policy (?:tool is unavailable|query failed))\b",
            result,
            re.IGNORECASE,
        )
    return True


def _safe_tool_name(name):
    return name if isinstance(name, str) and name in _TOOL_NAMES else "unknown"


def _record_tool_result(name, result, duration_ms, metrics, index):
    name = _safe_tool_name(name)
    succeeded = _result_succeeded(result)
    status = "succeeded" if succeeded else "failed"
    record = {"index": index, "name": name, "status": status}
    if metrics is not None:
        with metrics.lock:
            metrics.tools[index - 1] = record
    result_size = _result_size(result)
    result_count = _result_count(result)
    event(
        logging.INFO if succeeded else logging.WARNING,
        "agent.tool.completed" if succeeded else "agent.tool.failed",
        "Agent tool execution completed" if succeeded else "Agent tool returned a failure",
        tool_name=name, sequence_index=index, status=status,
        duration_ms=duration_ms, result_size=result_size, result_count=result_count,
    )


def _result_size(result):
    if isinstance(result, bytes):
        return len(result)
    if isinstance(result, str):
        return len(result.encode("utf-8"))
    if isinstance(result, (list, tuple, dict)):
        return len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
    return None


def _result_count(result):
    if isinstance(result, (list, tuple)):
        return len(result)
    if isinstance(result, dict):
        for key in ("results", "books", "items"):
            if isinstance(result.get(key), list):
                return len(result[key])
    return None


def run_tool(name, callback):
    name = _safe_tool_name(name)
    metrics = _metrics_context.get()
    index = None
    if metrics is not None:
        with metrics.lock:
            index = len(metrics.tools) + 1
            metrics.tools.append({"index": index, "name": name, "status": "running"})
    started = time.perf_counter()
    try:
        result = callback()
    except Exception as exc:
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        record = {"index": index, "name": name, "status": "failed"}
        if metrics is not None:
            with metrics.lock:
                metrics.tools[index - 1] = record
        event(
            logging.ERROR, "agent.tool.failed", "Agent tool execution failed",
            tool_name=name, sequence_index=index, status="failed",
            duration_ms=duration_ms, error_type=type(exc).__name__,
        )
        raise
    duration_ms = round((time.perf_counter() - started) * 1000, 2)
    _record_tool_result(name, result, duration_ms, metrics, index)
    return result


def record_tool_result(name, result, duration_ms):
    name = _safe_tool_name(name)
    metrics = _metrics_context.get()
    index = None
    if metrics is not None:
        with metrics.lock:
            index = len(metrics.tools) + 1
            metrics.tools.append({"index": index, "name": name, "status": "running"})
    _record_tool_result(name, result, duration_ms, metrics, index)


def call_model(provider, model, prompt, callback):
    started = time.perf_counter()
    try:
        completion = callback()
    except Exception as exc:
        record_model_call(
            provider=provider, model=model, input_tokens=0, output_tokens=0,
            token_source="unavailable", cache_status="miss",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            estimated_cost_usd=None, status="failed", error_type=type(exc).__name__,
        )
        raise
    usage = getattr(completion, "usage", None)
    input_tokens = _usage_field(usage, "prompt_tokens")
    output_tokens = _usage_field(usage, "completion_tokens")
    token_source = "provider_reported"
    if input_tokens is None or output_tokens is None:
        input_tokens = estimate_text_tokens(json.dumps(prompt, ensure_ascii=False))
        choices = getattr(completion, "choices", None) or []
        message = getattr(choices[0], "message", None) if choices else None
        output = getattr(message, "content", None)
        if not output:
            output = getattr(message, "tool_calls", []) if message is not None else []
        output_tokens = estimate_text_tokens(output)
        token_source = "estimated"
    input_rate = os.getenv(f"{provider.upper()}_INPUT_COST_PER_1M_TOKENS")
    output_rate = os.getenv(f"{provider.upper()}_OUTPUT_COST_PER_1M_TOKENS")
    cost = None
    if input_rate is not None and output_rate is not None:
        cost = (
            input_tokens * float(input_rate) + output_tokens * float(output_rate)
        ) / 1_000_000
    record_model_call(
        provider=provider, model=model, input_tokens=input_tokens,
        output_tokens=output_tokens, token_source=token_source,
        cache_status="miss",
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
        estimated_cost_usd=cost,
    )
    return completion


def _usage_field(usage, name):
    if usage is None:
        return None
    value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
    return int(value) if value is not None else None


def record_model_call(
    *, provider, model, input_tokens, output_tokens, token_source,
    cache_status, duration_ms, estimated_cost_usd, status="succeeded",
    error_type=None,
):
    fields = {
        "provider": provider,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "token_source": token_source,
        "cache_status": cache_status,
        "duration_ms": duration_ms,
        "estimated_cost_usd": estimated_cost_usd,
        "cost_status": "estimated" if estimated_cost_usd is not None else "unknown",
        "status": status,
    }
    if error_type:
        fields["error_type"] = error_type
    event(
        logging.INFO if status == "succeeded" else logging.ERROR,
        "agent.model.call.completed" if status == "succeeded" else "agent.model.call.failed",
        "Agent model call completed" if status == "succeeded" else "Agent model call failed",
        **fields,
    )
    metrics = _metrics_context.get()
    if metrics is not None:
        with metrics.lock:
            metrics.input_tokens += input_tokens or 0
            metrics.output_tokens += output_tokens or 0
            if estimated_cost_usd is None:
                metrics.cost_known = False
            else:
                metrics.estimated_cost_usd += estimated_cost_usd


def estimate_text_tokens(text):
    return max(1, (len(text or "") + 3) // 4) if text else 0
