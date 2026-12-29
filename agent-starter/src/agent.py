"""Agent skeleton: orchestrates retriever + tools + model calls."""

from collections import OrderedDict
from threading import Lock
from typing import Optional, Callable, List
import hashlib
import logging
import math
import os
import time

from dotenv import load_dotenv
from openai import OpenAI

from .retriever import Retriever
from .memory import SessionMemory, LongTermMemory
from .safety import SafetyLayer
from .tools import Tools
from .model_provider import resolve_model_provider
from .structured_logging import (
    begin_ff_model_call,
    complete_ff_model_call,
    content_fields,
    fail_ff_model_call,
    log_event,
    log_ff_model_input,
    model_call_stage,
    model_stage_context,
    record_model_call,
    run_tool,
)

load_dotenv()


class Agent:
    def __init__(self, retriever=None, tools=None, memory=None, safety=None, long_term_memory=None):
        self.retriever = retriever or Retriever()
        self.tools = tools or Tools()
        self.memory = memory or SessionMemory()
        self.long_term_memory = long_term_memory or LongTermMemory()
        self.safety = safety or SafetyLayer()
        self.last_usage = self._empty_usage()
        self.last_usage_token_source = "unavailable"
        self._last_model_input = None
        self._response_cache = OrderedDict()
        self._cache_lock = Lock()

    @staticmethod
    def _empty_usage():
        return {
            "provider": None,
            "model": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "estimated_cost_usd": 0.0,
            "cache_hit": False,
        }

    def new_request(self):
        request_agent = Agent(
            retriever=self.retriever,
            tools=self.tools,
            memory=self.memory,
            safety=self.safety,
            long_term_memory=self.long_term_memory,
        )
        request_agent._response_cache = self._response_cache
        request_agent._cache_lock = self._cache_lock
        return request_agent

    @staticmethod
    def _estimated_tokens(text: str) -> int:
        return max(1, math.ceil(len(text or "") / 4)) if text else 0

    def _cache_settings(self):
        ttl = max(0.0, float(os.getenv("AGENT_CACHE_TTL_SECONDS", "300")))
        max_entries = max(0, int(os.getenv("AGENT_CACHE_MAX_ENTRIES", "256")))
        return ttl, max_entries

    def _cache_key(self, prompt: str) -> str:
        value = f"{self._provider()}:{self._model_name()}:{prompt}"
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def _cached_response(self, prompt: str):
        ttl, max_entries = self._cache_settings()
        if not ttl or not max_entries:
            return None
        key = self._cache_key(prompt)
        now = time.monotonic()
        with self._cache_lock:
            entry = self._response_cache.get(key)
            if entry is None:
                return None
            created, response, usage = entry
            if now - created >= ttl:
                self._response_cache.pop(key, None)
                return None
            self._response_cache.move_to_end(key)
            return response, usage

    def _cache_response(self, prompt: str, response: str):
        ttl, max_entries = self._cache_settings()
        if not ttl or not max_entries:
            return
        key = self._cache_key(prompt)
        with self._cache_lock:
            self._response_cache[key] = (time.monotonic(), response, dict(self.last_usage))
            self._response_cache.move_to_end(key)
            while len(self._response_cache) > max_entries:
                self._response_cache.popitem(last=False)

    @staticmethod
    def _usage_value(usage, name: str) -> int:
        if usage is None:
            return 0
        value = getattr(usage, name, None)
        if value is None and isinstance(usage, dict):
            value = usage.get(name)
        return int(value or 0)

    @staticmethod
    def _is_follow_up(prompt: str, history) -> bool:
        if not history:
            return False
        normalized = prompt.lower().strip()
        follow_up_phrases = (
            "better approach",
            "another approach",
            "another way",
            "what about",
            "what if",
            "why",
            "how about",
            "can you explain",
            "continue",
            "more details",
        )
        return len(normalized.split()) <= 12 and any(
            phrase in normalized for phrase in follow_up_phrases
        )

    def _build_client(self):
        config = resolve_model_provider()
        if config.name == "local":
            return None

        client_options = {"api_key": config.api_key}
        if config.base_url:
            client_options["base_url"] = config.base_url
        return OpenAI(**client_options)

    @staticmethod
    def _provider() -> str:
        return resolve_model_provider().name

    @staticmethod
    def _model_name() -> str:
        return resolve_model_provider().model

    @staticmethod
    def _local_model_call(prompt: str) -> str:
        try:
            from transformers import pipeline
        except ImportError as exc:
            raise RuntimeError(
                "Local model support requires optional dependencies. Install transformers and torch."
            ) from exc

        generator = pipeline("text2text-generation", model=Agent._model_name())
        result = generator(prompt, max_new_tokens=int(os.getenv("LOCAL_MAX_NEW_TOKENS", "256")))
        return result[0].get("generated_text", "") if result else ""

    def _update_usage_from_response(self, usage, model_name: str):
        reported_prompt_tokens = self._usage_value(usage, "prompt_tokens")
        reported_completion_tokens = self._usage_value(usage, "completion_tokens")
        has_reported_tokens = (
            usage is not None
            and self._usage_has_value(usage, "prompt_tokens")
            and self._usage_has_value(usage, "completion_tokens")
        )
        prompt_tokens = reported_prompt_tokens
        completion_tokens = reported_completion_tokens
        if not has_reported_tokens:
            prompt_tokens = self._estimated_tokens(self._usage_prompt)
            completion_tokens = self._estimated_tokens(self._usage_response)
        self.last_usage_token_source = (
            "provider_reported" if has_reported_tokens else "estimated"
        )
        total_tokens = self._usage_value(usage, "total_tokens") or prompt_tokens + completion_tokens
        provider = self._provider()
        input_rate = float(os.getenv(f"{provider.upper()}_INPUT_COST_PER_1M_TOKENS", "0"))
        output_rate = float(os.getenv(f"{provider.upper()}_OUTPUT_COST_PER_1M_TOKENS", "0"))
        self.last_usage = {
            "provider": provider,
            "model": model_name,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "estimated_cost_usd": (
                prompt_tokens * input_rate + completion_tokens * output_rate
            ) / 1_000_000,
            "cache_hit": False,
        }

    @staticmethod
    def _usage_has_value(usage, name):
        if isinstance(usage, dict):
            return usage.get(name) is not None
        return getattr(usage, name, None) is not None

    def model_call(self, prompt: str) -> str:
        started = time.perf_counter()
        stage = model_stage_context.get()
        provider_hint = os.getenv("MODEL_PROVIDER", "moonshot").strip().lower()
        model_hint = os.getenv(
            {
                "local": "LOCAL_MODEL",
                "moonshot": "MOONSHOT_MODEL",
                "deepseek": "DEEPSEEK_MODEL",
                "openai": "OPENAI_MODEL",
                "openai-compatible": "OPENAI_COMPATIBLE_MODEL",
            }.get(provider_hint, "MODEL_NAME"),
            "unavailable",
        )
        log_event(
            logging.INFO,
            "agent.model.requested",
            stage=stage,
            provider=provider_hint,
            model=model_hint,
            **content_fields("request", prompt),
        )
        try:
            response = self._model_call(prompt)
        except Exception as exc:
            try:
                provider, model = self._provider(), self._model_name()
            except Exception:
                provider, model = None, None
            record_model_call(
                provider=provider,
                model=model,
                input_tokens=0,
                output_tokens=0,
                token_source="unavailable",
                cache_status="miss",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                estimated_cost_usd=None,
                status="failed",
                error_type=type(exc).__name__,
                model_input=self._last_model_input or prompt,
            )
            log_event(
                logging.ERROR,
                "agent.model.failed",
                stage=stage,
                provider=provider or provider_hint,
                model=model or model_hint,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **content_fields("error", str(exc)),
            )
            raise
        cached = bool(self.last_usage.get("cache_hit"))
        provider = self.last_usage.get("provider") or self._provider()
        model = self.last_usage.get("model") or self._model_name()
        if cached:
            input_tokens = output_tokens = 0
            token_source = "not_applicable_cache"
            cost = 0.0
        else:
            input_tokens = self.last_usage.get("prompt_tokens", 0)
            output_tokens = self.last_usage.get("completion_tokens", 0)
            token_source = self.last_usage_token_source
            input_rate = os.getenv(f"{provider.upper()}_INPUT_COST_PER_1M_TOKENS")
            output_rate = os.getenv(f"{provider.upper()}_OUTPUT_COST_PER_1M_TOKENS")
            cost = (
                self.last_usage.get("estimated_cost_usd")
                if input_rate is not None and output_rate is not None
                else None
            )
        record_model_call(
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            token_source=token_source,
            cache_status="hit" if cached else "miss",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            estimated_cost_usd=cost,
            model_input=self._last_model_input or prompt,
            model_output=response,
        )
        log_event(
            logging.INFO,
            "agent.model.completed",
            stage=stage,
            provider=provider,
            model=model,
            status="completed",
            result_status="empty" if not response else "available",
            cache_hit=cached,
            usage=self.last_usage,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **content_fields("result", response),
        )
        return response

    def _model_call(self, prompt: str) -> str:
        self._last_model_input = prompt
        cached = self._cached_response(prompt)
        if cached is not None:
            response, usage = cached
            self.last_usage = dict(usage)
            self.last_usage["cache_hit"] = True
            self.last_usage_token_source = "cached"
            return response

        if self._provider() == "local":
            self.last_usage = self._empty_usage()
            self.last_usage["provider"] = "local"
            self.last_usage["model"] = self._model_name()
            diagnostic_call = begin_ff_model_call(
                self.last_usage["provider"], self.last_usage["model"]
            )
            log_ff_model_input(diagnostic_call, prompt)
            try:
                response = self._local_model_call(prompt)
            except Exception as exc:
                fail_ff_model_call(diagnostic_call, exc)
                raise
            self._usage_prompt = prompt
            self._usage_response = response
            self.last_usage["prompt_tokens"] = self._estimated_tokens(prompt)
            self.last_usage["completion_tokens"] = self._estimated_tokens(response)
            self.last_usage["total_tokens"] = self.last_usage["prompt_tokens"] + self.last_usage["completion_tokens"]
            self.last_usage_token_source = "estimated"
            complete_ff_model_call(
                diagnostic_call,
                response,
                token_source=self.last_usage_token_source,
                usage={
                    "prompt_tokens": self.last_usage["prompt_tokens"],
                    "completion_tokens": self.last_usage["completion_tokens"],
                },
            )
            self._cache_response(prompt, response)
            return response

        client = self._build_client()
        model_name = self._model_name()
        config = resolve_model_provider()
        messages = [
            {"role": "system", "content": config.system_prompt},
            {"role": "user", "content": prompt},
        ]
        self._last_model_input = messages
        diagnostic_call = begin_ff_model_call(config.name, model_name)
        log_ff_model_input(diagnostic_call, messages)

        try:
            completion = client.chat.completions.create(
                model=model_name,
                messages=messages,
            )
        except Exception as exc:
            fail_ff_model_call(diagnostic_call, exc)
            if diagnostic_call is not None:
                raise RuntimeError(
                    f"{config.name} API call failed ({type(exc).__name__})"
                ) from None
            raise RuntimeError(f"{config.name} API call failed: {exc}") from exc

        content: Optional[str] = completion.choices[0].message.content
        message = completion.choices[0].message
        self._usage_prompt = prompt
        self._usage_response = content or ""
        usage = getattr(completion, "usage", None)
        self._update_usage_from_response(usage, model_name)
        complete_ff_model_call(
            diagnostic_call,
            content,
            finish_reason=getattr(completion.choices[0], "finish_reason", None),
            refusal=getattr(message, "refusal", None),
            usage={
                "prompt_tokens": self.last_usage["prompt_tokens"],
                "completion_tokens": self.last_usage["completion_tokens"],
            },
            token_source=self.last_usage_token_source,
        )
        response = content or ""
        self._cache_response(prompt, response)
        return response

    def iter_model_stream(self, prompt: str):
        started = time.perf_counter()
        stage = model_stage_context.get()
        provider_hint = os.getenv("MODEL_PROVIDER", "moonshot").strip().lower()
        model_hint = os.getenv(
            {
                "local": "LOCAL_MODEL",
                "moonshot": "MOONSHOT_MODEL",
                "deepseek": "DEEPSEEK_MODEL",
                "openai": "OPENAI_MODEL",
                "openai-compatible": "OPENAI_COMPATIBLE_MODEL",
            }.get(provider_hint, "MODEL_NAME"),
            "unavailable",
        )
        log_event(
            logging.INFO,
            "agent.model.requested",
            stage=stage,
            provider=provider_hint,
            model=model_hint,
            stream=True,
            **content_fields("request", prompt),
        )
        chunks = []
        try:
            for chunk in self._iter_model_stream(prompt):
                chunks.append(chunk)
                yield chunk
        except Exception as exc:
            try:
                provider, model = self._provider(), self._model_name()
            except Exception:
                provider, model = None, None
            record_model_call(
                provider=provider,
                model=model,
                input_tokens=0,
                output_tokens=0,
                token_source="unavailable",
                cache_status="miss",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                estimated_cost_usd=None,
                status="failed",
                error_type=type(exc).__name__,
                model_input=self._last_model_input or prompt,
                model_output="".join(chunks),
            )
            log_event(
                logging.ERROR,
                "agent.model.failed",
                stage=stage,
                provider=provider,
                model=model,
                stream=True,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **content_fields("error", str(exc)),
            )
            raise
        cached = bool(self.last_usage.get("cache_hit"))
        provider = self.last_usage.get("provider") or self._provider()
        model = self.last_usage.get("model") or self._model_name()
        input_tokens = 0 if cached else self.last_usage.get("prompt_tokens", 0)
        output_tokens = 0 if cached else self.last_usage.get("completion_tokens", 0)
        if cached:
            cost = 0.0
            token_source = "not_applicable_cache"
        else:
            token_source = self.last_usage_token_source
            cost = (
                self.last_usage.get("estimated_cost_usd")
                if os.getenv(f"{provider.upper()}_INPUT_COST_PER_1M_TOKENS") is not None
                and os.getenv(f"{provider.upper()}_OUTPUT_COST_PER_1M_TOKENS") is not None
                else None
            )
        record_model_call(
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            token_source=token_source,
            cache_status="hit" if cached else "miss",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            estimated_cost_usd=cost,
            model_input=self._last_model_input or prompt,
            model_output="".join(chunks),
        )
        response = "".join(chunks)
        log_event(
            logging.INFO,
            "agent.model.completed",
            stage=stage,
            provider=provider,
            model=model,
            stream=True,
            status="completed",
            result_status="empty" if not response else "available",
            cache_hit=cached,
            usage=self.last_usage,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **content_fields("result", response),
        )

    def _iter_model_stream(self, prompt: str):
        self._last_model_input = prompt
        cached = self._cached_response(prompt)
        if cached is not None:
            response, usage = cached
            self.last_usage = dict(usage)
            self.last_usage["cache_hit"] = True
            self.last_usage_token_source = "cached"
            yield response
            return

        if self._provider() == "local":
            self.last_usage = self._empty_usage()
            self.last_usage["provider"] = "local"
            self.last_usage["model"] = self._model_name()
            response = self._local_model_call(prompt)
            self._usage_prompt = prompt
            self._usage_response = response
            self.last_usage["prompt_tokens"] = self._estimated_tokens(prompt)
            self.last_usage["completion_tokens"] = self._estimated_tokens(response)
            self.last_usage["total_tokens"] = self.last_usage["prompt_tokens"] + self.last_usage["completion_tokens"]
            self.last_usage_token_source = "estimated"
            self._cache_response(prompt, response)
            yield response
            return

        client = self._build_client()
        model_name = self._model_name()
        config = resolve_model_provider()
        messages = [
            {"role": "system", "content": config.system_prompt},
            {"role": "user", "content": prompt},
        ]
        self._last_model_input = messages
        final_usage = None
        response_chunks = []

        try:
            stream = client.chat.completions.create(
                model=model_name,
                messages=messages,
                stream=True,
            )
            for chunk in stream:
                if not getattr(chunk, "choices", None):
                    final_usage = getattr(chunk, "usage", None)
                    continue
                delta = chunk.choices[0].delta
                content = getattr(delta, "content", None)
                if content:
                    response_chunks.append(content)
                    yield content
                if getattr(chunk, "usage", None) is not None:
                    final_usage = chunk.usage
        except Exception as exc:  # pragma: no cover - network / service errors should surface clearly
            raise RuntimeError(f"{config.name} streaming API call failed: {exc}") from exc
        self._usage_prompt = prompt
        response = "".join(response_chunks)
        self._usage_response = response
        self._update_usage_from_response(final_usage, model_name)
        self._cache_response(prompt, response)

    def stream_model_call(self, prompt: str, on_chunk: Optional[Callable[[str], None]] = None) -> str:
        chunks = []
        for chunk in self.iter_model_stream(prompt):
            chunks.append(chunk)
            if on_chunk is not None:
                on_chunk(chunk)
        return "".join(chunks)

    def run(
        self,
        prompt: str,
        session_id: str = "default",
        retrieval_document_ids: Optional[List[str]] = None,
        use_long_term_memory: bool = True,
        require_retrieval_context: bool = False,
        use_session_memory: bool = True,
        missing_context_response: str = "未检索到所需的参考资料，无法基于证据回答。",
    ) -> str:
        prompt = self.safety.validate(prompt)
        self.last_usage = self._empty_usage()
        history = self.memory.get(session_id) if use_session_memory else []
        is_follow_up = self._is_follow_up(prompt, history)
        long_term_ctx = (
            self.long_term_memory.search(prompt, top_k=2)
            if use_long_term_memory else []
        )
        # 1. retrieve context
        if is_follow_up and retrieval_document_ids is None:
            ctx = []
        elif retrieval_document_ids is None:
            ctx = self.retriever.retrieve(prompt, top_k=3)
        else:
            ctx = self.retriever.retrieve(
                prompt,
                top_k=3,
                document_ids=retrieval_document_ids,
            )
        if require_retrieval_context and not ctx:
            if not isinstance(missing_context_response, str) or not missing_context_response.strip():
                raise ValueError("Missing context response must be a non-empty string.")
            if use_session_memory:
                self.memory.add(session_id, prompt, missing_context_response)
            return missing_context_response
        # 2. assemble prompt
        memory_block = "\n---\n".join(long_term_ctx) if long_term_ctx else "No relevant long-term memory found."
        full = """
Long-term memory (use only when relevant):
{}

Document context (use only when relevant):
{}

Current user message:
{}
""".format(memory_block, "\n---\n".join(ctx), prompt)
        if history:
            full = """Conversation history (primary context for this follow-up):
{}

{}

Answer the current message as a continuation of the conversation. Do not replace
the conversation topic with document context unless the user explicitly asks about
the documents.
""".format(
                "\n".join(f"{turn['role']}: {turn['content']}" for turn in history),
                full,
            )
        # 3. decide to call tools (simple heuristic)
        if "calculate" in prompt.lower():
            response = run_tool(
                "calc",
                lambda: self.tools.calc(prompt),
                arguments={"prompt": prompt},
            )
            self.last_usage = self._empty_usage()
        else:
            # 4. call model
            with model_call_stage("answer"):
                response = self.model_call(full)
        if use_session_memory:
            self.memory.add(session_id, prompt, response)
        if use_long_term_memory:
            self.long_term_memory.add(session_id, prompt, response)
        return response

    def plan_and_execute(self, task: str, session_id: str = "default"):
        """Plan a task and execute its tool or response steps."""
        from .planner import PlannerExecutor

        return PlannerExecutor(self).run(task, session_id=session_id)

    def multi_agent_plan_and_execute(self, task: str, session_id: str = "default"):
        """Run an opt-in worker-coordinated plan and aggregate its results."""
        from .multi_agent import MultiAgentCoordinator

        return MultiAgentCoordinator(self).run(task, session_id=session_id)
