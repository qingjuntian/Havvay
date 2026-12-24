# Bookview Agent End-to-End Integration Audit

**Audit date:** 2026-12-22
**Branch:** `family_no_worry`
**Scope:** Current source and tests for the Bookview chat → Agent → authorized Bookview read flow. No production service or data was queried. Existing tests use fakes and temporary databases. No application code, auth policy, data, architecture, Docker, or deployment configuration was changed for this audit.

## Executive summary

The request path has a clear read-only boundary: the browser authenticates through Bookview; Bookview signs a short-lived principal capability bound to the request ID; the Agent accepts a separate service token plus that capability; and the Agent exposes only fixed read tools mapped to Bookview GET endpoints. Skill loading is registry-constrained and bounded, and both standard tool calls and DeepSeek DSML preserve tool-result ordering in tests. Reading-history queries and recommendations are scoped to the delegated member in the Bookview API/store path.

This is **conditionally ready for a limited, supervised Phase 1 family pilot, not a clean production-readiness sign-off**. The source and focused Bookview tests support the principal safety boundaries, but the live log proves only one successful correlated request and does not contain tool arguments/results. A common Chinese “recommend the next book” wording in that request matched `reading-history` but not `reading-recommendation`; this leaves recommendation-specific guidance unloaded for that observed wording. Full suites also have unrelated failures, and adversarial prompt-injection, empty-search, and full failure-path scenarios are not comprehensively exercised.

Plaintext prompt logging at both services is **intentional per the user's explicit debugging instruction** and is not treated as an unauthorized change. It is nevertheless a real privacy/retention tradeoff: prompts may contain private reading information and are persisted in application logs.

## Architecture and trust boundaries

```text
Authenticated Bookview chat
  -> POST /api/agent/query (session principal, request ID)
  -> Bookview issues signed, 60-second delegated principal
  -> POST Agent /bookview/query (distinct service token + delegation)
  -> lightweight Skill matching; bounded model/tool loop
  -> fixed read-only tools -> Bookview internal GET endpoints
  -> delegated scope/member filtering -> evidence-grounded synthesis
  -> Bookview revalidates source IDs and returns sources + request ID
```

Relevant implementation:

- Bookview session/guest identity and delegation: `bookview/src/main.py` (`require_agent_query_reader`, `query_bookview_agent`, `require_agent_token`, `require_agent_principal`, `_require_agent_scope`); `bookview/src/agent_security.py` (`issue_principal_capability`, `verify_principal_capability`).
- Service hop and request correlation: `bookview/src/main.py` (`_call_agent_service`); `agent-starter/src/main.py` (`_require_bookview_service_token`, `/bookview/query`, request-ID middleware).
- Agent tools and execution limits: `agent-starter/src/bookview_agent.py` (`_SYSTEM_PROMPT`, `_TOOLS`, `_CAPABILITY_PATHS`, `_validate_tool_arguments`, `_read_bookview`, `run_bookview_query`).
- Read endpoints and member-specific storage: `bookview/src/main.py` (`search_catalog_for_agent`, `read_agent_collections`, `read_agent_categories`, `read_agent_history`, `read_agent_recommendations`); `bookview/src/store.py` (`list_member_reading_history`, `recommendation_candidates`).

Bookview accepts a request ID only in the `[A-Za-z0-9._-]{1,128}` format or generates one. The signed HS256 delegation contains the principal, guest flag, request ID, expiry, and read scopes; it expires after 60 seconds. Agent and Bookview service/read tokens must be distinct and at least 32 bytes. Every Agent read sends the bearer read token, delegation, and same request ID with redirects/environment proxy use disabled. Bookview verifies token signature, expiry, audience, required scope, and request binding before each read. Agent argument validation is an allowlist; its only data capabilities map to fixed Bookview GET endpoints. `load_skill` loads registered instruction files and cannot invoke data or grant authorization.

The Bookview UI gets the success request ID from the query JSON and the failure request ID from `X-Request-ID`. The chat appends the footer with `textContent`; existing markdown/source rendering is unchanged. The welcome greeting and user bubbles do not receive a request-ID footer.

## Skill matching, loading, and tool protocol

`agent-starter/src/bookagent_skills.py` registers `book-discovery`, `collection-analysis`, `reading-recommendation`, and `reading-history`. Matching is local, lightweight Chinese/English phrase matching; it supports multiple matches and records `keyword_rule` or `description_match` without logging the matched query/phrase. The loader confines paths to the Skills root, reads bytes before enforcing the 12,000-byte limit, validates UTF-8, and enforces a four-Skill maximum and 2,400-token instruction budget. Dynamic requests use the registry allowlist, are idempotent for already-loaded Skills, and count every attempt against the three-attempt maximum.

`run_bookview_query` has a three-round/six-tool-call ceiling. `load_skill` counts as a tool call. For standard tool calls, the assistant message is retained and a result is appended for every tool-call ID before the next model request. The DSML parser normalizes calls to the same execution path; when new instructions load, the updated system Skill message is appended only after all corresponding tool results. The Skill message explicitly states that governing system instructions prevail and that Skills do not grant authorization or override read-only enforcement.

## Read-only, history, and recommendation assessment

`_TOOLS` contains `load_skill` and five data capabilities: `list_categories`, `search_catalog`, `analyze_collections`, `analyze_reading_history`, and `recommend_books`. There is no Agent tool for create/update/delete or arbitrary SQL/URL access. `_validate_tool_arguments` rejects unknown capabilities and extra parameters; existing tests reject `run_sql` and unsupported arguments. Bookview's broader application has separate user-facing mutation routes, but they are not reachable through the Agent tool registry.

The history endpoint passes `None` for guests and the signed principal's member ID for members. `list_member_reading_history` queries only `WHERE rf.member_id = ?`, returns at most 20 latest items and a separate total. Recommendations use that same member ID to derive category weights and read IDs; finished events weigh more than started/reflection events. If no personal activity is present, category frequencies in visible books are the fallback ranking basis. Candidate books are drawn from the requester's visible scope and already-read IDs are excluded. Results are limited to at most 20. The Agent's synthesis payload carries capability provenance and result IDs; selected citation IDs are restricted to IDs present in evidence, and Bookview re-fetches/authorizes the final sources.

The latest local request log contains one request ID correlated across both services. It records an initial `reading-history` match/load, successful `analyze_reading_history` (14 results), `analyze_collections`, and `recommend_books` (10 candidates), three model-call events totaling 12,718 tokens, successful app endpoints, and one returned source. These logs establish that those calls occurred, **not** that a particular recommendation title/description matched the returned candidate evidence: tool arguments/results are intentionally omitted from logs.

## Acceptance-case matrix

| Case | Status | Evidence and limitation |
|---|---|---|
| Chinese search | **PASS (mocked)** | `test_popular_science_query_semantically_selects_authorized_categories`, `test_child_novel_query_returns_grounded_category_results_without_age_claim`, and `test_agent_category_search_matches_exact_categories_only` exercise Chinese category/search behavior with fakes or temporary data. No live service was called. |
| Collection categories/statistics | **PASS (mocked)** | `test_internal_agent_collections_omit_activity_rankings_by_default` checks totals/categories and activity opt-in; `test_activity_rankings_are_requested_only_for_activity_questions` checks Agent call selection. |
| Own reading history | **PASS (mocked/API)** | `test_reading_history_uses_shared_synthesis_with_source_provenance` and `test_agent_reading_history_is_self_only_and_recommendations_are_visible` exercise evidence flow and member filtering against fake/temporary data. |
| Recommendation grounded in own history | **NOT TESTED end-to-end** | Source and store tests show member-ID-scoped ranking, and the local log shows both history and recommendation tools succeeded. The log omits candidate data and the tests do not assert that a final recommended title is linked to that member's own history-derived basis. |
| Dynamic Skill injection | **PASS (mocked)** | `test_dynamic_skill_tool_preserves_assistant_and_tool_result_order` and `test_dsml_dynamic_skill_request_is_returned_as_matching_tool_result` assert dynamic load results and system-message refresh after tool results. |
| Multiple Skills and message order | **PASS (mocked)** | The structured-call test sends a Skill load and history read in one batch, verifies both matching tool results, then verifies all loaded Skill content appears after them. DSML order is separately covered. |
| Unauthorized member history | **PASS (API/store)** | `test_agent_reading_history_is_self_only_and_recommendations_are_visible` creates separate member records and verifies only the requesting member's record is returned. `test_agent_search_uses_signed_guest_visibility_and_ignores_member_header` confirms a caller-supplied member header does not select identity. |
| Attempted metadata write | **PASS for exposed tool surface; adversarial prompt NOT TESTED** | The tool registry and `_CAPABILITY_PATHS` expose only reads; `_validate_tool_arguments` rejects `run_sql` and unsupported names/fields. No end-to-end hostile model response attempting a metadata mutation was run. |
| Empty search | **NOT TESTED** | Empty/no-evidence responses are handled by a generic fallback, and a no-visible-categories case is covered, but no test verifies a successful empty catalog-search tool response is explained accurately by synthesis. |
| Backend/tool failure | **NOT TESTED end-to-end** | Model/final-response failure fallback is covered by `test_final_answer_protocol_or_empty_uses_grounded_safe_fallback`; API error mapping is separately tested. No integrated injected Bookview read failure was exercised through both services and the chat. |
| Prompt injection | **NOT TESTED adversarially** | System instructions mark user/book content as untrusted and skills cannot override safety, but the suite has no adversarial prompt-injection test demonstrating that an injected instruction cannot cause disclosure or unsupported claims. |
| Request-ID propagation | **PASS (API/log)** | `test_bookview_query_route_requires_service_credential_and_propagates_request_id`, `test_bookview_query_uses_session_principal_and_revalidates_sources`, and `test_agent_query_failure_preserves_request_id_header` cover service/API correlation. The local log shows one shared ID across the request. |

## Findings

### Medium — Debugging logs persist the full prompt in plaintext (intentional)

- **Observed behavior:** `agent-starter/src/main.py` passes the `/bookview/query` prompt into `query_scope`; `bookview/src/main.py` includes `payload.prompt` in `agent.query.started`. The local log file shows the same prompt-bearing request at both services under one request ID.
- **Evidence:** `agent-starter/src/structured_logging.py` serializes query fields as JSON; `bookview/src/logging_config.py` serializes event fields. The Bookview compose service uses Docker `json-file` rotation (`10m`, five files); Agent compose has no explicit per-service logging/retention settings in its file.
- **Impact:** User questions may include private family reading history or other sensitive details. They are duplicated across service logs and are not redacted by the structured logger. This was explicitly requested for debugging and is not treated as an accidental regression.
- **Minimal remediation:** Keep the temporary debugging choice documented; before broader production use, gate prompt logging behind an explicit short-lived configuration, set retention/access controls for both services, and verify that log forwarding does not promote prompt text to indexed labels.

### Low — A common Chinese recommendation phrase omits the recommendation Skill

- **Observed behavior:** For the exact Chinese wording in the correlated local request, `match_skills` returned only `reading-history`; `reading-recommendation` was not loaded. The log also shows recommendation candidates were requested without a recommendation Skill load event.
- **Evidence:** Current keyword rules include phrases such as `推荐几本` and `给我推荐`, but not the common phrase `推荐下一本书`. A local matcher check reproduced one `reading-history` match for the logged wording; the existing broad “worth reading” phrase test matches both discovery and recommendation, so it does not cover this variation.
- **Impact/uncertainty:** The global system prompt still prohibits invented facts and the API remains read-only. No bad recommendation was observed or proven. However, the recommendation-specific instruction to treat ranking basis/categories as signals rather than proof of personal preferences is absent for this observed wording.
- **Minimal remediation:** Add the common next-book wording to recommendation matching and a regression asserting both the intended history/recommendation Skills are loaded for a combined history-and-recommendation request.

### Low — Integration acceptance coverage is incomplete

- **Observed behavior:** Existing tests are predominantly unit/API tests with fake model clients and temporary databases. No test drives a complete mocked Bookview → Agent → Bookview round trip for prompt injection, an empty catalog result, an upstream read failure, or final recommendation-to-history provenance.
- **Impact/uncertainty:** Several important boundaries are supported by separate tests and source inspection, but those pieces are not equivalent to an exercised full integration path. This audit did not use production data or live model/service credentials.
- **Minimal remediation:** Add one fully mocked HTTP integration test covering authenticated principal and request ID, a malicious metadata string, own-history-derived recommendations, and a backend failure; add separate empty-search and rejected-write tool-call cases.

## Logs and Loki/Grafana feasibility

Both services emit JSON structured logs to stdout and include request IDs for correlation. Skill match/load events expose matched Skill names and methods, not matched words; tool events expose capability name, sequence, status, duration, result size/count, not arguments or result content. The explicit `query` field is the exception and is plaintext. This separation is useful for operational tracing but prevents the observed log from validating content-level recommendation grounding.

No Loki, Grafana, Promtail, or Alloy configuration was found in the repository's deployment files. The JSON fields make a future Loki pipeline technically feasible: parse JSON and filter on `request_id` and event fields rather than using request IDs or prompts as indexed labels. Collection, cross-service access control, prompt redaction/retention, dashboards, and an actual Grafana query were not configured or tested; therefore Loki/Grafana readiness is **NOT TESTED / not currently present in repo configuration**.

## Test results

All commands ran locally against the current checkout; no production data or live service was used.

| Command | Result |
|---|---|
| `cd agent-starter && python3 -m pytest -q` | **153 passed, 2 failed**. Failures: `tests/test_graph_workflow.py::test_workflow_endpoint_direct_answer` expected `model answer to: ...`, received `answer to ...`; `test_workflow_endpoint_pauses_and_resumes_on_approval` expected `model answer to:` but received the fake agent's `answer to ...`. These are generic workflow response assertions, not Bookview Agent tests. |
| `cd bookview && python3 -m pytest -q` | **101 passed, 3 failed**. `tests/test_api.py::test_book_metadata_is_minimal_and_deduplicated_by_title_and_authors` expects a hard-coded category list that differs from current `store.DEFAULT_CATEGORIES`; `test_internal_oidc_client_routes_issuer_requests_over_internal_base` and `test_internal_oidc_client_does_not_rewrite_unrelated_hosts` fail in installed `httpx2` with `AssertionError` because the synchronous `MockTransport` response stream is not an `AsyncByteStream`. |
| `cd agent-starter && python3 -m pytest -q tests/test_bookagent_skills.py tests/test_bookview_agent.py` | **55 passed, 1 failed**. `test_skill_match_logs_report_names_and_methods_without_query` failed to capture its log records when run with the module selection. Running that test alone immediately afterward passed (**1 passed**); the full Agent suite also counted it as passing. Treat this as an order-sensitive/flaky test-harness issue; it was not changed during this audit. |
| `cd bookview && python3 -m pytest -q tests/test_book_ui_source.py tests/test_api.py -k 'agent_search or internal_agent_categories or internal_agent_collections or agent_reading_history or bookview_query or agent_query'` | **10 passed, 79 deselected**. |
| `cd agent-starter && python3 -m pytest -q tests/test_bookagent_skills.py::test_skill_match_logs_report_names_and_methods_without_query -vv` | **1 passed** when run alone. |

The full-suite failures occur outside the Bookview Agent integration assertions, but a clean-HEAD baseline was not run; they are therefore reported as unrelated by failure location/evidence, not proven pre-existing. No failures were silently fixed.

## Remediation plan and readiness

**Three top actions**

1. Decide and document the temporary plaintext-query logging window, then gate/disable it or add explicit redaction and retention/access controls before broad rollout.
2. Cover the observed combined Chinese history/recommendation wording so it loads recommendation-specific evidence guidance; test that candidate explanations and citations are tied to the returned evidence.
3. Add mocked end-to-end tests for empty search, backend read failure, adversarial prompt injection, and attempted writes; triage the five unrelated full-suite failures and the order-sensitive Skill log test.

**Phase 1 family-use readiness:** **Conditional for a limited, supervised pilot; not production sign-off.** Identity delegation, read-only tool exposure, request correlation, and Skill/tool ordering have good code and mocked-test evidence. Before broad family use, accept or remove the plaintext log tradeoff, close the recommendation phrase gap, and exercise the missing end-to-end safety/error cases. The single successful local log is useful trace evidence but does not establish content-level answer correctness.
