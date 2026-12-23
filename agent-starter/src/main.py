import logging
import time
import json
import uuid
import hmac
import os
import re
import contextvars
from functools import wraps
from queue import Empty
from typing import Any, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, validator
from starlette.concurrency import run_in_threadpool
from .agent import Agent
from .bookview_agent import BookviewAgentError, run_bookview_query
from .graph_workflow import build_graph, default_checkpointer, describe_pending
from .planner import Executor, Planner
from .safety import UnsafePromptError
from .task_queue import TaskQueue, is_long_running_prompt
from .embeddings import embedding_dimension
from .vector_store import VectorStore
from .structured_logging import (
    configure_logging,
    event as log_event,
    query_scope,
    request_id_context,
    run_tool,
)
from scripts.index_pdfs import (
    delete_policy_document,
    index_contract_pages,
    index_policy_pages,
)

app = FastAPI(title="Agent Starter")
agent = Agent()
configure_logging()


def query_logged(operation):
    def decorate(handler):
        @wraps(handler)
        async def wrapped(*args, **kwargs):
            req = kwargs.get("req") or next(
                (value for value in args if hasattr(value, "prompt")),
                None,
            )
            query = getattr(req, "prompt", getattr(req, "prompts", None))
            with query_scope(
                request_id_context.get(),
                operation,
                query,
            ) as outcome:
                result = await handler(*args, **kwargs)
                if (
                    getattr(result, "status_code", None) == 202
                    or (isinstance(result, dict) and result.get("status") == "queued")
                ):
                    outcome["status"] = "queued"
                return result
        return wrapped
    return decorate


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    incoming_request_id = request.headers.get("X-Request-ID", "")
    request_id = (
        incoming_request_id
        if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", incoming_request_id)
        else uuid.uuid4().hex
    )
    request.state.request_id = request_id
    token = request_id_context.set(request_id)
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        if request.url.path == "/bookview/query":
            response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        request_id_context.reset(token)


def sse_event(payload):
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def context_preserving_iterator(iterator):
    """Keep request ContextVars stable across Starlette's threadpool iterator."""
    context = contextvars.copy_context()
    while True:
        try:
            yield context.run(next, iterator)
        except StopIteration:
            return


def new_request_agent():
    return agent.new_request()


def run_background_task(prompt, session_id):
    result = new_request_agent().plan_and_execute(prompt, session_id=session_id)
    return result.response


task_queue = TaskQueue(worker=run_background_task)

class QueryRequest(BaseModel):
    prompt: str
    session_id: str = "default"


class BookviewQueryRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=1000)

    class Config:
        extra = "forbid"

    @validator("prompt")
    def normalize_prompt(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be blank")
        return value


class TaskRequest(BaseModel):
    prompts: List[str]
    session_id: str = "default"


class WorkflowRequest(BaseModel):
    prompt: str
    session_id: str = "default"
    thread_id: Optional[str] = None


class WorkflowResumeRequest(BaseModel):
    approved: bool
    session_id: str = "default"


class PolicyDocumentRequest(BaseModel):
    filename: str
    pages: List[str]


class ContractDocumentRequest(BaseModel):
    filename: str
    pages: List[str]
    metadata: dict[str, Any] = Field(default_factory=dict)
    source_service: str = "baoview"
    source_hash: str = ""


def _require_ff_agent_token(request: Request) -> None:
    expected = os.getenv("FF_AGENT_TOKEN", "")
    provided = request.headers.get("authorization", "")
    if not expected or not hmac.compare_digest(provided, f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="Invalid service token.")


def _require_bookview_service_token(request: Request) -> None:
    expected = os.getenv("BOOKVIEW_AGENT_SERVICE_TOKEN", "")
    bookview_read_token = os.getenv("BOOKVIEW_AGENT_TOKEN", "")
    provided = request.headers.get("authorization", "")
    if (
        not expected
        or len(expected.encode("utf-8")) < 32
        or len(bookview_read_token.encode("utf-8")) < 32
        or (
            bookview_read_token
            and hmac.compare_digest(expected, bookview_read_token)
        )
    ):
        raise HTTPException(
            status_code=503,
            detail="Bookview Agent service credentials are not configured correctly.",
        )
    if not hmac.compare_digest(provided, f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="Invalid service token.")


def _policy_vector_store() -> VectorStore:
    collection_name = os.getenv(
        "INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts"
    ).strip()
    if not collection_name:
        raise RuntimeError("INSURANCE_CONTRACTS_COLLECTION cannot be empty.")
    return VectorStore(collection_name=collection_name, vector_size=embedding_dimension())


def _run_workflow(request_agent, thread_id: str, initial_state=None, approved=None):
    graph = build_graph(
        request_agent.run,
        request_agent.tools,
        checkpointer=default_checkpointer(),
        interrupt_before=["human_gate"],
    )
    config = {"configurable": {"thread_id": thread_id}}
    if initial_state is not None:
        graph.invoke(initial_state, config)
    else:
        snapshot = graph.get_state(config)
        if not snapshot.values or not snapshot.next:
            return None
        graph.update_state(
            config,
            {"approved": approved, "log": [f"human {'approved' if approved else 'rejected'}"]},
            as_node="human_gate",
        )
        graph.invoke(None, config)
    return graph.get_state(config)


def _workflow_response(snapshot, request_agent, session_id: str, thread_id: str):
    values = snapshot.values
    if snapshot.next:
        return JSONResponse(
            status_code=202,
            content={
                "thread_id": thread_id,
                "status": "awaiting_approval",
                "pending": describe_pending(values),
                "session_id": session_id,
            },
        )
    return {
        "response": values.get("response", ""),
        "session_id": session_id,
        "thread_id": thread_id,
        "trace": values.get("log", []),
        "usage": getattr(request_agent, "last_usage", {}),
    }

@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/bookview/query", dependencies=[Depends(_require_bookview_service_token)])
@query_logged("bookview.query")
async def bookview_query(
    req: BookviewQueryRequest,
    request: Request,
    response: Response,
    delegation: str | None = Header(default=None, alias="X-Bookview-Delegation"),
):
    request_id = request.headers.get("X-Request-ID", "")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", request_id):
        raise HTTPException(status_code=400, detail="A valid request ID is required.")
    if not delegation:
        raise HTTPException(status_code=401, detail="Delegated principal is required.")
    response.headers["X-Request-ID"] = request_id
    try:
        result = await run_in_threadpool(
            run_bookview_query,
            req.prompt,
            request_id,
            delegation,
        )
    except BookviewAgentError as exc:
        log_event(
            logging.WARNING, "agent.bookview.query.failed", "Bookview query failed",
            error_type=type(exc).__name__, error_code=exc.error_code, stage=exc.stage,
        )
        raise HTTPException(
            status_code=502,
            detail="Bookview Agent dependency failed.",
            headers={
                "X-Bookview-Agent-Error-Code": exc.error_code,
                "X-Bookview-Agent-Stage": exc.stage,
            },
        ) from exc
    except Exception as exc:
        log_event(
            logging.ERROR, "agent.bookview.query.failed", "Bookview query failed",
            error_type=type(exc).__name__, error_code="UNEXPECTED_AGENT_ERROR", stage="request",
        )
        raise HTTPException(
            status_code=502, detail="Bookview Agent request failed."
        ) from exc
    return result


@app.put("/internal/policies/{policy_id}/document")
async def upsert_policy_document(policy_id: str, req: PolicyDocumentRequest, request: Request):
    _require_ff_agent_token(request)
    if not policy_id.strip() or len(policy_id) > 120:
        raise HTTPException(status_code=422, detail="Invalid policy ID.")
    if len(req.pages) > 1000 or sum(map(len, req.pages)) > 2_000_000:
        raise HTTPException(status_code=413, detail="Policy document text exceeds the indexing limit.")
    try:
        result = await run_in_threadpool(
            index_policy_pages,
            policy_id,
            req.filename,
            req.pages,
            _policy_vector_store(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.policy_document.index.failed",
                  "Policy document indexing failed", error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Policy document indexing failed.") from exc
    return result


@app.put("/internal/documents/{document_id}")
async def ingest_contract_document(
    document_id: str, req: ContractDocumentRequest, request: Request
):
    _require_ff_agent_token(request)
    if not document_id.strip() or len(document_id) > 120:
        raise HTTPException(status_code=422, detail="Invalid contract document ID.")
    if len(req.pages) > 1000 or sum(map(len, req.pages)) > 2_000_000:
        raise HTTPException(status_code=413, detail="Contract document text exceeds the indexing limit.")
    if len(req.metadata) > 100 or not req.source_service.strip() or len(req.source_service) > 80:
        raise HTTPException(status_code=422, detail="Invalid contract document metadata.")
    try:
        result = await run_in_threadpool(
            index_contract_pages,
            document_id,
            req.filename,
            req.pages,
            _policy_vector_store(),
            metadata=req.metadata,
            source_service=req.source_service,
            source_hash=req.source_hash,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.contract_document.index.failed",
                  "Contract document indexing failed", error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Contract document indexing failed.") from exc
    return result


@app.delete("/internal/policies/{policy_id}/document")
async def remove_policy_document(policy_id: str, request: Request):
    _require_ff_agent_token(request)
    if not policy_id.strip() or len(policy_id) > 120:
        raise HTTPException(status_code=422, detail="Invalid policy ID.")
    try:
        await run_in_threadpool(delete_policy_document, policy_id, _policy_vector_store())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.policy_document.delete.failed",
                  "Policy document deletion failed", error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Policy document deletion failed.") from exc
    return {"deleted": True, "policy_id": policy_id}


@app.post("/tasks", status_code=202)
@query_logged("query.tasks")
async def submit_task(req: TaskRequest):
    prompts = [prompt.strip() for prompt in req.prompts if prompt.strip()]
    if not prompts:
        raise HTTPException(status_code=422, detail="At least one non-empty prompt is required.")
    task_id = task_queue.submit(
        prompts, session_id=req.session_id, request_id=request_id_context.get()
    )
    return {"task_id": task_id, "status": "queued"}


@app.get("/tasks/{task_id}")
async def task_status(task_id: str):
    task = task_queue.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task

@app.post("/query")
@query_logged("query")
async def query(req: QueryRequest):

    request_agent = new_request_agent()
    try:
        prompt = request_agent.safety.validate(req.prompt)
        if is_long_running_prompt(prompt):
            task_id = task_queue.submit(
                [prompt], session_id=req.session_id,
                request_id=request_id_context.get(),
            )
            return JSONResponse(
                status_code=202,
                content={
                    "task_id": task_id,
                    "status": "queued",
                    "execution_mode": "background",
                    "session_id": req.session_id,
                },
            )
        if hasattr(request_agent, "plan_and_execute"):
            planned = await run_in_threadpool(
                request_agent.plan_and_execute, req.prompt, req.session_id
            )
            resp = planned.response
        else:
            resp = await run_in_threadpool(request_agent.run, req.prompt, req.session_id)
    except UnsafePromptError as exc:
        log_event(logging.WARNING, "agent.query.rejected", "Agent query rejected",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Upstream agent service failed.") from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="Internal agent error.") from exc
    return {
        "response": resp,
        "session_id": req.session_id,
        "usage": getattr(request_agent, "last_usage", {}),
    }


@app.post("/query/multi-agent")
@query_logged("query.multi_agent")
async def query_multi_agent(req: QueryRequest):
    request_agent = new_request_agent()
    try:
        prompt = request_agent.safety.validate(req.prompt)
        result = await run_in_threadpool(
            request_agent.multi_agent_plan_and_execute, prompt, req.session_id
        )
    except UnsafePromptError as exc:
        log_event(logging.WARNING, "agent.query.rejected", "Agent query rejected",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Upstream agent service failed.") from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="Internal agent error.") from exc
    return {
        "response": result.response,
        "session_id": req.session_id,
        "usage": getattr(request_agent, "last_usage", {}),
    }


@app.post("/query/workflow")
@query_logged("query.workflow")
async def query_workflow(req: WorkflowRequest):
    """LangGraph workflow: branching, model retry, and human tool approval.

    Returns 200 with the final response, or 202 when the run is paused at the
    human approval gate; resume with POST /query/workflow/{thread_id}/resume.
    """
    request_agent = new_request_agent()
    try:
        prompt = request_agent.safety.validate(req.prompt)
        thread_id = req.thread_id or uuid.uuid4().hex
        initial_state = {
            "prompt": prompt,
            "session_id": req.session_id,
            "approved": None,
            "attempts": 0,
            "log": [],
        }
        snapshot = await run_in_threadpool(
            _run_workflow, request_agent, thread_id, initial_state
        )
    except UnsafePromptError as exc:
        log_event(logging.WARNING, "agent.query.rejected", "Agent query rejected",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=502, detail="Upstream agent service failed.") from exc
    except Exception as exc:
        log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="Internal agent error.") from exc
    return _workflow_response(snapshot, request_agent, req.session_id, thread_id)


@app.post("/query/workflow/{thread_id}/resume")
@query_logged("query.workflow.resume")
async def resume_workflow(thread_id: str, req: WorkflowResumeRequest):
    """Approve or reject a paused workflow run and resume it."""
    request_agent = new_request_agent()
    try:
        snapshot = await run_in_threadpool(
            _run_workflow, request_agent, thread_id, None, req.approved
        )
    except Exception as exc:
        log_event(logging.ERROR, "agent.workflow.resume.failed", "Workflow resume failed",
                  error_type=type(exc).__name__)
        raise HTTPException(status_code=500, detail="Internal agent error.") from exc
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Workflow run not found or already finished.")
    return _workflow_response(snapshot, request_agent, req.session_id, thread_id)


@app.post("/query/stream")
async def query_stream(req: QueryRequest):
    request_correlation_id = request_id_context.get()

    def event_stream():
        query_manager = query_scope(
            request_correlation_id, "query.stream", req.prompt
        )
        query_outcome = query_manager.__enter__()
        try:
            request_agent = new_request_agent()
            request_agent.last_usage = request_agent._empty_usage()
            yield sse_event({"type": "status", "status": "started"})
            prompt = request_agent.safety.validate(req.prompt)
            if is_long_running_prompt(prompt):
                task_id = task_queue.submit(
                    [prompt], session_id=req.session_id,
                    request_id=request_correlation_id,
                )
                query_outcome["status"] = "queued"
                subscriber = task_queue.subscribe(task_id)
                try:
                    while True:
                        try:
                            event = subscriber.get(timeout=15)
                        except Empty:
                            yield sse_event({"type": "heartbeat", "task_id": task_id})
                            continue

                        yield sse_event(event)
                        if event.get("type") != "status":
                            continue
                        if event.get("status") == "completed":
                            task = task_queue.get(task_id)
                            result = task["results"][-1]["response"] if task and task["results"] else ""
                            yield sse_event({"type": "final", "task_id": task_id, "content": result, "session_id": req.session_id})
                            return
                        if event.get("status") == "failed":
                            query_outcome["status"] = "failed"
                            yield sse_event({"type": "error", "task_id": task_id, "message": event.get("error", "Task failed")})
                            return
                finally:
                    task_queue.unsubscribe(task_id, subscriber)

            plan = Planner(safety=request_agent.safety).plan(prompt)
            if len(plan) > 1 or plan[0].action == "tool":
                yield sse_event({"type": "status", "status": "executing_plan"})
                result = Executor(request_agent).execute(plan, session_id=req.session_id)
                for step, output in zip(result.steps, result.outputs):
                    yield sse_event({
                        "type": "step",
                        "step_id": step.id,
                        "action": step.action,
                        "tool": step.tool,
                        "content": output,
                    })
                yield sse_event({
                    "type": "final",
                    "content": result.response,
                    "session_id": req.session_id,
                    "usage": getattr(request_agent, "last_usage", {}),
                })
                return

            yield sse_event({"type": "status", "status": "retrieving_context"})
            history = request_agent.memory.get(req.session_id)
            is_follow_up = request_agent._is_follow_up(prompt, history)
            long_term_ctx = request_agent.long_term_memory.search(prompt, top_k=2)
            ctx = [] if is_follow_up else request_agent.retriever.retrieve(prompt, top_k=3)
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

            if "calculate" in prompt.lower():
                result = run_tool("calc", lambda: request_agent.tools.calc(prompt))
                request_agent.last_usage = request_agent._empty_usage()
                payload = {
                    "type": "final",
                    "content": result,
                    "session_id": req.session_id,
                    "usage": getattr(request_agent, "last_usage", {}),
                }
                yield sse_event(payload)
                request_agent.memory.add(req.session_id, prompt, result)
                request_agent.long_term_memory.add(req.session_id, prompt, result)
                return

            yield sse_event({"type": "status", "status": "generating"})
            response_chunks = []

            for chunk in request_agent.iter_model_stream(full):
                response_chunks.append(chunk)
                event = {"type": "chunk", "content": chunk}
                yield sse_event(event)

            response = "".join(response_chunks)
            yield sse_event({"type": "final", "content": response, "session_id": req.session_id, "usage": request_agent.last_usage})
            request_agent.memory.add(req.session_id, prompt, response)
            request_agent.long_term_memory.add(req.session_id, prompt, response)
        except UnsafePromptError as exc:
            query_outcome["status"] = "failed"
            log_event(logging.WARNING, "agent.query.rejected", "Agent query rejected",
                      error_type=type(exc).__name__)
            yield sse_event({"type": "error", "message": str(exc)})
        except RuntimeError as exc:
            query_outcome["status"] = "failed"
            log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                      error_type=type(exc).__name__)
            yield sse_event({"type": "error", "message": "Upstream agent service failed."})
        except Exception as exc:
            query_outcome["status"] = "failed"
            log_event(logging.ERROR, "agent.query.failed", "Agent query failed",
                      error_type=type(exc).__name__)
            yield sse_event({"type": "error", "message": "Internal agent error."})
        finally:
            query_manager.__exit__(None, None, None)

    return StreamingResponse(
        context_preserving_iterator(event_stream()),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
