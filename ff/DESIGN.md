# Baoview（FF）系统架构与设计

本文描述当前工作树中 FF 的系统边界、OIDC 登录、Agent 契约及数据结构；不代表已部署。跨服务认证和委托以 [Agent 集成设计](../docs/design/agent-service-integration.md) 为准；另见 [Agent 架构](../agent-starter/DESIGN.md)、[Bookview 架构](../bookview/DESIGN.md) 和 [部署说明](README.md#群晖远程访问与-authentik-passkey)。

## 1. 系统架构

Baoview（仓库内部简称 FF）是本地优先的家庭保险档案应用。Baoview 是保单和家庭成员结构化数据的唯一权威来源；Agent 负责自然语言编排、合同知识检索和回答生成，不直接读取 Baoview 数据库。

```mermaid
flowchart LR
    browser["iPhone Safari / 浏览器"] -->|HTTPS| proxy["Synology 反向代理"]
    proxy --> ff["FF 容器\nPython HTTP 服务 + 静态前端"]
    browser <-->|OIDC 浏览器跳转| auth["Authentik\nPasskey / WebAuthn"]
    ff <-->|Discovery、Token、UserInfo| auth
    ff -->|读写| db["data/.ff-policies.sqlite3\n保单 + 家庭成员"]
    ff -->|原始 PDF| documents["data/policy-documents\nNAS 持久卷"]
    ff -->|OIDC session → signed baoview.read delegation\nPOST /integrations/baoview/query| agent["agent-starter\ntrusted-service registry"]
    ff -->|服务令牌 + 分页文本和元数据| agent
    agent -->|FF_AGENT_TOKEN + request-bound delegation| ff
    agent --> kb["Agent 知识库 / 向量存储"]
    agent --> llm["配置的模型服务"]
    ff -. "旧版本机合同索引，不参与当前聊天" .-> oldrag["data/.ff-rag-index.sqlite3"]
```

| 组件 | 职责 | 边界 |
| --- | --- | --- |
| 浏览器 | 保单和家庭成员界面、聊天面板、发起认证 | 只请求 FF，不直接访问 Agent 或数据库 |
| Synology 反向代理 | 提供公网 HTTPS 并转发到 FF 容器端口 `8765` | FF 容器端口不应绕过代理直接暴露公网 |
| Baoview（FF 服务） | 静态资源、会话验证、业务 API、条款 PDF 归档/文字提取、Chat BFF | 保单、家庭成员和条款元数据/提取文本的权威所有者 |
| Authentik | OIDC 身份认证、Passkey/WebAuthn、SSO 会话 | FF 不接触或验证 Face ID、生物特征或 Passkey 私钥 |
| agent-starter | Planner/Executor、合同检索、模型调用及回答 | 业务集成路径校验登记服务；通过带 request-bound 委托的 Baoview 内部工具 API 查询结构化数据，不连 SQLite。通用 `/query` 另行提供 |
| SQLite | 保存 FF 业务数据、条款元数据/提取文本和旧本机合同索引 | 数据库及 `data/policy-documents/` 原件目录应放在群晖持久化存储中并纳入备份 |

Baoview 当前是单进程 Python `ThreadingHTTPServer` 服务，业务模块包括 `src/policy_store.py`、`src/member_store.py`、`src/document_store.py` 和旧版 `src/rag_index.py`。条款 PDF 由 Baoview 提取一次并归档，随后按页文本和元数据经服务令牌保护的标准入库接口发送给 Agent；Agent 使用共享 embedding 配置，将脱敏后的文本块写入配置的保险条款 collection。保单与条款文档通过多对多关联表连接；保单详情支持上传新条款或关联条款库中的已有文档，解除关联不会删除原件。

## 2. 登录与退出流程

### 登录

1. 浏览器访问受保护页面或 API。FF 检查 `ff_session`；没有有效会话时，页面请求跳转到 `/auth/login`，API 请求返回 `401`。
2. FF 读取 OIDC Discovery，生成 `state`、`nonce` 和 PKCE `verifier`，将验证值放入短时 `HttpOnly; Secure; SameSite=Lax` Cookie。浏览器被重定向到 Authentik 公网授权端点，使用 `openid email profile` 和 `S256` PKCE。
3. Authentik 按配置的认证流程验证用户。使用 Passkey 时，WebAuthn 与 iPhone Face ID 由 Authentik 和浏览器完成。认证成功后，Authentik 将浏览器带回 `/auth/callback`。
4. FF 校验 `state`，以授权码、PKCE verifier 和 `client_secret_basic` 在服务端交换 Token。OIDC 服务端请求可按配置走内部 Authentik 地址；浏览器授权与回调仍使用公网 HTTPS 地址。
5. FF 使用 Discovery/JWKS 验证 ID Token 签名、issuer、audience、nonce、`email_verified=true`，并检查邮箱是否在 `FF_OIDC_ALLOWED_USERS`。若有 UserInfo，FF 还校验其 `sub` 与 ID Token 一致。
6. FF 创建有效期 12 小时的 HMAC 签名会话 Cookie。Cookie 含 `sub`、邮箱、显示名和到期时间；不保存 access token、refresh token 或 ID Token。签名不等于加密，Cookie 内容不应被视为保密存储。

### 受保护请求

除健康检查、登录回调、认证状态和必要的认证路由外，业务页面及 API 通过 FF 的会话验证。`/auth/status` 返回当前认证开关、显示名、角色和成员匹配状态；`/health` 用于服务探测。登录会话保存 OIDC `sub`、邮箱、显示名和到期时间，不固化角色。每次请求使用配置的 issuer 与 `sub` 查询 `auth_identities`，再读取对应成员档案中的当前角色，因此权限修改立即生效。首次启动迁移时，将当时 `FF_OIDC_ALLOWED_USERS` 全部记为初始管理员；唯一匹配的成员档案设为管理员，尚未关联的初始白名单账号保留临时引导管理员权限。迁移后新增的允许列表账号默认为只读，除非其成员档案已被管理员设为管理员。Agent 内部工具路由使用独立 Bearer token，不依赖浏览器会话。

### 退出

浏览器导航到 `/auth/logout`。FF 先清除自己的 `ff_session` Cookie，再将浏览器重定向到 Discovery 的 `end_session_endpoint`，携带 `client_id` 和公网首页 `post_logout_redirect_uri`。要同时结束 Authentik 全局 SSO，Provider 的 Invalidation Flow 需设为 `default-invalidation-flow`；默认 Provider invalidation flow 可能只结束 FF 对应的应用会话。Passkey 注册与认证策略、SSO 时长均由 Authentik 管理。

## 3. FF 与 Agent 的交互接口

### 浏览器 → FF Chat BFF

浏览器不直连 Agent。当前聊天使用非流式接口：

```http
POST /api/chat
Content-Type: application/json
```

```json
{
  "message": "我下个月需要交哪些保费？",
  "sessionId": "ff-session-..."
}
```

成功响应包含 `message`、`sessionId` 和 `usage`。`sessionId` 用于 Agent 对话记忆关联，不是用户身份凭据或访问控制依据。FF 将浏览器的 camelCase 字段映射为 Agent 使用的 snake_case 字段。

### FF → Agent

启用 OIDC 时，FF 以 JSON POST 请求 `${AGENT_BASE_URL}/integrations/baoview/query`，超时 90 秒：

```json
{
  "prompt": "我下个月需要交哪些保费？",
  "session_id": "ff-session-..."
}
```

请求携带独立服务令牌、由 FF 根据已验证会话签发的短期 `X-Baoview-Delegation` 和 `X-Request-ID`；Agent 校验登记的服务策略与请求绑定的委托。同步成功响应包含 `response`、`session_id` 和 `usage`。Agent 内部按服务和已验证主体隔离会话标识，响应返回客户端原始 `session_id`；该标识不是身份或授权凭据。

未启用 OIDC 的本机聊天使用通用 `/query`，不会签发 Baoview 委托，也不能调用需要委托的私有 Baoview 工具。`/ff/query` 是受保护的兼容别名。

### Agent → FF 结构化查询工具

Agent 使用 `FF_BASE_URL` 和 `FF_AGENT_TOKEN`，连同原始委托和相同的 request ID 调用 FF。FF 校验令牌、委托、scope 和请求绑定后按工具白名单分派，并在结果中标记 `sourceType: "structured_policy"`。仅有工具令牌不足以调用私有工具。

| Agent 工具 | 模型可提供的目标 / 参数 | 用途 |
| --- | --- | --- |
| `query_policies` | 查询字符串、可选数量 | 结构化保单搜索 |
| `query_named_policy` | 原话中的保单名称片段、可选被保险人姓名 | 唯一匹配保单及其关联的已索引条款 |
| `query_member_policies` | 用户原话中的姓名、可选险种和数量 | 指定姓名的保单 |
| `query_self_policies` | 无 | 已验证当前成员的保单 |
| `query_related_member_policies` | `配偶`、`子女`或`父母` | 服务端唯一解析关系目标后的保单 |
| `get_target_member_insurance_summary` | `self`、关系或原话姓名及对应参数 | 单个成员的保单数、险种和年度保费 |
| `get_family_summary`、`get_family_members` | 无 | 家庭汇总和成员摘要 |
| `get_upcoming_payments` | 起止日期 | 到期缴费 |

Agent 的注册表还包含通用 `calc` 和 `search_web`；后者是占位实现。上述是模型可用工具，不等于 FF 内部 API 的完整列表。原有按 `memberId` 的 `get_member_insurance_summary` 内部工具未暴露给模型；新汇总工具的原始问题由执行器注入，模型不能提供成员 ID。具体 schema 和验证以 [Baoview 注册表](../agent-starter/src/baoview_planner.py) 为准。

结构化工具只返回计算和回答所需的数据；`get_family_members` 使用年龄摘要，不返回出生日期。该接口应只在 Agent 可访问的受控网络中开放，Bearer token 不得进入浏览器代码或日志。

`query_member_policies` 对姓名做规范化后的精确匹配；同名成员返回候选项，不合并其保单。按 `insuredMemberId` 关联保单，并兼容无成员 ID 的旧保单姓名字段。关系查询以已验证主体为起点，依赖成员的历史 `relationship` 标签及主要成员标记，不是通用家庭关系图；成员界面不编辑关系字段，新成员未提供时默认为“其他”，因此可能无法解析关系。姓名和关系的原话检查是保守启发式，并不能保证理解所有自然语言；不能唯一确认目标时应澄清。

保障问题需要目标保单关联的条款证据；不能根据汇总或险种名称推断承保、报销或理赔结果。FF 保存保单与文档的关联，Agent 的检索须限定到相应文档。

按保单名称查询时，服务端在保单名称中匹配用户提供的片段；如提供被保险人姓名，
则再按该姓名精确匹配。找不到或有多份匹配时不选择保单；多份时需在同一问题中
写明更完整名称和被保险人，若仍不唯一则须在保单列表中核对。取消条款关联只
改变保单与文档的关系，不删除 PDF 或 Agent 向量；后续按该保单查询不会再把
解除关联的文档列为该保单的证据。

### 已知接口差异

- 认证聊天使用同步集成路径；未启用 OIDC 的通用 `/query` 可能返回 `202` 和 `task_id`，FF 未实现轮询，可能显示空回答。
- Agent 有通用 `/query/stream` SSE 接口，但 FF 网页聊天仍是非流式。
- 当前业务数据按家庭级共享授权，不提供通用多租户隔离或逐成员保单可见性。

## 4. 数据库设计

### 主业务数据库

文件：`data/.ff-policies.sqlite3`。`src/policy_store.py` 和 `src/member_store.py` 共用此文件，初始化时分别创建表。生产部署应将容器内 `/app/data` 映射到持久化卷；Docker 镜像只创建目录，不会自动保证容器重建后数据仍存在。

| 表 | 主键 | JSON 主数据 | 查询投影列 | 索引 |
| --- | --- | --- | --- | --- |
| `policies` | `id` | `data` 保存规范化后的完整保单对象 | `name`, `company`, `policy_number`, `insured`, `type`, `frequency`, `start_date`, `updated_at` | name、company、insured、start_date |
| `policy_documents` | `id` | `extracted_text` 保存 PDF 提取文本；`metadata` 保存可识别的产品元数据 | 原文件名、SHA-256、页数、提取/索引状态与错误 | 主键；创建时间 |
| `policy_document_links` | `policy_id + document_id` | 无 | 关联时间 | `document_id` |
| `policy_cash_value_records` | `id` | 保底现金价值按估值日期保存，金额以十进制文本存储 | `policy_id`, `valuation_date`, `currency`, 来源、文档引用与时间戳 | policy/date |
| `members` | `id` | `data` 保存规范化后的完整家庭成员对象 | `name`, `email`, `role`, `relationship`, `birth_date`, `is_primary`, `updated_at` | name、relationship、非空邮箱唯一索引 |
| `auth_identities` | `issuer + subject` | 无 | `member_id`, `email` | 主键；member_id 唯一 |
| `auth_users` | 规范化邮箱 | 无 | `display_name`, legacy `role`, `updated_at` | 主键；只供旧角色迁移读取 |
| `auth_settings` | 配置键 | 无 | `value` 保存角色迁移标记 | 主键 |
| `bootstrap_admin_emails` | 规范化邮箱 | 无 | 初次迁移时的白名单管理员快照 | 主键 |
| `bootstrap_admin_members` | 规范化邮箱 | 无 | 初始管理员已关联成员的标记 | 主键 |

保单对象采用 camelCase API 字段，包括 `policyNumber`、`insuredMemberId`、保障/缴费字段及时间戳；成员对象包括可选 `email`、`role`、`birthDate`、`occupationCategory`、`isPrimary` 等字段。JSON `data` 与查询投影列在事务中同步更新。邮箱用于首次关联并必须唯一；稳定授权键是 OIDC `issuer + sub` 到成员 ID 的映射。首次唯一姓名匹配仅用于建立绑定，绑定之后不再依赖姓名。成员档案中的历史 `relationship` 字段继续存储，但当前 UI 不再显示或编辑该字段。旧 `auth_users` 角色只在一次性迁移中读取，运行时授权以成员记录为准。

现金价值由 `src/cash_value_store.py` 管理，单一记录表按估值日期保存保底现金价值；金额由 Python `Decimal` 校验后以两位小数十进制文本存储，不参与浮点运算。首次访问旧数据库时会迁移每份保单、币种和目标日期对应的最新已确认保证值，目标日期转为估值日期，并保留来源、文档、备注和创建信息；未确认、非保证及纯退保金额不迁入。迁移事务完成后删除旧投影表，同时移除现金价值状态字段及旧记录中的退保价值列。现金价值记录可在保单现金价值页后续编辑，也可从两列 CSV（`年度,现金价值`）导入；年度按当年 12 月 31 日作为估值日期，币种使用页面当前筛选值，同保单、币种和日期的记录会覆盖金额，导入在单个数据库事务中完成。当前不存在家庭现金价值资产汇总。

当前使用的现金价值 API：`GET/POST /api/policies/{id}/cash-values`、`POST /api/policies/{id}/cash-values/import`、`PATCH /api/cash-value-records/{id}`。旧版投影 API 已删除。登录家庭成员可读取；新增、修改和导入操作要求管理员权限。现有架构是家庭级共享数据授权，没有逐保单用户所有权或通用审计日志；现金价值记录保留创建人及创建/更新时间，不提供删除实际记录的 API。

### 条款 PDF 原件与 Agent 索引

条款原件保存在 `data/policy-documents/<id>.pdf`，索引记录、完整提取文本和分页文本保存在主业务数据库的 `policy_documents` 表；多对多关联保存在 `policy_document_links` 表。FF 将分页文本、来源元数据和原件哈希提交给 Agent；Agent 不接收原 PDF、不调用 FF 二次提取，只负责脱敏、分块、embedding 和写入 Qdrant collection。FF 记录提取和索引状态；Agent 不直接读取 FF 数据库。删除保单只解除其条款关联，不删除条款文档或原 PDF。群晖部署必须持久挂载 `/app/data`。

### 旧版本机合同索引

文件：`data/.ff-rag-index.sqlite3`，由 `src/rag_index.py` 管理，包含 `documents` 与 `chunks` 表，保留文件哈希、页码、文本片段和向量数据。README 已说明当前聊天使用 Agent 的知识库；这个 FF 本机索引属于旧版独立功能，不会自动同步或参与当前聊天检索。删除或迁移前应先确认没有其他使用方。

### 迁移、备份与保护

- 保单数据库为空时，前端可提示将旧浏览器 `localStorage` 数据迁入服务端；JSON 导入会替换当前保单列表。
- “导出备份”生成 JSON；数据库、旧索引和导出文件当前均未加密。备份需限制访问并验证恢复流程。
- 当前初始化使用 `CREATE TABLE IF NOT EXISTS`，没有独立 schema 版本迁移框架。现金价值状态通过检查现有列后安全 `ALTER TABLE`，并回填旧保单 JSON；现金价值表采用幂等建表，不重建现有数据库或条款附件。
- `insuredMemberId` 是保单对象中的关联标识；现有 SQLite schema 没有声明跨表外键约束。

## 5. 接下来建议

### 优先级 0：先完成群晖真实部署验收

1. 部署前备份现有数据库和配置；确认 `/app/data` 已绑定到稳定的群晖持久化目录。
2. 验证未登录不能读取业务页面/API，已允许邮箱可以通过 iPhone Safari + Passkey 登录，ID Token 邮箱验证与允许列表行为符合预期。
3. 验证登出后 FF Cookie 已清除、Authentik SSO 按 Invalidation Flow 退出、回跳地址正确；确认 FF 容器端口不能被公网绕过反向代理访问。
4. 在部署环境新增/编辑/删除一条测试记录，重启容器后确认数据仍在；执行一次导出并验证恢复。

### 优先级 1：收紧服务间契约

1. 明确未启用 OIDC 时的通用 Agent 长任务契约，不要把 `202` 的 `task_id` 当作空回答。
2. 评估把 Agent `/query/stream` 通过 FF 做 SSE 代理，改善长回答体验，并为断线、超时和取消定义行为。
3. 保持现有双向服务认证及 request-bound 委托，定期验证配置、拒绝路径和密钥轮换；不要将 Agent 无保护地暴露到公网。
4. 给 FF 工具 API 和 Agent Planner 保持一份契约测试，避免有 endpoint 但 Agent 工具未注册的情况。

### 优先级 2：强化数据生命周期与边界

1. 增加数据库 schema 版本与迁移测试；明确删除家庭成员时如何处理引用该成员的保单。
2. 为备份增加加密、保留周期和定期恢复演练；记录谁能访问群晖卷与导出文件。
3. 若未来支持多个家庭或不同家庭成员的差异权限，应先引入明确的 household/tenant ID 和服务端授权边界。当前 `sessionId` 只是对话标识，不能承担数据隔离职责。
4. 明确发送给 Agent/模型的数据最小化策略，并检查生产日志不记录保单正文、Token 或其他不必要的敏感资料。开发模式的 Agent payload 日志可能包含敏感内容。
5. 为关系数据设计明确的维护和迁移方式；在此之前不得假设 UI 新建的成员已有可解析的家庭关系。

## 当前状态摘要

已实现：SQLite 保单/成员/条款存储、PDF 归档及 Agent 索引提交、OIDC 会话、管理员/只读权限、受委托的非流式 Agent 查询和结构化只读工具。待验证/改进：实际部署和恢复验收、通用 `/query` 的 `202` 处理、关系数据维护、SSE 聊天代理和通用数据库 schema 版本管理。