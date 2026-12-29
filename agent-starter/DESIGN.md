# Agent Service 架构

本文描述当前工作树的实现，不代表部署状态。服务认证、委托字段和配置以
[跨服务集成设计](../docs/design/agent-service-integration.md)为准；业务数据及权限
分别见 [保无忧](../ff/DESIGN.md) 和 [书无忧](../bookview/DESIGN.md)。

## 1. 职责与边界

Agent 是独立的 FastAPI 服务，负责模型调用、规划和执行、检索、回答及诊断。
Baoview 和 Bookview 分别拥有各自的业务数据、会话和授权规则；Agent 不直接读取
它们的 SQLite。Agent 可以通过登记的只读能力请求数据，但模型生成的参数不能
决定登录身份或扩大权限。

```text
浏览器 → Baoview ──委托──→ Agent ──只读工具 + 同一委托──→ Baoview
浏览器 → Bookview ─委托──→ Agent ──只读 API + 同一委托──→ Bookview
                               ├── 模型服务
                               └── Qdrant（通用 RAG、记忆、保险条款索引）
```

图中 Qdrant 不用于 Bookview 专用问答。模型和 embedding 是否调用外部服务取决于
配置；发送问题或检索片段前，应确认提供商的数据处理方式。

## 2. 入口与执行路径

| 入口 | 用途 | 边界 |
| --- | --- | --- |
| `POST /integrations/baoview/query` | Baoview 认证聊天 | 校验登记服务和签名委托，使用 Baoview Planner/Executor |
| `POST /ff/query` | Baoview 兼容别名 | 使用同一服务策略和委托，不是旧的无认证入口 |
| `POST /integrations/bookview/query`、`POST /bookview/query` | Bookview 聊天 | 校验登记服务并转发 Bookview 的不透明 capability，使用专用 BookAgent |
| `POST /integrations/{service_id}/query` | 已登记服务 | 策略决定 handler、委托方式和工具上下文；登记不自动赋予下游权限 |
| `POST /query` | 通用查询 | 不具有 Baoview 或 Bookview 私有委托；可触发进程内后台任务 |
| `/query/stream`、`/query/multi-agent`、`/query/workflow`、`/tasks` | 通用流式、实验性编排和任务接口 | 不等同于两个业务集成路径，不能假定具有其私有工具或授权上下文 |

`X-Request-ID` 用于关联日志及绑定业务委托，不是身份凭据。Baoview 集成将
客户端 session ID 与服务及已验证主体组合用于内部会话隔离，响应返回原始
session ID；session ID 本身不授予数据访问权限。Bookview 专用路径不使用
通用会话或长期记忆。

## 3. Baoview 路径

1. Baoview 使用经过验证的服务端会话签发委托，连同独立服务令牌发送请求。
2. Agent 验证服务策略、签名、scope、有效期和 request ID，创建请求范围的工具上下文。
3. `BaoviewPlanner` 调用模型选择注册表中的工具、`respond` 或 `clarify`；
   随后验证结构、工具、参数和目标原话。模型异常、坏 JSON 或无效计划明确失败，
   不使用通用 Planner 的关键词回退。
4. `BaoviewExecutor` 只调用注册表绑定的可信 handler；私有工具调用携带
   Baoview 委托、原 request ID 和下游令牌，最终身份、关系和数据由 Baoview 校验。
5. 对识别出的保障问题，按目标保单关联文档限定检索；无法确定证据时不应根据
   险种猜测保障。问题类型识别也是启发式，不能保证覆盖所有表述。

通用 `Executor` 不包含保单结果解释；Baoview 的目标验证、结果校验、条款范围和
业务回复由 `BaoviewExecutor` 负责。Baoview 工具标记其执行上下文，通用执行器
不能直接执行；这个检查只防止适配器误用，不能替代请求委托及下游授权。

注册表位于 [`BAOVIEW_TOOL_REGISTRY`](src/baoview_planner.py)，共用 schema、
handler 和可选校验。成员汇总只允许本人、关系或原话姓名，原始问题由执行器
注入；按成员 ID 查询的旧内部接口不暴露给模型。目标词检查是启发式，不是完整
自然语言解析器；关系能否匹配还取决于 Baoview 中的成员数据。

`query_named_policy` 使用原话中的保单名称片段及可选被保险人姓名，由 Baoview
唯一解析；多份匹配时要求在同一问题中提供更完整名称和被保险人。查询使用服务端
返回的关联文档 ID 限定条款检索，不读取会话或长期记忆；无已索引关联或无检索
证据时不能确认条款。保单名称、成员和多目标检查均为保守启发式，不保证理解
所有表述。

## 4. Bookview 路径

Bookview 使用自己的服务令牌调用 Agent，并提供绑定 request ID 的短期 capability。
Agent 将 capability 视为不透明值，转发给固定的 Bookview 只读 API；Bookview
验证 capability、scope、访客/成员和数据可见性。返回浏览器的来源由 Bookview
再次过滤。

专用 [`bookview_agent.py`](src/bookview_agent.py) 提供分类、书目、集合分析、
当前成员阅读历史和推荐能力，另有只提供指导、不授予数据访问的 Skill。
此路径不使用通用工具、会话记忆或 Qdrant，也不修改 Bookview 数据。

## 5. 检索、状态与运行限制

- Baoview 负责归档 PDF 并提取分页文本；Agent 接收分页文本和元数据，进行脱敏、
  分块、embedding 和保险条款 collection 索引。索引不是 Baoview 的业务事实来源。
- 通用 Planner 使用模型规划，并有确定性回退；`search_web` 是占位实现。
  这与 Baoview 的失败即停止策略不同。
- `Agent.run` 要求检索证据且没有结果时不调用回答模型，默认返回通用提示；
  业务适配器可以提供自己的无证据提示，且仍遵循会话和长期记忆开关。
- 通用 session、任务队列和响应缓存是进程内状态；重启会丢失，多个 worker
  不能共享这些状态。长期记忆使用 Qdrant；不可用时可回退进程内存。当前运行
  建议单 Uvicorn worker，不应将这些机制视为持久任务系统或多租户隔离。
- 安全层不是全面的内容安全或提示注入防护；业务服务仍须验证授权和数据。

## 6. 诊断、隐私与运维

Agent 输出关联 request ID 的结构化日志。`AGENT_ENVIRONMENT=development` 时，
模型输入输出、工具和计划 payload 可能包含私人问题或条款；其他环境默认只记
元数据。具体字段和凭证配置见[集成设计](../docs/design/agent-service-integration.md)。
Bookview 自身的查询日志另有不同策略，见 [Bookview 架构](../bookview/DESIGN.md)。

Agent 可用性依赖模型服务和相关业务服务；索引、会话和缓存应按各自生命周期
管理。变更服务策略、凭证或接口后，应在实际部署环境验证成功和拒绝路径；仓库
测试通过不代表部署已完成。启动、测试和配置见 [README](README.md)。
