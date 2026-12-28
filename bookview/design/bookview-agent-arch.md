# Bookview + Agent 集成架构与实现设计

**文档版本：** 1.0  
**状态：** 历史方案，保留设计背景；不是当前实现或授权契约。当前实现见 [Bookview 架构](../DESIGN.md) 和 [Agent 集成设计](../../docs/design/agent-service-integration.md)。本文中的待实现清单、示例接口与信任假设可能已经过时。

**适用项目：** Bookview、Agent Service（agent-starter）  
**目标读者：** GitHub Copilot、开发人员  
**设计范围：** Bookview 第一阶段 AI 能力集成

---

## 1. 项目目标

在现有 Bookview 家庭藏书管理系统基础上，引入 Agent Service，提供自然语言驱动的藏书查询、藏书分析、阅读历史分析和个性化阅读推荐能力。

本次集成采用：

- Bookview 继续负责用户认证、业务数据、数据权限和持久化。
- Agent 负责理解自然语言、规划数据查询、调用 Bookview API、分析数据并生成回答。
- Agent 不直接访问 Bookview SQLite。
- Agent 不自动修改 Bookview 的任何业务数据。
- Agent 仅作为内部服务使用，不开放公网访问。

### 1.1 第一阶段功能范围

| 功能 | 说明 |
|---|---|
| 自然语言藏书查询 | 根据用户问题查询书籍，例如查找某个主题、作者或类别的书 |
| 语义检索 | 根据自然语言含义查找相关书籍，可逐步增强检索能力 |
| 藏书主题和集合分析 | 分析家庭藏书的类别、主题、分布及特点 |
| 阅读历史分析 | 根据可访问的阅读记录和阅读故事分析阅读情况 |
| 个性化阅读推荐 | 根据用户有权访问的阅读历史和藏书生成推荐 |

第一阶段不要求一次性实现所有高级能力。应先建立稳定、安全的 Bookview-Agent 集成基础，再逐步实现上述功能。

### 1.2 明确排除的功能

Agent 不参与以下业务：

- 书籍 onboarding。
- ISBN 识别。
- 创建书籍记录。
- 自动分类或自动打标签。
- 自动补充、修正书籍 metadata。
- 修改已有书籍信息。
- 创建或修改阅读记录。
- 自动执行任何 Bookview 业务写操作。

Agent 可以提出建议，但所有业务数据修改仍然由用户通过 Bookview 原有功能完成。

---

## 2. 现有系统架构

### 2.1 Bookview

Bookview 是家庭藏书和阅读记录的唯一业务数据来源。

技术基础：

- FastAPI
- SQLite
- Authentik OIDC
- Signed Session Cookie

主要业务数据：

- Books
- Categories
- Members
- Reading Footprints
- Reading Stories
- Comments
- Likes
- Notifications

SQLite 是唯一事实来源（Source of Truth）。

Bookview 已有的读取能力包括：

- `GET /api/books`
- `GET /api/books/{book_id}`
- `GET /api/categories`
- `GET /api/catalog/search`
- `GET /api/books/{book_id}/reading-footprints`
- `GET /api/reading-stories`
- `GET /api/statistics/categories`
- `GET /api/statistics/annual`

现有代码和 API 应优先复用，不要在没有必要的情况下重复实现业务逻辑。

### 2.2 Agent Service

现有 `agent-starter` 是独立的 FastAPI Agent Service。

已有能力包括：

- LLM Provider Integration
- Query Processing
- Retrieval
- Qdrant Integration
- Conversation Memory
- Streaming
- Workflow / Task

但现有通用 Query 路径可能会写入 Conversation Memory 和 Qdrant Memory，也支持比 Bookview 第一阶段需要的范围更广的 Planner、Workflow 和工具调用。

因此，本次集成不能直接把普通 `/query` 当作 Bookview 的生产集成接口。

应增加专用的 Bookview Agent 执行路径，并与现有通用 Agent 功能隔离。

### 2.3 当前架构审查发现的问题

实现前需要重点处理：

1. Bookview 当前内部 Catalog Search API 虽然有 Service Token 保护，但没有完整执行 Guest / Member 可见性过滤，不能直接作为新的 Agent 数据访问边界。
2. Agent 普通 Query API 当前缺少统一的 Service Authentication。
3. Agent 普通 Query 路径可能持久化用户 Prompt 和 Response。
4. Agent 的长期记忆检索存在跨 Session 隔离不足的问题。
5. 现有 Qdrant Collection 是否适合 Bookview 尚未确认。

这些是本次实现需要检查和解决的问题，不代表需要全面重构现有 Agent。

---

## 3. 总体架构决策

### 3.1 核心职责

| 组件 | 职责 |
|---|---|
| Bookview UI | 用户输入自然语言问题，展示 Agent 回答 |
| Bookview API | 验证用户 Session、确定用户身份、生成 Request ID、调用 Agent |
| Agent Service | 理解问题，决定需要哪些数据，调用 Bookview API，分析并生成回答 |
| Bookview Read APIs | 提供权限过滤后的书籍、分类、阅读记录和统计数据 |
| SQLite | Bookview 业务数据唯一事实来源 |
| LLM Provider | 提供语言理解和生成能力 |

### 3.2 交互流程

```text
User
  |
  v
Bookview UI
  |
  v
Bookview FastAPI
  |
  | 1. Verify existing session
  | 2. Resolve user identity / role
  | 3. Generate request_id
  |
  | POST Agent Query
  v
Agent Service
  |
  | 4. Understand user query
  | 5. Decide which data is needed
  |
  | GET Bookview Read APIs
  v
Bookview Internal APIs
  |
  | 6. Verify internal service token
  | 7. Apply user visibility rules
  | 8. Return authorized data
  |
  v
Agent Service
  |
  | 9. Analyze authorized data
  | 10. Generate answer and references
  |
  v
Bookview FastAPI
  |
  | 11. Validate response references if needed
  |
  v
Bookview UI
```

### 3.3 一个重要原则：Agent 主动获取数据

本项目采用 Agent-driven API Retrieval。

Bookview 不需要在每次请求开始时将所有书籍、阅读记录和统计信息全部传给 Agent。

Agent 根据用户 Query 自行判断：

- 是否需要查询书籍。
- 是否需要查询分类。
- 是否需要查询阅读故事。
- 是否需要查询阅读历史。
- 是否需要查询统计信息。
- 是否需要组合多个 API 结果。

例如：

用户问：

> 我们家有哪些关于人工智能的书？最近一年我读过哪些相关书籍？还有什么值得推荐？

Agent 可以依次调用：

1. Bookview 书籍搜索 API。
2. Bookview 分类 API（如果需要）。
3. 当前用户可访问的阅读历史 API。
4. 必要时调用统计 API。

然后综合结果生成回答。

**Agent 负责决定查询什么，Bookview 负责决定允许返回什么。**

---

## 4. 权限与安全设计

本项目采用适合当前家庭内部应用的轻量级权限设计。

不引入复杂的企业级多租户权限体系。

### 4.1 网络访问边界

- Agent Service 不开放公网入口。
- Agent 只允许通过内部服务网络访问。
- FF / Bookview 通过内部服务地址调用 Agent。
- Agent 通过内部服务地址调用 Bookview API。
- 不需要为 Agent 增加 Cloudflare 公网 Route。
- 不需要为本次集成引入独立 OAuth Authorization Server。

注意：Agent 调用外部 LLM Provider 时，仍可能需要出站网络访问。Agent 不开放公网不等于 Agent 完全没有外网出站连接。

### 4.2 Service Authentication

内部服务调用使用独立的 Service Token。

建议使用两个独立配置：

**Bookview → Agent**

- Bookview 保存 `AGENT_SERVICE_TOKEN`。
- Agent 验证该 Token。
- 用于确认请求来自允许调用 Agent 的内部服务。

**Agent → Bookview**

- Agent 保存 `BOOKVIEW_AGENT_API_TOKEN`。
- Bookview 内部 Agent API 验证该 Token。
- 用于确认请求来自 Agent Service。

两个 Token 不应混用。

要求：

- Token 只保存在服务端环境变量或现有 Secret 配置中。
- 不发送给浏览器。
- 不写入日志。
- 不提交到 Git。
- 使用常量时间比较或安全的认证机制进行 Token 验证。
- 缺少 Token 时，Agent 集成应明确失败，而不是静默降级为匿名访问。

### 4.3 用户身份传递

Bookview 是用户身份的来源。

用户请求进入 Bookview 后：

1. Bookview 验证现有登录 Session。
2. Bookview 从可信 Session / 服务端成员记录中解析当前用户身份。
3. Bookview 确定当前用户是 Family Member 还是 Guest。
4. Bookview 将用户上下文传给 Agent。
5. Agent 调用 Bookview API 时，继续携带该用户上下文。

建议的用户上下文：

```json
{
  "principal_type": "member",
  "member_id": "member-123"
}
```

Guest 示例：

```json
{
  "principal_type": "guest",
  "member_id": null
}
```

以上仅为接口设计示例。实际字段和 ID 格式需要 Copilot 检查现有 Member、Session 和 Guest 实现后确定。

重要约定：

- 浏览器不能自行指定有权访问的 `member_id`。
- 用户身份由 Bookview 根据现有 Session 得出。
- Agent 不通过 Prompt、`session_id` 或用户自行填写的身份信息识别用户。
- Agent 传回的用户上下文用于在 Bookview 内部执行查询范围控制。
- Bookview 的数据可见性规则仍然是最终依据。

本项目接受一个明确的信任假设：Agent 是内部可信服务，持有 Bookview 内部 API Token。当前阶段不要求防御一个已经被完全控制的 Agent 服务伪造其他内部用户身份的场景。

因此，MVP 不需要 JWT Delegation、复杂的短时用户委托凭证或独立授权服务器。

### 4.4 Guest 数据访问规则

<badge color="success">必须满足的安全要求</badge>

Guest 只能访问 Guest 已经被允许查看的数据。

Bookview 必须在 API / Store 查询层执行过滤，而不是依赖 Agent 自觉遵守权限。

现有可见性规则应保持：

**Books**

- Guest 只能访问 `guest` 可见的书籍。
- Family Member 可以访问 `family` 和 `guest` 可见的书籍。

**Reading Stories / Reading Footprints**

- Guest 只能访问允许 Guest 查看、且关联书籍也对 Guest 可见的内容。
- Family Member 可以访问 `family` / `guest` 可见的内容，以及自己的 `self` 内容。
- Family Member 不能访问其他成员的 `self` 内容。

其他业务对象如统计数据，也必须使用对应的权限范围。

特别要求：

- 不允许通过 Agent API 绕过现有 visibility 规则。
- 不允许先获取全部数据再由 LLM 判断哪些可以返回。
- 不允许将 Guest 查询结果与 Family Member 的私人阅读数据混合。
- 不允许 Guest 通过自然语言提示诱导 Agent 获取家庭成员的私人数据。

### 4.5 现有 Catalog Search API

当前内部 Catalog Search API 已有 Service Token 保护，但没有完整传递 Guest / Member visibility context。

Copilot 必须检查该接口及其 Store 调用。

可以选择：

- 修复并扩展现有 API，使其支持可信用户上下文和正确的权限过滤；或者
- 新增专用 Agent Read-only API。

优先复用现有查询逻辑，避免重复维护两套权限规则。

---

## 5. API 设计

以下是建议的接口职责和命名。Copilot 应先检查现有路由、数据结构和命名习惯，再决定具体路径。不要为了匹配本文件而破坏现有 API 兼容性。

### 5.1 Bookview → Agent

建议新增专用接口：

`POST /api/agent/query`

请求示例：

```json
{
  "request_id": "01234567-89ab-4cde-8123-456789abcdef",
  "query": "帮我找一些关于人工智能的书，并分析我的阅读情况",
  "user_context": {
    "principal_type": "member",
    "member_id": "member-123"
  }
}
```

HTTP Header：

```http
Authorization: Bearer <AGENT_SERVICE_TOKEN>
X-Request-ID: 01234567-89ab-4cde-8123-456789abcdef
Content-Type: application/json
```

要求：

- 仅允许已认证的 Bookview 内部服务调用。
- `request_id` 由 Bookview 生成。
- `user_context` 由 Bookview 服务端生成。
- Agent 不允许把用户上下文写入长期记忆。
- 不接受浏览器直接调用该内部接口。

Agent 响应示例：

```json
{
  "request_id": "01234567-89ab-4cde-8123-456789abcdef",
  "status": "success",
  "answer": "根据目前可以访问的藏书，我找到了以下几本相关书籍……",
  "references": [
    {
      "type": "book",
      "id": "book-001",
      "title": "Example Book"
    }
  ]
}
```

失败时返回明确的错误状态和安全的错误信息。

### 5.2 Agent → Bookview

Agent 通过 Bookview 内部 Read-only APIs 获取数据。

建议能力：

| 能力 | 建议接口 | 说明 |
|---|---|---|
| 书籍列表和搜索 | `GET /api/agent/books` | 支持关键词、分类、分页等 |
| 书籍详情 | `GET /api/agent/books/{book_id}` | 获取指定书籍详情 |
| 分类 | `GET /api/agent/categories` | 获取可访问分类 |
| 阅读故事 | `GET /api/agent/reading-stories` | 根据权限获取阅读故事 |
| 阅读历史 | `GET /api/agent/reading-history` | 获取限定范围的阅读记录 |
| 统计信息 | `GET /api/agent/statistics` | 获取权限范围内的统计信息 |

这些路径是建议方案，不是要求必须逐个创建。

Copilot 应评估已有 API 能否安全复用，并尽可能复用现有 Store 查询方法。

### 5.3 Agent → Bookview API 请求示例

```http
GET /api/agent/books?query=artificial%20intelligence
Authorization: Bearer <BOOKVIEW_AGENT_API_TOKEN>
X-Request-ID: 01234567-89ab-4cde-8123-456789abcdef
X-Principal-Type: member
X-Member-ID: member-123
```

Guest 请求示例：

```http
GET /api/agent/books?query=artificial%20intelligence
Authorization: Bearer <BOOKVIEW_AGENT_API_TOKEN>
X-Request-ID: 01234567-89ab-4cde-8123-456789abcdef
X-Principal-Type: guest
```

具体使用 Header、Query Parameters 还是内部请求对象，由 Copilot 根据现有 API 习惯确定。

无论采用哪种传递方式，Bookview 都必须验证 Service Token，并根据上下文执行权限过滤。

### 5.4 数据返回要求

Bookview API 返回：

- 结构化 JSON。
- 仅包含当前用户有权访问的数据。
- 支持合理分页和结果数量限制。
- 尽量只返回 Agent 当前任务需要的字段。

不要默认返回所有字段。

例如，简单的藏书搜索不需要返回所有评论、点赞、完整阅读故事和家庭成员资料。

---

## 6. Agent 执行模式

### 6.1 专用 Bookview Agent 路径

新增一个专门用于 Bookview 的 Agent 执行入口。

可以复用现有 LLM Provider、Prompt、模型调用等基础设施，但不应直接复用带有副作用的通用执行路径。

建议逻辑：

1. 验证 Bookview Service Token。
2. 解析请求和用户上下文。
3. 验证支持的 operation / capability。
4. 根据用户 Query 判断需要的数据。
5. 通过 Bookview API 获取数据。
6. 分析数据并生成答案。
7. 返回答案和引用。
8. 记录安全的执行日志。

### 6.2 Stateless / Read-only

Bookview 第一阶段请求必须采用无状态执行模式。

要求：

- 不写 Conversation Memory。
- 不写 Long-term Memory。
- 不向 Qdrant 写入用户 Prompt 或 Response。
- 不使用默认共享 `session_id` 保存 Bookview 用户上下文。
- 不执行通用 Planner / Workflow / Task 的副作用路径。
- 不允许执行修改 Bookview 数据的工具。
- 不允许 Agent 直接访问 Bookview SQLite。
- 不允许 Agent 自行执行 SQL。

这里的 Read-only 不仅指不修改 SQLite，也包括不在 Qdrant、Memory、Cache 等派生存储中持久化私人用户信息。

### 6.3 缓存策略

第一阶段优先关闭 Bookview 个性化请求的跨请求响应缓存。

如果后续确实需要缓存：

- 必须考虑用户和可见性范围。
- 不能让一个成员生成的私人回答被 Guest 或其他成员复用。
- 不能仅根据 Prompt 或 Model 作为缓存 Key。
- 必须有明确的失效策略。

---

## 7. Qdrant 与语义检索

Qdrant 不是本次 MVP 的强制依赖。

目前不能假设现有 Agent Qdrant Collection 可以直接用于 Bookview。

### 第一阶段

优先采用：

1. Agent 调用 Bookview API 获取权限过滤后的候选书籍。
2. Agent 使用 LLM 对候选数据进行分析和相关性判断。
3. 返回有依据的结果。

对于现有藏书规模，如果 API 返回的数据量可控，这种方式足以作为初始实现。

### 后续阶段

当实际检索效果或数据规模证明有必要时，再评估：

- Bookview 独立 Collection。
- 书籍 Embedding。
- 向量检索。
- Hybrid Search。
- 可见性过滤。
- 数据更新和删除同步。

如果引入 Qdrant：

- 不得直接复用 Agent Memory Collection。
- 不得直接复用保险文档 Collection。
- 必须明确 Collection 所属业务。
- 必须有数据更新、删除和重建机制。
- 必须在检索阶段执行权限过滤，而不是检索后再依赖 LLM 筛选。

不要在本次实现中未经确认就创建新的 Qdrant Collection 或修改现有 Collection。

---

## 8. Request ID 与日志

Request ID 必须贯穿完整调用链。

### 8.1 Request ID 生成与传播

- 最外层 Bookview 生成 Request ID。
- Bookview → Agent 使用 `X-Request-ID`。
- Agent → Bookview API 原样传递 `X-Request-ID`。
- Agent 返回时保留相同 Request ID。
- 如果 Agent 内部产生子任务，可以额外使用 `workflow_id`，但不能替代原始 Request ID。

调用链示例：

```text
Bookview
  request_id = abc-123
       |
       v
Agent
  request_id = abc-123
       |
       v
Bookview API
  request_id = abc-123
       |
       v
Agent / LLM
  request_id = abc-123
       |
       v
Bookview Response
  request_id = abc-123
```

### 8.2 结构化日志

Bookview 和 Agent 尽量采用统一的 JSON Logging 约定。

建议记录：

- timestamp
- level
- service
- event
- request_id
- operation
- duration_ms
- status
- result_count
- provider
- model
- token_usage（如可获取）
- error_type

建议事件：

```text
bookview.agent.request.started
bookview.agent.request.completed
bookview.agent.request.failed

agent.bookview.query.started
agent.bookview.api.called
agent.bookview.api.completed
agent.bookview.query.completed
agent.bookview.query.failed
```

### 8.3 禁止记录的信息

不要记录：

- Service Token。
- 用户 Session Cookie。
- 完整用户 Prompt。
- 完整模型 Context。
- 私人阅读故事正文。
- 用户 Email。
- 完整书籍内容或其他不必要的私人数据。

日志应能回答：

- 哪个请求失败？
- Agent 调用了哪些 API？
- 哪个 API 耗时最长？
- 请求使用了哪个 Provider / Model？
- 最终返回了多少条结果？
- 是否发生权限拒绝或 Provider 错误？

不应通过日志还原完整私人对话内容。

### 8.4 Grafana / Loki

沿用当前 NAS 上已有的日志采集体系：

- Alloy
- Loki
- Grafana

不需要为 Bookview-Agent 集成再部署一套独立日志系统。

---

## 9. 错误处理

至少覆盖以下情况：

| 场景 | 处理方式 |
|---|---|
| Bookview Session 失效 | 由 Bookview 返回认证错误 |
| Guest 请求不允许的功能 | 返回明确的权限错误 |
| Agent Service Token 无效 | 拒绝请求 |
| Bookview API Token 无效 | Bookview 内部 API 拒绝请求 |
| Bookview API 不可用 | Agent 返回可识别的依赖服务错误 |
| LLM Provider 不可用 | 返回 Provider 错误，不伪造答案 |
| 查询结果为空 | 返回正常的空结果说明 |
| Agent 返回无效引用 | Bookview 不展示未经验证的业务引用 |
| Request ID 缺失 | 外层 Bookview 生成并贯穿后续调用 |

不要将内部 Token、异常堆栈或服务端敏感配置返回给浏览器。

---

## 10. 第一阶段实施计划

### P0：集成基础和权限边界

这是启用任何 Agent-backed Bookview 请求前必须完成的部分。

**Bookview**

- 检查当前 Session / Guest / Member 身份模型。
- 确定如何从 Session 得到可信用户上下文。
- 检查现有内部 Catalog Search API。
- 修复或新增权限过滤的 Agent Read-only APIs。
- 确保 Guest 只能查询 Guest 可见数据。
- 确保 Member 的 `self` 阅读记录不会泄漏给其他成员。
- 增加 Bookview → Agent 的服务端调用。
- 生成并传播 Request ID。

**Agent**

- 增加专用 Bookview Query Endpoint。
- 增加 Bookview → Agent Service Token 验证。
- 增加 Agent → Bookview API Service Token。
- 增加 Bookview API Client。
- 实现用户上下文传递。
- 实现 Stateless / Read-only 执行路径。
- 禁用 Bookview 请求的 Conversation Memory 和 Qdrant Memory 写入。
- 禁止使用未经允许的通用 Workflow / Task / Tools。

**测试**

- Guest 不能查询 Family-only 书籍。
- Guest 不能查询 Family-only 阅读故事。
- Guest 不能查询 Member 的 self-only 阅读记录。
- Family Member 可以查询 family / guest 可见书籍。
- Family Member 可以查询自己的 self-only 阅读记录。
- Family Member 不能查询其他成员的 self-only 阅读记录。
- 未授权请求不能调用 Agent。
- 无效 Service Token 被拒绝。
- Bookview API 不可用时能正确处理。
- Bookview Agent 请求不会写入 Conversation Memory / Qdrant Memory。
- Request ID 在整个链路中保持一致。

### P1：第一阶段业务能力

在 P0 完成后逐步实现：

1. 自然语言藏书查询。
2. 主题和集合分析。
3. 阅读历史分析。
4. 个性化阅读推荐。
5. 返回书籍引用及来源信息。
6. 完善 Grafana 日志和调用耗时观测。

### P2：后续优化

根据实际使用情况再决定：

- Semantic Search。
- Qdrant 独立 Bookview Collection。
- Hybrid Search。
- 更复杂的推荐策略。
- 搜索质量评估。
- Agent 多轮对话能力。

不要因为现有 Agent 已经有 Qdrant 或 Memory，就将这些能力强行引入第一阶段。

---

## 11. 验收标准

本次集成完成后，应满足以下条件。

### 权限

- [ ] Agent 不能通过任何 Bookview 内部 API 绕过 Guest 权限。
- [ ] Guest 无法通过 Prompt Injection 获取 Family-only 数据。
- [ ] Guest 无法获取任何成员的 self-only 阅读数据。
- [ ] Family Member 无法获取其他成员的 self-only 数据。
- [ ] 权限规则在 Bookview API / Store 层执行。

### 数据边界

- [ ] Bookview SQLite 仍然是唯一业务数据来源。
- [ ] Agent 不直接访问 SQLite。
- [ ] Agent 不修改 Bookview 业务数据。
- [ ] Agent 不执行书籍创建、分类、标签、阅读记录等写操作。
- [ ] Bookview Agent 请求不写入 Conversation Memory / Qdrant Memory。

### 服务安全

- [ ] Agent 不开放公网访问。
- [ ] Bookview → Agent 使用 Service Token。
- [ ] Agent → Bookview API 使用独立 Service Token。
- [ ] Token 不出现在浏览器、日志或 Git 仓库中。

### 可观测性

- [ ] Request ID 能贯穿 Bookview → Agent → Bookview API → Agent → Bookview。
- [ ] 能在 Grafana / Loki 中按 Request ID 查询调用链相关日志。
- [ ] 能识别 API 调用失败、LLM Provider 错误和耗时异常。
- [ ] 日志不包含完整私人 Prompt 或阅读故事正文。

### 功能

- [ ] 用户可以通过自然语言查询藏书。
- [ ] Agent 能按需调用多个 Bookview API。
- [ ] Agent 回答可以引用实际存在的书籍记录。
- [ ] 用户可以使用 Agent 分析阅读历史。
- [ ] 用户可以获取基于授权数据的阅读推荐。
- [ ] Agent 只提供建议，不自动修改业务数据。

---

## 12. GitHub Copilot 实施指令

请按照以下要求开展工作。

### 第一步：重新审查代码

先检查当前仓库的实际状态，不要仅依赖本设计文档中的历史代码路径。

重点检查：

**Bookview**

- `src/main.py`
- `src/store.py`
- `tests/test_api.py`
- 认证、Guest Session、Member、visibility 相关实现
- 现有内部 Agent API
- Request ID 和结构化日志实现

**Agent**

- `src/main.py`
- `src/agent.py`
- `src/memory.py`
- `src/vector_store.py`
- `src/model_provider.py`
- 相关 tests
- Docker Compose 和部署配置

确认：

1. 哪些现有 API 可以复用？
2. 哪些接口存在权限问题？
3. Agent 当前哪些调用会写入 Memory / Qdrant？
4. 如何最小化增加专用 Stateless Query 路径？
5. 两个服务当前如何通过 Docker Network 互相访问？
6. 当前日志格式和 Request ID 实现如何复用？

### 第二步：输出 Implementation Plan

在开始修改代码之前，先输出：

- 当前代码与设计文档的差异。
- 需要修改的文件。
- 新增的 API。
- Service Token 配置方案。
- 用户身份上下文传递方式。
- 权限过滤实现方式。
- Stateless Agent 实现方式。
- 测试计划。
- 部署配置变更。

如果发现设计与现有代码冲突，先说明冲突和建议，不要自行扩大项目范围。

### 第三步：分阶段实现

建议按以下顺序：

1. Bookview API 权限过滤及测试。
2. Agent Service Authentication。
3. Agent → Bookview API Client。
4. Stateless Bookview Agent Query。
5. Bookview → Agent Integration。
6. Request ID 和结构化日志。
7. 功能测试和权限回归测试。

每个阶段完成后运行相关测试。

### 第四步：保护现有系统

本次工作不得擅自：

- 修改现有书籍和阅读记录数据。
- 执行 SQLite Schema Migration，除非确有必要并先说明。
- 删除或重建现有 Qdrant Collection。
- 修改 FF 现有 PDF 索引逻辑。
- 修改 Authentik Provider / Application。
- 修改现有 NAS Docker Network。
- 修改现有 Cloudflare Tunnel 配置。
- 改变现有家庭成员登录行为。
- 破坏现有 Agent 通用 API 和 FF 集成。

如果必须修改共享的 Agent 代码，应保持原有 FF 功能兼容，并增加回归测试。

### 第五步：交付报告

实现完成后提供：

- 修改文件清单。
- 新增 API 清单。
- 新增环境变量清单。
- 权限控制实现说明。
- Guest / Member 权限测试结果。
- Stateless / Read-only 测试结果。
- Request ID 追踪测试结果。
- 是否需要部署配置更新。
- 是否需要 NAS 手动操作。
- 尚未完成的事项和风险。

**重要：本设计文档授权的是 Bookview 第一阶段 Agent 集成，不是对整个 Agent Service 的全面重构，也不是对现有生产 NAS 环境进行未经确认的变更。**
