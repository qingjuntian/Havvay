# FF Agent 架构改造设计

## 目标

将 FF 从“本地表单 + 本地合同 RAG”调整为以下架构：

```text
浏览器 Chat View / 保单管理 UX
              ↓
          FF 后端
       ┌──────┴──────┐
       ↓             ↓
结构化保单 SQLite   Agent HTTP API
       ↑             ↓
       └─── FF 查询工具 ─ 条款知识库 + LLM
```

- 条款知识库与 LLM 归 `agent-starter` 所有。
- FF 保存并查询结构化保单数据。
- 浏览器只访问 FF，不直连 Agent。
- Agent 服务端通过内部 HTTP API 调用 FF 数据工具。
- 不把完整保单列表作为 prompt 发送给模型。
- 首版保留 PDF 字段辅助录入；逐步下线 FF 的合同 RAG。

## 当前约束

`agent-starter` 提供自定义 FastAPI HTTP API，支持 `/query`、`/query/stream` 和 workflow 接口。它当前没有 OpenAI-compatible tool-call 回调协议。已有工具由服务端 `Planner` 选择、`Executor` 执行。因此保单工具应实现并注册在 Agent 服务端，由工具通过 HTTP 查询 FF。

FF 现有保单位于浏览器 `localStorage`，Agent 后端无法直接读取。必须先将权威数据迁移到 FF 服务端 SQLite。

## 实施阶段

### 阶段 1：服务边界与配置

- FF 暴露保单管理、Chat BFF 和 Agent 内部工具接口。
- `agent-starter` 注册保单工具并配置 `FF_BASE_URL`、`FF_AGENT_TOKEN`。
- Agent token 仅保存在环境变量中。
- 用户身份由 FF BFF 建立可信上下文，不能只依赖模型生成的用户信息或 `session_id`。

### 阶段 2：FF 结构化存储

新增 `policy_store.py`：

- SQLite 初始化与 CRUD
- 字段校验和规范化
- 批量导入
- 缴费计划、下次缴费、未来缴费查询
- 家庭保单汇总

保留与现有前端兼容的 camelCase JSON 字段：

```text
id, name, company, policyNumber, insured, type, coverage,
premium, frequency, termYears, startDate, paidInstallments,
paidInstallmentsMode, coverageEnd, beneficiary, bonusStart,
payoutFrequency, payoutAmount, returnRate, notes, createdAt, updatedAt
```

数据库文件为 `data/.ff-policies.sqlite3`。

新增测试 `tests/test_policy_store.py`，覆盖 CRUD、替换导入、日期估算、下一缴费、范围查询和字段校验。

### 阶段 3：FF API

保单管理接口：

```text
GET    /api/policies
POST   /api/policies
GET    /api/policies/{id}
PUT    /api/policies/{id}
DELETE /api/policies/{id}
POST   /api/policies/import
GET    /api/payments/upcoming?from=YYYY-MM-DD&to=YYYY-MM-DD
GET    /api/policies/summary
```

Agent 内部工具接口：

```text
POST /api/internal/tools/query_policies
POST /api/internal/tools/get_policy
POST /api/internal/tools/get_payment_schedule
POST /api/internal/tools/get_upcoming_payments
POST /api/internal/tools/get_family_summary
```

内部接口必须要求 `Authorization: Bearer <FF_AGENT_TOKEN>`，只返回必要字段，并设置结果上限。

### 阶段 4：浏览器数据迁移

- 首次启动从 `/api/policies` 加载数据。
- 若服务端为空且旧 `localStorage` 有数据，提示用户确认后通过 `/api/policies/import` 迁移。
- 新增、编辑、删除、导入和示例数据全部以服务端 API 为权威存储。
- 成功迁移后清除旧 localStorage 数据或标记已迁移。
- 保留 JSON 导出/导入用户体验。

### 阶段 5：Agent 保单工具

在 `agent-starter` 修改：

- `src/tools.py`：增加 FF HTTP 客户端和只读查询工具。
- `src/planner.py`：识别保单、缴费、受益人、家庭保障等问题并生成工具步骤。
- `src/agent.py` / Executor：执行工具，将结果提交给模型总结。

首版采用现有服务端 `Planner/Executor` 模式。后续可再升级为原生 LLM tool calling。

工具输出必须标明来源类型，例如：

```json
{
  "sourceType": "structured_policy",
  "policyId": "policy-123",
  "fields": {}
}
```

### 阶段 6：Chat BFF

FF 提供：

```text
POST /api/chat
POST /api/chat/stream
```

浏览器请求示例：

```json
{
  "message": "我下个月需要交哪些保费？",
  "sessionId": "ff-session-123"
}
```

首版 `/api/chat` 代理 Agent `/query`；随后增加 `/api/chat/stream` 对 `/query/stream` 的 SSE 透传。FF 负责超时、错误转换、会话与可信用户上下文。

### 阶段 7：Chat UX

在 `index.html`、`app.js`、`styles.css` 增加侧边 Chat View：

- 消息历史
- 输入和发送
- 加载、失败与重试
- 流式回答（后续增量）
- 保单数据与条款来源标记
- 合同页码引用
- 清空当前对话

保单列表、详情和编辑功能继续保留。

### 阶段 8：移除 FF 旧 RAG

- Agent 接管条款知识库与检索。
- 停用 FF `/rag-search`、`/rag-documents`、`/index-pdf`。
- `rag_index.py` 先保留为兼容模块，迁移验证后删除。
- 保留 PDFKit/OCR，仅用于合同字段辅助录入。

### 阶段 9：验证与安全

- 服务间请求超时和结果上限
- 最小字段白名单
- Agent Token 鉴权
- 用户数据边界隔离
- 不在 prompt 中发送完整保单数据
- 错误场景和服务不可用提示
- 回答区分结构化档案数据与合同条款来源

端到端验收：

1. 新增、编辑、删除保单后，Agent 能查询到最新结果。
2. Agent 能回答未来缴费日期和金额。
3. Agent 能结合自身条款知识库回答合同问题。
4. 未授权请求无法访问内部工具接口。
5. Agent 或 FF 任一服务不可用时，Chat 返回明确错误。
6. 非流式 Chat 完成后，SSE 流式 Chat 可正常显示。

## 实施顺序

1. FF SQLite 与测试
2. FF 保单与 Internal Tool API
3. 前端从 localStorage 迁移至 API
4. Agent FF Tools
5. Chat BFF
6. Chat View
7. SSE 流式
8. 移除 FF RAG
9. 文档与端到端验证

## 当前里程碑

先完成最小闭环：**服务端保单存储 → FF Tool API → Agent 查询工具 → 非流式 Chat → Chat View**。