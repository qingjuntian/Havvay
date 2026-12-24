# Agent Service Integration Design

This document describes the implemented service boundary between the Agent,
Baoview (the product name; `ff/` is the repository directory), Bookview, and
future registered callers. It records current behavior, not a deployment claim.

## Request paths

```mermaid
sequenceDiagram
    participant B as Browser
    participant V as Baoview
    participant A as Agent Service
    participant D as Baoview read tools
    participant K as Bookview
    B->>V: Chat + Baoview session cookie
    V->>A: /integrations/baoview/query + service token + signed delegation
    A->>A: Validate registered service and request-bound claims
    A->>D: Read tool + FF_AGENT_TOKEN + same delegation/request ID
    D->>D: Validate token, signature, scope, expiry and request ID
    A-->>V: Answer + correlated request ID
    Note over B,K: Bookview keeps /bookview/query and its own capability flow
```

| Caller | Endpoint | Upstream authentication/delegation | Agent behavior |
|---|---|---|---|
| Baoview | `POST /integrations/baoview/query` | `FF_AGENT_SERVICE_TOKEN`, `X-Baoview-Delegation`, `X-Request-ID` | Validate configured `baoview` policy, run request-scoped Agent with Baoview read tools |
| Baoview compatibility | `POST /ff/query` | Same as canonical Baoview endpoint | Alias routed through the same `baoview` policy |
| Bookview | `POST /bookview/query` | `BOOKVIEW_AGENT_SERVICE_TOKEN`, `X-Bookview-Delegation`, `X-Request-ID` | Preserve Bookview's stateless BookAgent path and forward its opaque capability |
| Bookview registered-service path | `POST /integrations/bookview/query` | Same as `/bookview/query` | Alias routed through the same `bookview` policy |
| Other registered client | `POST /integrations/{service_id}/query` | Credentials, delegation header, audience and scope from operator policy | Runs only the handler/tool context allowed by that policy |
| General caller | `POST /query` | Existing generic API behavior | No service identity; default `Tools()` has no delegated context and refuses private Baoview tool calls |

`/bookview/query` and `/ff/query` are compatibility wrappers, not separate
authorization implementations. Agent middleware returns the request ID in
`X-Request-ID`; Baoview's signed delegation requires a UUID request ID, while
the Bookview capability is bound to the request ID format accepted by its
service.

## Trust and authorization boundaries

### Baoview

1. The browser sends the chat request with its Baoview session cookie. Baoview
   validates that server-side session and resolves the current subject, role,
   family-match state, and optional member ID. Browser-supplied identity fields
   are not used to mint the principal.
2. Baoview creates a short-lived HMAC-SHA256 delegation, expiring within five
   minutes and bound to the request ID. Claims identify issuer `baoview`,
   audience `agent-starter`, scope `baoview.read`, subject, issue/expiry times,
   and role/family/member attributes.
3. Baoview authenticates to Agent with `FF_AGENT_SERVICE_TOKEN`, which is
   separate from both the delegation signing key and `FF_AGENT_TOKEN`. Agent
   accepts only the registered `baoview` policy, validates the HMAC, issuer,
   audience, allowed scope, subject, expiry, and request-ID match, then injects
   the signed delegation and request ID into that request's `Tools` instance.
   The model cannot replace the principal through tool arguments.
4. Each private Baoview read-tool request carries `FF_AGENT_TOKEN`, the same
   delegation, and the same request ID. Baoview's `/api/internal/tools/...`
   requires all three and verifies the delegation before dispatching its
   fixed read-only tool set. Token-only, missing-header, mismatched, invalid,
   or expired requests are rejected.

### Bookview

Bookview continues to authenticate its Agent request with
`BOOKVIEW_AGENT_SERVICE_TOKEN`. It creates a principal capability from its
own authenticated member/guest session, bound to the request ID and limited to
its read scopes. Agent validates the registered `bookview` service credential,
request ID, and presence/size of the delegated capability, but treats the
capability as opaque. It forwards `BOOKVIEW_AGENT_TOKEN`, the unchanged
`X-Bookview-Delegation`, and request ID to fixed Bookview read endpoints.
Bookview validates the capability signature, audience, expiry, request binding,
and per-endpoint scope. Bookview's own endpoint/tool allowlists remain the
authorization authority.

The generic Agent `/query` remains usable for existing non-private tools. Its
default `Tools()` has no request-scoped delegation and does not send requests to
Baoview or Bookview private-data endpoints. Private access cannot be obtained
by putting a member ID or identity claim in model-generated tool arguments.

These are read integrations only. Baoview's delegated scope is `baoview.read`;
Bookview's existing capabilities are read-only. This change does not add write
scopes, change family/member visibility rules, or grant broader access than the
underlying services already authorize. Separate document-indexing endpoints
are not exposed as chat tools.

## Trusted service registry and extension

`src/trusted_services.py` contains built-in policies for `baoview` and
`bookview`. `AGENT_TRUSTED_SERVICES`, when set, is JSON keyed by service ID and
adds or replaces entries in that registry. Service IDs must match
`[a-z][a-z0-9-]{0,62}`. The Agent route checks the registry; a name alone does
not register or trust a client. Unknown IDs and invalid configuration fail
closed.

Each entry defines:

| Field | Purpose |
|---|---|
| `service_token_env` | Environment variable holding that caller's upstream bearer credential |
| `audience` | Exact audience required in a signed delegation |
| `scopes` | Allowed scopes; each must end in `.read` |
| `query_scope` | The required scope for this query route; must be in `scopes` |
| `delegation_header` | Header carrying the signed or downstream-validated capability |
| `delegation_mode` | `signed` for Agent-verified HMAC claims, or `downstream` for an opaque capability validated by the downstream service |
| `handler` | `agent` for the general Agent handler or `bookview` for the existing BookAgent handler |
| `tool_context` | `generic`, `baoview`, or `bookview`; selects request tools, not a new authorization grant |
| `delegation_secret_env` | Required for `signed`; environment variable for the HMAC key |
| `downstream_token_env` | Required when a private tool context needs a separate downstream bearer token |

Example registration for a new caller that needs only the general Agent (not
private Baoview or Bookview tools):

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

To register a future general caller: provision unique service and signing
secrets; add its complete policy to `AGENT_TRUSTED_SERVICES`; configure the
matching client to sign the documented request-bound claims and send the
declared headers; restart/reconfigure both sides; then test invalid as well as
valid credentials. Only an operator-controlled policy can select a private
tool context. Selecting one does not by itself authorize a new integration:
the downstream service must also verify that service's identity, audience,
scope, and request-bound principal. Current private contexts are implemented
for Baoview and Bookview; adding another private-data integration requires
explicit downstream and Agent support, not only a registry entry.

For `delegation_mode=signed`, the wire token is
`base64url(UTF-8 JSON claims).base64url(HMAC-SHA256(secret, encoded-claims))`.
Claims have exactly `iss`, `aud`, `scope`, `request_id`, `iat`, `exp`, `sub`,
and `attributes`. `iss` must equal the registered service ID; `aud` the
configured audience; `scope` must contain `query_scope` and be a subset of the
configured `.read` scopes; `request_id` must match the HTTP header; `iat` and
`exp` are integer Unix seconds with at most five minutes between them; `sub`
is a non-empty subject string; `attributes` is an object. The receiver permits
at most 30 seconds of future clock skew for `iat`. The built-in Baoview issuer
also requires a canonical UUID request ID.

The registry is configuration, not a general IAM service. It does not create
data permissions or map arbitrary scope names to business operations.

## Credentials and deployment

| Variable | Used by | Purpose |
|---|---|---|
| `FF_AGENT_SERVICE_TOKEN` | Baoview and Agent | Baoview → Agent service authentication |
| `FF_AGENT_DELEGATION_SECRET` | Baoview and Agent | Sign and validate Baoview's short-lived principal delegation |
| `FF_AGENT_TOKEN` | Agent and Baoview | Agent → Baoview internal read tools; also used by the existing Baoview → Agent document-indexing API |
| `BOOKVIEW_AGENT_SERVICE_TOKEN` | Bookview and Agent | Bookview → Agent service authentication |
| `BOOKVIEW_AGENT_TOKEN` | Agent and Bookview | Agent → Bookview fixed read endpoints |
| `BOOKVIEW_AGENT_DELEGATION_SECRET` | Bookview | Sign Bookview's principal capability; Agent forwards it without interpreting it |
| `BOOKVIEW_AGENT_SERVICE_URL` | Bookview | Agent Service root URL |
| `BOOKVIEW_BASE_URL` | Agent | Bookview service root URL |
| `AGENT_TRUSTED_SERVICES` | Agent | Optional JSON policies for additional/replaced service IDs |

For the Baoview chat path, `FF_AGENT_SERVICE_TOKEN`, `FF_AGENT_DELEGATION_SECRET`,
and `FF_AGENT_TOKEN` must be distinct random values, each at least 32 bytes.
Bookview requires its service token, read token, and signing secret to be
distinct; the tokens must be at least 32 bytes and the signing key must meet
Bookview's 32-byte minimum. Bookview also requires a valid HTTP(S)
`BOOKVIEW_BASE_URL`. Keep all credentials in service-side secret configuration;
never put them in browser code, source control, request bodies, or logs.

Deployment/migration checklist:

1. Configure each matching credential on both services that verify/use it.
   For Baoview, set `FF_AUTH_ENABLED=true`, enable/configure its authenticated
   OIDC session path, and configure all three `FF_*` variables. For Bookview,
   configure its service/read tokens, signing secret, `BOOKVIEW_AGENT_SERVICE_URL`,
   and Agent-side `BOOKVIEW_BASE_URL` as documented in the Bookview README.
2. Deploy/restart the services with matching values and verify the canonical
   endpoints, request IDs, valid delegation, and negative cases.
3. Migrate direct Baoview internal-tool callers from token-only requests or the
   obsolete `X-FF-Delegation` header to `X-Baoview-Delegation` plus matching
   `X-Request-ID`. These old calls now fail closed. Keep `/ff/query` only as a
   route alias; it uses the Baoview header and claim identity.
4. Rotate by coordinating the new values across both sides and restarting
   them. There is no dual-key overlap/rotation protocol; replacing a signing
   secret immediately invalidates outstanding delegations. Do not claim a
   successful deployment until the deployed configuration and live checks
   have been verified.

## Diagnostics and privacy

Agent diagnostic events use the service ID in event names such as
`agent.baoview.model.request`, while the Agent logger's `service` field remains
`agent`. Baoview's own structured log `service` label is `baoview` (not `ff`).
Events correlate on request ID and include provider/model, call index, stage,
status, duration, finish reason/refusal metadata when available, response type
and size, token usage/source, configured per-million-token rates, estimated
cost/cost status, and safe failure reason/type. Arbitrary exception text,
authorization headers, API keys, and delegation tokens are not included.

For the integrated Baoview model path, `AGENT_ENVIRONMENT=development` enables
the exact normalized model input and output in request/completion records.
Other environments emit metadata without those content fields. Inputs can
contain a user's query, retrieved contract passages, or private records, and
outputs can contain the model's answer. Development logging is therefore
sensitive data processing: restrict access, use short retention, protect
backups/exported logs, and disable development mode for production. The
development flag is not a content redactor or retention control.

## Boundaries, limitations, and non-goals

- Delegation proves that the configured issuer signed a scoped, request-bound
  principal; the separate service token authenticates the calling service.
  Neither mechanism is a replacement for downstream authorization.
- Baoview carries role/family attributes for attribution but the current tools
  continue to enforce their existing family-level behavior. No per-member
  visibility rule is added here.
- A future service configured with `tool_context=generic` cannot call either
  private tool set. A privileged context requires explicit code and matching
  downstream validation in addition to operator registration.
- This work does not provide key rotation overlap, central identity federation,
  arbitrary downstream API routing, write tools, or deployment automation.
- The Agent full suite currently has two known response-text assertion failures
  in `tests/test_graph_workflow.py`; those are unrelated to this integration
  change and remain outstanding. See the validation record below.

## Validation record

Observed in the shared checkout; not a deployment verification:

```text
cd agent-starter && python3 -m pytest -q \
  tests/test_ff_agent.py tests/test_bookview_agent.py tests/test_bookagent_skills.py \
  tests/test_structured_logging.py tests/test_api.py tests/test_planner.py
135 passed

cd ff && python3 -m pytest -q tests/test_server_agent.py tests/test_logging.py
41 passed

cd agent-starter && python3 -m pytest -q
188 passed, 2 failed
  tests/test_graph_workflow.py::test_workflow_endpoint_direct_answer
  tests/test_graph_workflow.py::test_workflow_endpoint_pauses_and_resumes_on_approval

cd ff && python3 -m pytest -q
97 passed, 7 subtests passed

git diff --check
passed
```

The two Agent failures assert a mocked answer prefix (`model answer to:`), but
receive `answer to ...`; the workflow code and those assertions are outside
the service-integration changes. No commit or deployment was performed.
