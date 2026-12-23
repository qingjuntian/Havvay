# BookAgent Skill Architecture Specification

**Version:** 1.0  
**Status:** Accepted for MVP implementation; see §18 for clarifications.  
**Scope:** BookAgent Skill Layer Architecture

## 1. Background

BookAgent currently follows a conventional LLM Agent architecture:

1. Bookview receives a natural-language query from the user.
2. Bookview forwards the query and user context to BookAgent.
3. BookAgent assembles the system prompt, user query, and available tool definitions.
4. BookAgent calls the DeepSeek API.
5. DeepSeek decides whether to invoke tools.
6. BookAgent executes the requested tools and returns results to DeepSeek.
7. The LLM continues reasoning until it produces a final answer.
8. BookAgent returns the answer to Bookview.

The objective is to introduce a modular Skill Layer without replacing the existing Agent Runtime or Tool Calling mechanism.

## 2. Architectural Decision

Adopt a hybrid Skill loading strategy:

**Runtime-assisted Skill matching + LLM-driven dynamic Skill loading.**

Responsibilities:

- Runtime performs initial Skill matching based on the user's query and Skill metadata.
- Runtime loads the matched Skill instructions.
- DeepSeek receives the loaded Skill instructions and relevant tool definitions.
- DeepSeek can request additional Skills when necessary.
- Runtime validates and loads the requested Skills.
- Existing Tool Calling remains responsible for actual data retrieval and operations.

The LLM must not directly access the filesystem or bypass Runtime controls.

## 3. Core Concepts

### 3.1 System Prompt

Defines global Agent identity, behavior, and constraints.

Examples:

- BookAgent's role and responsibilities.
- User identity and authorization context.
- General response conventions.
- Data privacy requirements.
- Read-only operating restrictions.

Global security rules must remain in the System Prompt and Runtime enforcement layer. They must not exist exclusively inside individual Skills.

### 3.2 Skill

A Skill provides task-specific instructions, domain knowledge, and workflows.

Examples:

- Book Discovery
- Collection Analysis
- Reading Recommendation
- Reading History Analysis

A Skill describes how to perform a task. It does not directly grant data access.

### 3.3 Tool

A Tool implements an executable capability.

Examples:

- Search books.
- Retrieve book details.
- Search semantically through Qdrant.
- Retrieve reading history.
- Retrieve collection statistics.

Tool execution and authorization remain under BookAgent Runtime control.

### 3.4 Skill Registry

The Skill Registry contains lightweight metadata for all available Skills.

Runtime uses this registry for initial matching and validation of dynamic Skill loading requests.

## 4. Proposed Architecture

```text
Bookview UX
    |
    v
Bookview Backend
    |
    v
BookAgent Runtime
    |
    +-- User Context and Authorization
    |
    +-- Global System Prompt
    |
    +-- Skill Registry
    |      |
    |      +-- Initial Skill Matching
    |      |
    |      +-- Skill Loader
    |
    +-- Tool Registry
    |
    v
DeepSeek API
    |
    +-- Reasoning
    |
    +-- Tool Calling
    |
    +-- Dynamic Skill Loading Request
    |
    v
BookAgent Runtime
    |
    +-- Load Additional Skill
    |
    +-- Execute Authorized Tool
    |
    +-- Return Results to LLM
    |
    v
Final Response
    |
    v
Bookview UX
```

## 5. Skill Directory Structure

Proposed structure:

```text
bookagent/
├── system_prompt.md
│
├── skills/
│   ├── registry.yaml
│   │
│   ├── book-discovery/
│   │   ├── SKILL.md
│   │   └── references/
│   │       └── search-guide.md
│   │
│   ├── collection-analysis/
│   │   └── SKILL.md
│   │
│   ├── reading-recommendation/
│   │   └── SKILL.md
│   │
│   └── reading-history/
│       └── SKILL.md
│
├── tools/
│   ├── search_books.py
│   ├── get_book_details.py
│   ├── search_semantic.py
│   └── get_reading_history.py
│
└── ...
```

This is a proposed logical structure. Copilot should first inspect the existing repository and adapt it to the current project conventions rather than blindly creating duplicate modules.

## 6. Skill Registry

Example:

```yaml
skills:
  - name: book-discovery
    description: Search and discover books in the collection.
    description_zh: 搜索和发现书架中的图书。
    triggers:
      - book search
      - find books
      - semantic search
      - 找书
      - 搜索图书
    enabled: true

  - name: collection-analysis
    description: Analyze the user's book collection.
    description_zh: 分析用户的藏书和分类。
    triggers:
      - collection statistics
      - collection analysis
      - 藏书统计
      - 书架分析
    enabled: true

  - name: reading-recommendation
    description: Recommend books based on user interests.
    description_zh: 根据用户兴趣推荐图书。
    triggers:
      - book recommendation
      - reading suggestions
      - 推荐图书
      - 读什么书

  - name: reading-history
    description: Analyze the requesting member's reading records.
    description_zh: 分析当前成员本人的阅读记录。
    triggers:
      - reading history
      - reading progress
      - 阅读历史
      - 阅读记录
    enabled: true

  - name: reading-history
    description: Analyze reading records and reading activity.
    triggers:
      - reading history
      - reading progress
    enabled: true
```

Requirements:

- Skill names must be unique.
- Disabled Skills must not be loaded.
- Registry metadata should be lightweight.
- Runtime must validate all Skill names.
- Unknown Skill names must be rejected.
- Skill files must be loaded from a controlled directory.
- Runtime must prevent path traversal and arbitrary file access.

## 7. Runtime Skill Matching

When a user submits a query:

1. Runtime retrieves the available Skill metadata.
2. Runtime performs initial matching.
3. Runtime selects zero or more relevant Skills.
4. Runtime loads their full instructions.
5. Runtime prepares the LLM request.

Initial matching can use keyword matching or lightweight semantic matching.

Do not introduce an additional LLM call solely for Skill selection in the initial implementation.

Matching should be modular so that more advanced matching strategies can be introduced later.

A query may match multiple Skills.

For example:

User query:

"Analyze my AI book collection and recommend three beginner-friendly books."

Potential initial matches:

- collection-analysis
- reading-recommendation
- book-discovery

## 8. Dynamic Skill Loading

DeepSeek must be able to request an additional Skill during the Agent execution loop.

Recommended mechanism:

Expose a Runtime-controlled function:

```json
{
  "name": "load_skill",
  "description": "Request loading an available BookAgent Skill.",
  "parameters": {
    "type": "object",
    "properties": {
      "skill_name": {
        "type": "string"
      }
    },
    "required": ["skill_name"]
  }
}
```

Execution flow:

1. DeepSeek requests `load_skill`.
2. Runtime validates the Skill name against the Registry.
3. Runtime checks whether the Skill is enabled and already loaded.
4. Runtime loads the Skill instructions.
5. Runtime adds the Skill content to the LLM conversation context.
6. Runtime continues the Agent execution loop.

Important:

- `load_skill` is a control-plane operation, not a data-access Tool.
- The LLM cannot provide arbitrary file paths.
- Runtime must not load Skills outside the registered Skill directory.
- Loading an already loaded Skill should be idempotent.
- Runtime must enforce limits on additional Skill loading to prevent infinite loops.
- If loading fails, Runtime should return a structured error to the LLM.

The implementation must verify the actual DeepSeek API tool-calling behavior and preserve valid conversation message ordering.

## 9. Tool Selection and Skill Association

Skills and Tools should remain independent.

A Skill may reference one or more Tools, but it must not directly execute them.

Example:

**book-discovery**

Relevant Tools:

- search_books
- search_semantic
- get_book_details

**collection-analysis**

Relevant Tools:

- search_books
- get_book_details
- collection_statistics

**reading-recommendation**

Relevant Tools:

- search_semantic
- get_book_details
- get_reading_history

Initially, Runtime may continue providing the existing Tool Schemas to DeepSeek.

A later optimization can expose only the Tools relevant to the loaded Skills.

Do not introduce this optimization if it requires substantial changes to the existing Tool Calling implementation.

## 10. Agent Execution Loop

The existing Agent execution loop should be extended rather than replaced.

Conceptual pseudocode:

```python
async def run_agent(query, user_context):
    skills = skill_registry.match(query)

    loaded_skills = await skill_loader.load_many(skills)

    messages = build_initial_messages(
        query=query,
        user_context=user_context,
        system_prompt=system_prompt,
        skills=loaded_skills,
    )

    while True:
        response = await llm.chat(
            messages=messages,
            tools=available_tools,
        )

        if response.requests_tool_execution:
            for tool_call in response.tool_calls:

                if tool_call.name == "load_skill":
                    result = await skill_loader.load(
                        tool_call.arguments["skill_name"]
                    )

                else:
                    result = await tool_executor.execute(
                        tool_call,
                        user_context=user_context,
                    )

                messages.append(
                    build_tool_result_message(
                        tool_call=tool_call,
                        result=result,
                    )
                )

            continue

        return response.final_content
```

This is illustrative pseudocode. The implementation must follow the current repository's actual LLM client and message formats.

## 11. Context Management

Runtime should maintain a clear separation between:

- Global System Prompt
- User Query
- User Authorization Context
- Loaded Skill Instructions
- Tool Schemas
- Tool Execution Results
- Conversation History

Requirements:

- Avoid loading all Skill contents into every request.
- Avoid loading the same Skill repeatedly.
- Preserve loaded Skills across the current Agent execution.
- Do not leak one user's context into another user's request.
- Respect the context window and token budget.
- Keep Skill loading observable through structured logs.

## 12. Security and Authorization

Security remains a Runtime responsibility.

Skills must not:

- Grant additional user permissions.
- Bypass Bookview API authorization.
- Access arbitrary filesystem paths.
- Directly access another user's private data.
- Perform unauthorized write operations.
- Override global System Prompt restrictions.

Tool execution must continue enforcing user identity and data-access rules.

A Skill is instructional content, not an authorization boundary.

## 13. Read-Only MVP Constraints

The first BookAgent Skill implementation must preserve the existing product scope.

BookAgent may:

- Search existing books.
- Perform semantic retrieval.
- Analyze existing collections.
- Generate recommendations.
- Retrieve and analyze reading records.
- Answer natural-language questions.

BookAgent must not:

- Onboard new books.
- Automatically classify existing books.
- Automatically modify book tags.
- Automatically modify book metadata.
- Perform unconfirmed write operations.

Any future write capability must require explicit user confirmation and independent authorization checks.

## 14. Error Handling and Observability

Runtime should handle:

- Unknown Skill names.
- Disabled Skills.
- Missing or invalid Skill files.
- Malformed Skill metadata.
- Duplicate Skill loading requests.
- Excessive dynamic loading requests.
- LLM Tool Calling failures.
- Tool execution failures.

Recommended structured logging fields:

```json
{
  "event": "skill.loaded",
  "skill_name": "book-discovery",
  "request_id": "example-request-id",
  "user_id": "example-user-id"
}
```

Additional useful events:

- `skill.match.completed`
- `skill.load.requested`
- `skill.loaded`
- `skill.load.failed`
- `tool.execution.started`
- `tool.execution.completed`
- `tool.execution.failed`

Avoid logging private book content, sensitive user data, or full prompts unnecessarily.

## 15. Implementation Strategy

Implement incrementally.

### Phase 1: Architecture Inspection

Copilot should inspect the current BookAgent implementation and identify:

- Current Agent entry point.
- System Prompt management.
- DeepSeek API integration.
- Tool Registry and execution loop.
- User context propagation.
- Existing authorization checks.
- Current tests.

Do not modify the code in this phase.

### Phase 2: Skill Infrastructure

Implement:

- Skill Registry.
- Skill metadata schema.
- Skill Loader.
- Skill validation.
- Initial Runtime matching.

Add unit tests.

### Phase 3: Integrate with Existing Agent

Implement:

- Initial Skill loading.
- Skill instruction injection.
- Dynamic `load_skill` function.
- Duplicate-load protection.
- Loading limits.
- Error handling.

Preserve the existing Tool Calling mechanism.

### Phase 4: Initial Skills

Create all four initial Skills:

1. book-discovery
2. collection-analysis
3. reading-recommendation
4. reading-history

Keep them read-only.

### Phase 5: Testing and Evaluation

Test:

- Single-Skill queries.
- Multiple-Skill queries.
- Queries that match no Skill.
- Dynamic Skill loading.
- Duplicate Skill requests.
- Invalid Skill requests.
- Tool Calling after Skill loading.
- User isolation.
- Read-only enforcement.
- DeepSeek API compatibility.

Compare the new implementation against existing Agent behavior to ensure there is no regression.

## 16. Acceptance Criteria

The implementation is accepted when:

1. Existing BookAgent queries continue working.
2. Runtime can match and load Skills based on query metadata.
3. DeepSeek can request additional Skills.
4. Runtime validates every dynamic loading request.
5. Existing Tool Calling remains functional.
6. Skills and Tools have clearly separated responsibilities.
7. User authorization remains enforced.
8. No unauthorized write operation is possible.
9. Skill loading and failures are observable.
10. Automated tests cover the new functionality.

## 17. Non-Goals

This project does not aim to:

- Replace BookAgent with a new Agent framework.
- Replace DeepSeek API.
- Replace the existing Tool Calling mechanism.
- Introduce a full Agent Runtime platform.
- Allow Skills to execute arbitrary Python code.
- Implement automatic book onboarding or metadata modification.
- Introduce multi-agent orchestration.

The primary goal is to introduce a maintainable, extensible Skill Layer into the existing BookAgent architecture with minimal disruption.

## 18. Accepted MVP Clarifications

The following requirements refine the proposed architecture and govern the
initial implementation:

- Runtime matching supports Chinese and English metadata, descriptions, and
  keywords using lightweight keyword/rule matching, including common Chinese
  phrases and variations. A query may match multiple Skills. One match loads
  that Skill; multiple matches load relevant Skills subject to the context
  budget; zero matches preserve existing general BookAgent behavior. Record
  whether a match came from a keyword rule or description match. Avoid broad
  keywords that create false positives. Do not add an LLM classification call.
- Implement all four initial Skills: `book-discovery`,
  `collection-analysis`, `reading-recommendation`, and `reading-history`.
- Dynamic `load_skill` calls count toward the existing tool-call and execution
  round limits. Validate names against the registry; reject disabled and
  unknown Skills; make duplicate loads idempotent; bound dynamic attempts,
  maximum loaded Skills, Skill file size, and instruction-token budget. Return
  structured tool errors for requests that cannot load, and count failed
  requests so they cannot be retried without limit. Every dynamic invocation
  consumes an attempt, including duplicate, invalid, unavailable, and failed
  requests. Initial matches take priority over dynamic Skills.
- Preserve DeepSeek message ordering for both OpenAI structured tool calls and
  the existing DSML parser: retain the assistant tool-call message, execute
  each call, and append one matching result for every tool-call ID before the
  next model request. Support multiple calls. Add Skill content only in a
  protocol-safe form. After dynamic loading, append updated Skill context only
  after the assistant call and all its tool results; the refreshed context must
  include all currently loaded Skills.
- Use existing request correlation for logs. Never log raw user identity,
  delegation credentials, full queries, private book/read data, full system
  prompts, or Skill contents. Skill events may record `request_id`,
  `skill_name`, `load_source`, `match_method`, `duration`, and `status`.
- Preserve `POST /bookview/query`, its service token and delegated credential,
  `run_bookview_query`, `_SYSTEM_PROMPT`, `_TOOLS`, existing argument
  validation, `_read_bookview`, Bookview internal APIs, and current execution
  limits. Extend the existing loop rather than introducing another agent
  framework. Authorization and read-only policy remain enforced by the prompt
  and Runtime; Skills are instructional content, not authorization grants.

Acceptance covers Chinese and multi-Skill matching, zero-match behavior,
dynamic structured tool calls, DSML, assistant/result ordering, limits,
duplicate idempotence, budgets, privacy-safe logs, and existing BookAgent
behavior.