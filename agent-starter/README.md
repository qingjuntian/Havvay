# agent-starter

Minimal FastAPI agent starter for RAG, memory, tools, and model calls.

For the current service architecture and application boundaries, see
[Architecture](DESIGN.md); for the cross-service trust contract, see
[Agent Service Integration Design](../docs/design/agent-service-integration.md).

## Prerequisites

- macOS, Linux, or Windows with VS Code
- Python 3.11
- Docker Desktop, including Docker Compose
- The **Dev Containers** VS Code extension, if you use the Dev Container workflow
- A model provider API key, unless you use the test suite or a local model

## First-time setup

Open this repository as the workspace folder in VS Code. From the integrated
terminal, create and activate the virtual environment:

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, activate with:

```powershell
.venv\Scripts\Activate.ps1
```

Copy `.env.example` to `.env` and add the credentials for the model provider
you want to use. The application loads `.env` automatically.

Model responses are cached in-process for repeated prompts. Configure the
cache with `AGENT_CACHE_TTL_SECONDS` (default `300`) and
`AGENT_CACHE_MAX_ENTRIES` (default `256`); set either value to `0` to disable
the cache. Query responses include `usage.cache_hit` and estimated token
counts when the provider does not return usage metadata.

## Structured request logs

For the implemented Baoview/Bookview trust boundaries, service registry,
credential setup, diagnostics, and migration notes, see
[Agent Service Integration Design](../docs/design/agent-service-integration.md).

Agent logs are JSON records on stdout and use the same request ID returned in
`X-Request-ID`. Baoview forwards its validated request ID to the registered-service
endpoint `/integrations/baoview/query`; `/ff/query` remains a compatibility alias.
Bookview retains `/bookview/query` and its existing correlation header. Query-start
records include query length; the query text, selected plan/step payloads, tool
arguments/results, and model inputs/outputs are included only when
`AGENT_ENVIRONMENT=development`. Tool records include actual execution order,
outcome, duration, and result size/count; model-call records include
provider/model, stage, token counts and source, cache status, duration, and
estimated cost. `agent.plan.llm_step` records each model-produced step before
validation; its arguments and step input are included only in development.

Request summaries aggregate tool order, tokens, and estimated cost across model
calls. Configure the per-million-token input and output rates with
`<PROVIDER>_INPUT_COST_PER_1M_TOKENS` and
`<PROVIDER>_OUTPUT_COST_PER_1M_TOKENS` (for example,
`OPENAI_INPUT_COST_PER_1M_TOKENS`). Costs are explicitly estimates; if rates
are not configured, logs mark cost as unknown. Development logs can contain private
Baoview prompts, retrieved context, policy results, and model answers. Payload logging
requires the explicit `AGENT_ENVIRONMENT=development` value; other environments
remain metadata-only. Credential fields and recognizable API keys, bearer tokens,
secrets, passwords, and delegated credentials are redacted in every environment.
Set `AGENT_LOG_LEVEL` to control verbosity, and `AGENT_ENVIRONMENT` to label the
environment.

Baoview authenticated chat uses a dedicated upstream `FF_AGENT_SERVICE_TOKEN`,
signs short-lived request-ID-bound principal context with
`FF_AGENT_DELEGATION_SECRET`, and uses the distinct `FF_AGENT_TOKEN` for downstream
read tools. All three are different random values of at least 32 bytes. Browser
identity fields are not accepted as the delegated principal. Both the Baoview
delegation and Bookview's own delegated capability are required for private-data
tools; token-only calls are rejected. The generic `/query` endpoint remains
available for non-private tools.

Trusted service policies are registered in `AGENT_TRUSTED_SERVICES`, an optional
JSON object keyed by a lowercase service ID. Its entries overlay the built-in
`baoview` and `bookview` policies. A new service can use
`/integrations/{service_id}/query` after adding a policy, without changing route
code. Each policy declares `service_token_env`, `audience`, `scopes`,
`query_scope`, `delegation_header`, `delegation_mode` (`signed` or `downstream`),
`handler` (`agent` or the existing `bookview` handler), and `tool_context`
(`generic`, `baoview`, or `bookview`). Signed policies also declare
`delegation_secret_env`; private-tool contexts declare `downstream_token_env`.
Credentials must be distinct and at least 32 bytes. Signed delegations must bind
the registered service ID as issuer, configured audience, an allowed read scope,
request ID, expiry, subject, and attributes. A `generic` tool context cannot
access Baoview or Bookview private tools. The Bookview `downstream` mode preserves
its existing opaque capability: Bookview validates that capability when the
Agent calls its fixed read-only API. Unregistered clients and undeclared scopes
fail closed.

The Baoview tool context explicitly selects `BaoviewPlanner`; its LLM is the
semantic router for the registered tools, and ambiguous requests must be
clarified. Planner/model errors fail the request rather than falling back to
keyword routing. The shared `BAOVIEW_TOOL_REGISTRY` binds each tool's schema to
an existing `Tools` handler and can be extended with a new `ToolDefinition`
(schema, handler, optional argument name, and optional validator). Add the
handler to `Tools` and register its definition in `agent-starter/src/baoview_planner.py`;
the planner prompt and executor then pick it up without changing routing
algorithm code. Keep target evidence validation in place: named members must
appear verbatim in the user request, identity comes only from request-bound
delegation, and FF remains authoritative for principal and relationship
resolution. `query_named_policy` accepts a policy-name fragment from the
original question and an optional explicit insured name. The model extracts
these by meaning rather than fixed name punctuation; Baoview checks the name
against policy records, checks known conflicting names and resolves the policy
uniquely. Names appearing only inside the extracted policy name are not
accepted as independent insured evidence. Named-policy requests using self or
family relationship references require rephrasing with the insured's name;
other member tools retain their request-bound identity resolution. Baoview
returns only the policy's indexed linked documents. Ambiguous matches
require a fuller name and insured name in the same question. The answer path
retrieves only those document IDs without session or long-term memory; missing
or unavailable evidence cannot establish contract terms. Name, negation, and
multi-target checks are conservative heuristics, not complete intent parsing;
an exact recorded name match cannot prove that the model understood the user.
Generic `Executor` handles tool execution and memory without policy-specific
response rules. `BaoviewExecutor` owns policy result validation, evidence
scoping, and business messages. Baoview tool definitions require that execution
context; this prevents accidental use through the generic executor but does
not replace request-bound authorization. A `BaoviewPlanner` selects its
matching executor when used with `PlannerExecutor`.

`Agent.run(require_retrieval_context=True)` does not call the answer model when
retrieval is empty. Its default response is business-neutral; an integration
may supply `missing_context_response` while preserving the same fail-closed
behavior and memory settings.

The safe `get_target_member_insurance_summary` tool resolves a
single self, relationship, or named target server-side and returns policy
count, types, and annual premium; ambiguous targets require clarification.
The summary is formatted directly from the validated data and is not a
substitute for policy-linked clause evidence. Named-target checks are
conservative and may require rephrasing; they cannot prove intent for every
natural-language request. The internal
ID-based `get_member_insurance_summary` method remains unexposed to the model.
The common `Planner`
remains service-neutral, and Bookview continues through its dedicated agent
path. For integrated agent queries, the response returns the client-supplied
session ID; the service and authenticated principal prefix is used only
internally to isolate conversation memory.

For example, onboarding another generic read-only caller is configuration-only:

```json
{
  "research-assistant": {
    "service_token_env": "RESEARCH_SERVICE_TOKEN",
    "delegation_secret_env": "RESEARCH_DELEGATION_SECRET",
    "audience": "agent-starter",
    "scopes": ["catalog.read"],
    "query_scope": "catalog.read",
    "delegation_header": "X-Research-Delegation",
    "delegation_mode": "signed",
    "handler": "agent",
    "tool_context": "generic"
  }
}
```

In VS Code, select the project interpreter with **Python: Select Interpreter**
and choose `.venv/bin/python` (or `.venv\Scripts\python.exe` on Windows).

## Debug with VS Code and Docker

This is the recommended setup. Docker Compose starts both the FastAPI service
and Qdrant. The API runs normally by default; debugpy is opt-in.

1. Start Docker Desktop.
2. In the VS Code terminal, run:

   ```bash
   docker compose up --build
   ```

  To enable the debugger for the regular Compose workflow, run:

  ```bash
  DEBUGPY_ENABLED=1 docker compose up --build
  ```

  Debugpy is published only on the host loopback interface at port `5678`.

3. Open **Run and Debug** in VS Code.
4. Select **Attach to Docker FastAPI** from the configuration menu.
5. Press the green **Start Debugging** button.
6. Set a breakpoint in files such as `src/main.py`, `src/agent.py`, or
   `src/memory.py` by clicking beside a line number.
7. Send a request while the containers are running. The debugger will stop at
   the breakpoint and show local variables, the call stack, and the debug
   console.

The API is available at `http://localhost:8000`. FastAPI's interactive API
documentation is at `http://localhost:8000/docs`.

Use **Attach to Docker FastAPI** only when you started the project with
`DEBUGPY_ENABLED=1 docker compose up`. Use **Attach to Dev Container FastAPI** only after
running **Dev Containers: Reopen in Container**. The two configurations use
different source paths for breakpoint mapping.

To stop the containers:

```bash
docker compose down
```

To stop them and remove the Qdrant data volume as well:

```bash
docker compose down -v
```

## Debug with a Dev Container

The Dev Container workflow opens the repository inside the `web` container at
`/app`.
It starts the FastAPI service and Qdrant together, installs the Python
dependencies from `requirements.txt`, and mounts your local source files so
edits and breakpoints are available immediately.

1. Install the **Dev Containers** extension in VS Code.
2. Open the repository folder in VS Code.
3. Open the Command Palette and run **Dev Containers: Reopen in Container**.
4. Wait for the container to build and for the `web` and `qdrant` services to
  start.
5. Open **Run and Debug** and select **Attach to Dev Container FastAPI**.
6. Press the green **Start Debugging** button.
7. Set breakpoints in `src/main.py`, `src/agent.py`, or `src/memory.py` and
  call the API at `http://localhost:8000`.

The Dev Container forwards these ports to your computer:

- `8000` - FastAPI
- `5678` - debugpy

Qdrant is a separate Compose service. Docker publishes its port `6333` directly
to your computer; it is intentionally not listed in `forwardPorts` because that
would forward port `6333` from the `web` container instead of the Qdrant service.

To leave the Dev Container, run **Dev Containers: Reopen Folder Locally**
from the Command Palette. VS Code stops the Compose services according to the
`shutdownAction` in `.devcontainer/devcontainer.json`.

### Troubleshoot a refused debug connection

If VS Code reports `connect to 127.0.0.1:5678 was refused`, the `web`
container is not currently running. In a terminal, check both services:

```bash
docker compose ps
```

The `web` row should show `Up` and publish ports `8000` and `5678`. If it is
missing or exited, restart the services:

```bash
docker compose up -d web qdrant
curl http://localhost:8000/health
```

Wait for the health check to return `{"status":"ok"}`, then attach with
**Attach to Docker FastAPI** for the regular Compose workflow or
**Attach to Dev Container FastAPI** for the Dev Container workflow. If the
container exits again, inspect its startup logs:

```bash
docker compose logs --tail=100 web
```

If the app responds but breakpoints remain hollow, check the container's
source mount:

```bash
docker inspect agent-starter-web-1 --format '{{range .Mounts}}{{println .Source "->" .Destination}}{{end}}'
```

An `/app/src` mount means this is the regular Docker workflow, so select
**Attach to Docker FastAPI**. An `/app` mount with the repository opened at
`/app` means this is the Dev Container workflow, so select **Attach to Dev
Container FastAPI**.

After running **Dev Containers: Reopen in Container**, wait for the container
to finish starting before launching the debugger. Do not run `python
src/main.py`; use the Compose workflow or `python -m uvicorn src.main:app`.

## Debug a local Python process

This option runs FastAPI from your `.venv` while Qdrant still runs in Docker.
Start Qdrant in one terminal:

```bash
docker compose up -d qdrant
```

Start the app with debugpy in a second terminal:

```bash
source .venv/bin/activate
  python -Xfrozen_modules=off -m debugpy --listen 5678 --wait-for-client \
  -m uvicorn src.main:app --port 8000
```

The process waits until VS Code attaches. Use **Run and Debug**, choose an
attach configuration, and connect to `localhost:5678`. If you run the app
directly, use `python -m uvicorn src.main:app`; do not run `python src/main.py`.
The latter breaks the package-relative imports such as `from .agent import Agent`.

## Try the API

Health check:

```bash
curl http://localhost:8000/health
```

Regular query:

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Hello","session_id":"demo"}'
```

### Bookview integration

The existing Agent Service exposes a separate stateless endpoint for authenticated
Bookview requests:

```text
POST /bookview/query
Authorization: Bearer <BOOKVIEW_AGENT_SERVICE_TOKEN>
X-Bookview-Delegation: <short-lived Bookview-signed capability>
X-Request-ID: <Bookview request ID>
```

Only the existing Bookview allowlist is available: catalog search, visible
collection statistics, the requesting member's own reading history, and
collection-based recommendations. The dedicated path does not use generic
query tools, conversation memory, long-term memory, or Qdrant. It calls fixed
Bookview GET routes with `BOOKVIEW_AGENT_TOKEN`; it does not accept a URL,
member ID, or SQL from the caller.

Configure `BOOKVIEW_AGENT_SERVICE_TOKEN` to match Bookview's outbound service
credential, `BOOKVIEW_AGENT_TOKEN` to match Bookview's Agent-read credential,
and `BOOKVIEW_BASE_URL` to the Bookview service root. The two tokens must be
different random secrets of at least 32 bytes. Bookview signs and validates the
delegated principal; the Agent only forwards that capability and request ID.

The Bookview Agent uses a request-scoped Skill layer for multilingual,
keyword-based matching of book discovery, collection analysis, reading
recommendations, and reading history. Matching does not make an extra model
call; unmatched queries keep the existing general Bookview behavior. DeepSeek
can request a registered Skill with `load_skill`, bounded by the existing
tool/round limits and separate loaded-Skill, file-size, token, and dynamic
attempt limits. Skills contain instructions only; Bookview's existing
authorization and read-only tools remain authoritative. Bookview logs retain
request correlation and Skill metadata. Its Agent query-start event currently
records the question in all environments; development also logs a response
preview. Treat these logs as sensitive.

Coordinated query:

```bash
curl -X POST http://localhost:8000/query/multi-agent \
  -H "Content-Type: application/json" \
  -d '{"prompt":"calculate 2 + 3 then search the web for FastAPI","session_id":"demo"}'
```

### `/query` vs. `/query/multi-agent`

| | `/query` | `/query/multi-agent` |
| --- | --- | --- |
| Planner | Common `Planner` (LLM planning with deterministic fallback) | Same common `Planner` |
| Execution | `PlannerExecutor` runs plan steps sequentially | `MultiAgentCoordinator` runs consecutive tool steps concurrently, then aggregates results in plan order |
| Agent roles | One agent and its tools | Same agent and tools; workers are not distinct specialist agents |
| Best fit | Default path for regular requests and dependent step sequences | Opt-in experiment when a plan has independent tool steps that can run in parallel |
| Response | `response`, `session_id`, and `usage` | Same response shape |

The multi-agent route is an experimental coordinated-execution path, not a
separate-agent system: both routes share the same planner, and worker steps use
the same agent and tool set. Use `/query` by default; opt into
`/query/multi-agent` to exercise parallel tool-step execution.

Streaming query:

```bash
curl -N -X POST http://localhost:8000/query/stream \
  -H "Content-Type: application/json" \
  -d '{"prompt":"Hello","session_id":"demo"}'
```

Background batch task:

```bash
curl -X POST http://localhost:8000/tasks \
  -H "Content-Type: application/json" \
  -d '{"prompts":["First question","Second question"],"session_id":"batch-demo"}'
```

The response returns a `task_id` immediately with status `queued`. Poll its
status and results with:

```bash
curl http://localhost:8000/tasks/<task_id>
```

The queue is an in-process prototype. Tasks are lost if the process restarts;
a production deployment should replace it with a durable queue and shared
task store.

### LangGraph workflow (`/query/workflow`)

An experimental LangGraph orchestration path (Phase 2 Week 7; see
[ADR-002](docs/adr/002-langgraph-workflow-orchestration.md)) with branching,
a model-call retry policy, persisted checkpoints, and human approval before
tool execution:

```bash
curl -X POST http://localhost:8000/query/workflow \
  -H "Content-Type: application/json" \
  -d '{"prompt":"calculate 2 + 3","session_id":"demo"}'
```

Prompts routed to a tool return `202` with `status: "awaiting_approval"` and
a `thread_id`; the run is checkpointed in SQLite
(`LANGGRAPH_CHECKPOINT_DB`, default `data/langgraph_checkpoints.sqlite`) and
survives restarts. Approve or reject the pending tool call with:

```bash
curl -X POST http://localhost:8000/query/workflow/<thread_id>/resume \
  -H "Content-Type: application/json" \
  -d '{"approved":true}'
```

Direct-answer prompts skip the gate and return `200` immediately. The model
node retries on provider failure up to `LANGGRAPH_MAX_MODEL_ATTEMPTS`
(default `2`) before a fallback response. The JSON response includes a
`trace` of the executed graph nodes.

## Index documents into Qdrant

Document indexing and query-time retrieval use the same dedicated embedding
configuration. Set `EMBEDDING_API_KEY`, `EMBEDDING_MODEL`, and the exact
`EMBEDDING_DIMENSION` in `.env`; set `EMBEDDING_API_BASE` for an
OpenAI-compatible endpoint. These settings are independent of
`MODEL_PROVIDER`, `MOONSHOT_API_KEY`, and the chat model. Embedding failures or
dimension mismatches stop indexing instead of producing pseudo-vectors.

Start Qdrant, then index general `.txt` and `.md` files into `agent_docs`:

```bash
docker compose up -d qdrant
docker compose exec web python scripts/index_docs.py --dir data/docs
```

### Insurance PDFs

The insurance indexer reads PDFs recursively from `../ff/data` by default. It
posts each PDF to FF's local extractor (`/extract-pdf`, or the token-protected
`/api/internal/extract-pdf` when `FF_AGENT_TOKEN` is configured), which uses
PDFKit and Vision OCR and returns page-preserving text. The Agent redacts
national ID and mobile numbers, chunks each page, creates embeddings in batches, and upserts
the results into the configured `INSURANCE_CONTRACTS_COLLECTION` collection
(`insurance_contracts` by default). Reindexing a
changed file removes stale chunks for that source. FF must be running, and its
address must be set as `FF_BASE_URL` in `.env`.

For baoview uploads, FF extracts once and sends page-preserving text plus
source metadata to the authenticated `PUT /internal/documents/{document_id}`
endpoint. The Agent does not receive or re-extract the original PDF; it
redacts national ID and mobile numbers, embeds the chunks, and upserts them by
document ID. Indexing uses the dedicated
`INSURANCE_CONTRACTS_COLLECTION`; the retriever automatically includes that
collection alongside `QDRANT_COLLECTIONS`. FF and Agent must share `FF_AGENT_TOKEN`;
Agent must also have `FF_BASE_URL` set to the FF service address.

Run the indexer from the `agent-starter` project directory on the Mac host so
it can reach both FF at `127.0.0.1:8765` and the Compose-published Qdrant port:

```bash
docker compose up -d qdrant
.venv/bin/python scripts/index_pdfs.py --dir ../ff/data
```

The retriever searches the collections in `QDRANT_COLLECTIONS` and always
includes `INSURANCE_CONTRACTS_COLLECTION` (defaults: `agent_docs` and
`insurance_contracts`). PDF content is sent to the configured embedding
service as text; review that
provider's data-handling terms before indexing private contracts. Changing the
embedding model or dimension requires a new, empty collection and reindexing;
vectors from different models must not be mixed. Qdrant data persists in the
`qdrant-data` Compose volume.

Interactive requests also pass through a deterministic planner. It splits
tasks on "then" / "and then" or newlines, routes calculation and search-like
steps to the example tools, and sends other steps to the agent. Later response
steps receive the previous step's output. The calculator is a restricted
expression evaluator; web search currently returns a placeholder response.
This is heuristic planning, not an LLM planner or production search integration.
`/query/stream` reports planned tool work with `executing_plan`, `step`, and
`final` SSE events.

An experimental planner-to-worker coordinator is available through
`POST /query/multi-agent` and `Agent.multi_agent_plan_and_execute()`. It
dispatches adjacent tool steps to a bounded worker pool, then aggregates results
in plan order; later agent-response steps receive the preceding result. Worker
messages and results carry a run ID and step ID. Workers currently share the
same `Agent` and tool instances rather than running separate agent personas.

## Concurrency

Regular `/query` requests run blocking model calls in FastAPI's thread pool,
so multiple requests can make progress concurrently. Each request receives an
isolated `Agent` instance for usage tracking while sharing the cache and
thread-safe memory backends.

Long-running tasks use `AGENT_TASK_WORKERS` concurrent in-process workers
(default `4`). The queue, task status, session memory, and cache remain local
to one application process. Keep Uvicorn at one worker with this prototype;
multiple Uvicorn workers require replacing the in-process queue and memory
with shared durable services.

## Run tests

Always invoke pytest through the project interpreter so VS Code and the test
runner use the same environment:

```bash
.venv/bin/python -m pytest -q
```

On Windows PowerShell:

```powershell
.venv\Scripts\python.exe -m pytest -q
```

## Model providers

The default provider is Moonshot. If `MOONSHOT_MODEL` is unset, the code uses
`kimi-k3`; the `.env.example` file sets it explicitly to `kimi-k2.6`:

```text
MODEL_PROVIDER=moonshot
MOONSHOT_API_KEY=...
MOONSHOT_MODEL=kimi-k2.6
```

OpenAI-compatible APIs can be selected with:

```text
MODEL_PROVIDER=openai
OPENAI_API_KEY=...
OPENAI_API_BASE=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
```

DeepSeek can be selected with:

```text
MODEL_PROVIDER=deepseek
DEEPSEEK_API_KEY=...
DEEPSEEK_API_BASE=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-chat
```

Any other OpenAI-compatible service can be selected with:

```text
MODEL_PROVIDER=openai-compatible
OPENAI_COMPATIBLE_API_KEY=...
OPENAI_COMPATIBLE_API_BASE=https://your-provider.example/v1
OPENAI_COMPATIBLE_MODEL=your-model-name
```

An optional local Hugging Face pipeline is available with:

```text
MODEL_PROVIDER=local
LOCAL_MODEL=google/flan-t5-small
```

The local provider requires the optional `transformers` and `torch` packages.

## Cost analysis

Project cost for the default 1,000-request mix with configured prices:

```bash
.venv/bin/python scripts/cost_analysis.py \
  --input-cost-per-1m 1 \
  --output-cost-per-1m 2
```

The report includes uncached cost, cache savings, average cost per request,
and the highest-cost request profiles. The defaults are illustrative; use the
provider's current prices and adjust the profiles in
`scripts/cost_analysis.py` for production traffic.

## Project layout

- `src/main.py` - FastAPI health, query, SSE, and background-task endpoints
- `src/agent.py` - RAG context, memory, provider calls, usage, and response cache
- `src/bookview_agent.py` - stateless Bookview-only read capabilities
- `src/planner.py` - service-neutral planning core and shared executor facade
- `src/baoview_planner.py` - Baoview planning, policy validation, and evidence-scoped execution
- `src/multi_agent.py` - experimental worker-message coordinator and ordered result aggregator
- `src/task_queue.py` - in-process task queue and event subscriptions
- `src/retriever.py`, `src/memory.py`, `src/vector_store.py` - retrieval and memory backends
- `src/tools.py` - calculator, web search, and delegated Baoview tool client
- `requirements.txt` - Python dependencies
- `Dockerfile`, `docker-compose.yml` - API and Qdrant local container setup
- `tests/` - pytest unit and API tests

## Current implementation limits

The generic planner uses LLM planning with deterministic fallback, and web
search is a stub; session/task state and the response cache are process-local. Long-term memory uses Qdrant
when available and falls back to process memory. The safety layer validates
inputs against a small denylist; it is not a comprehensive safety system.
Run one Uvicorn worker with the current in-process task and memory services.

## Notes

This is a starting point. Replace the placeholder implementations with your preferred libraries (LangChain, LlamaIndex, etc.) and add credentials via environment variables or .env. See the 4-week daily schedule in WORKPLAN.md for suggested next steps.