"""Agent skeleton: orchestrates retriever + tools + model calls."""

from collections import OrderedDict
from threading import Lock
from typing import Optional, Callable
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
    content_fields,
    log_event,
    model_stage_context,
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
        prompt_tokens = self._usage_value(usage, "prompt_tokens")
        completion_tokens = self._usage_value(usage, "completion_tokens")
        if usage is None:
            prompt_tokens = self._estimated_tokens(self._usage_prompt)
            completion_tokens = self._estimated_tokens(self._usage_response)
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
            cached = self._cached_response(prompt)
            if cached is not None:
                response, usage = cached
                self.last_usage = dict(usage)
                self.last_usage["cache_hit"] = True
            elif self._provider() == "local":
                self.last_usage = self._empty_usage()
                self.last_usage["provider"] = "local"
                self.last_usage["model"] = self._model_name()
                response = self._local_model_call(prompt)
                self._usage_prompt = prompt
                self._usage_response = response
                self.last_usage["prompt_tokens"] = self._estimated_tokens(prompt)
                self.last_usage["completion_tokens"] = self._estimated_tokens(response)
                self.last_usage["total_tokens"] = (
                    self.last_usage["prompt_tokens"] + self.last_usage["completion_tokens"]
                )
                self._cache_response(prompt, response)
            else:
                client = self._build_client()
                model_name = self._model_name()
                config = resolve_model_provider()
                try:
                    completion = client.chat.completions.create(
                        model=model_name,
                        messages=[
                            {"role": "system", "content": config.system_prompt},
                            {"role": "user", "content": prompt},
                        ],
                    )
                except Exception as exc:
                    raise RuntimeError(f"{config.name} API call failed: {exc}") from exc

                content: Optional[str] = completion.choices[0].message.content
                self._usage_prompt = prompt
                self._usage_response = content or ""
                self._update_usage_from_response(
                    getattr(completion, "usage", None), model_name
                )
                response = content or ""
                self._cache_response(prompt, response)
        except Exception as exc:
            log_event(
                logging.ERROR,
                "agent.model.failed",
                stage=stage,
                provider=provider_hint,
                model=model_hint,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **content_fields("error", str(exc)),
            )
            raise
        log_event(
            logging.INFO,
            "agent.model.completed",
            stage=stage,
            provider=self.last_usage.get("provider") or provider_hint,
            model=self.last_usage.get("model") or model_hint,
            status="completed",
            result_status="empty" if not response else "available",
            cache_hit=self.last_usage.get("cache_hit", False),
            usage=self.last_usage,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **content_fields("result", response),
        )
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
        final_usage = None
        response_chunks = []
        try:
            cached = self._cached_response(prompt)
            if cached is not None:
                response, usage = cached
                self.last_usage = dict(usage)
                self.last_usage["cache_hit"] = True
                response_chunks.append(response)
                yield response
                log_event(
                    logging.INFO,
                    "agent.model.completed",
                    stage=stage,
                    status="completed",
                    result_status="empty" if not response else "available",
                    cache_hit=True,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    **content_fields("result", response),
                )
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
                self.last_usage["total_tokens"] = (
                    self.last_usage["prompt_tokens"] + self.last_usage["completion_tokens"]
                )
                self._cache_response(prompt, response)
                response_chunks.append(response)
                yield response
                log_event(
                    logging.INFO,
                    "agent.model.completed",
                    stage=stage,
                    status="completed",
                    result_status="empty" if not response else "available",
                    cache_hit=False,
                    usage=self.last_usage,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    **content_fields("result", response),
                )
                return

            client = self._build_client()
            model_name = self._model_name()
            config = resolve_model_provider()
            stream = client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": config.system_prompt},
                    {"role": "user", "content": prompt},
                ],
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
            self._usage_prompt = prompt
            response = "".join(response_chunks)
            self._usage_response = response
            self._update_usage_from_response(final_usage, model_name)
            self._cache_response(prompt, response)
        except Exception as exc:  # pragma: no cover - network / service errors should surface clearly
            log_event(
                logging.ERROR,
                "agent.model.failed",
                stage=stage,
                provider=provider_hint,
                model=model_hint,
                error_type=type(exc).__name__,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **content_fields("error", str(exc)),
            )
            raise
        log_event(
            logging.INFO,
            "agent.model.completed",
            stage=stage,
            provider=self.last_usage.get("provider") or provider_hint,
            model=self.last_usage.get("model") or "unavailable",
            status="completed",
            result_status="empty" if not response else "available",
            cache_hit=False,
            usage=self.last_usage,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **content_fields("result", response),
        )

    def stream_model_call(self, prompt: str, on_chunk: Optional[Callable[[str], None]] = None) -> str:
        chunks = []
        for chunk in self.iter_model_stream(prompt):
            chunks.append(chunk)
            if on_chunk is not None:
                on_chunk(chunk)
        return "".join(chunks)

    def run(self, prompt: str, session_id: str = "default") -> str:
        prompt = self.safety.validate(prompt)
        self.last_usage = self._empty_usage()
        history = self.memory.get(session_id)
        is_follow_up = self._is_follow_up(prompt, history)
        long_term_ctx = self.long_term_memory.search(prompt, top_k=2)
        # 1. retrieve context
        ctx = [] if is_follow_up else self.retriever.retrieve(prompt, top_k=3)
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
            response = self.tools.calc(prompt)
            self.last_usage = self._empty_usage()
        else:
            # 4. call model
            response = self.model_call(full)
        self.memory.add(session_id, prompt, response)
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
