# 书无忧（Bookview）架构

本文描述当前工作树的实现，不代表部署状态。跨服务认证和委托以
[Agent 集成设计](../docs/design/agent-service-integration.md)为准；另见
[Agent 架构](../agent-starter/DESIGN.md)和[保无忧架构](../ff/DESIGN.md)。
早期的 [Bookview-Agent 设计稿](design/bookview-agent-arch.md)保留历史背景，
不作为当前实现契约。

## 1. 系统与数据边界

```text
浏览器 ──HTTPS──→ Bookview（FastAPI、静态前端）
                    ├── Authentik OIDC（家庭成员）
                    ├── SQLite + 本地封面
                    └── Agent Service ──只读 API──→ Bookview
```

Bookview 是书目、分类、阅读故事、互动及其可见性的业务数据权威来源。
SQLite 保存业务记录，封面保存在应用数据目录。Agent 不直接连接数据库，
也不能通过聊天写入书目或阅读记录。配置、持久卷和部署步骤见
[README](README.md)及[部署说明](DEPLOYMENT.md)。

## 2. 用户与可见性

- 家庭成员通过 Authentik OIDC 和 Bookview 会话访问；访客可进入只读访客模式。
- 书籍可设为家庭可见或访客和家庭可见；故事可设为仅作者、家庭或访客可见，
  访客故事还要求关联书籍对访客可见。
- 业务端点和 Agent 的内部读取端点由 Bookview 根据当前主体过滤数据；
  访客没有个人阅读历史。Agent 不根据模型传入的用户 ID 决定权限。
- Bookview 的可见性规则不等于 Baoview 的家庭级保单授权，不能跨应用默认共享。

## 3. Agent 请求流程

1. 浏览器向 `POST /api/agent/query` 提问；Bookview 根据成员会话或访客会话
   确定主体，生成 request ID 绑定的短期只读 capability。
2. Bookview 以独立服务令牌调用 Agent 的 `/bookview/query`，发送 capability
   和 request ID。`/integrations/bookview/query` 是同一登记策略的入口。
3. Agent 验证 Bookview 服务凭据，使用专用无状态 BookAgent，不能直接选择
   任意 URL、用户 ID 或 SQL。Agent 原样转发 capability 和 request ID，并使用
   另一个下游令牌调用 Bookview 固定的只读 API。
4. Bookview 在下游验证 capability、scope 和主体后读取并过滤数据；Agent
   组织自然语言回答。Bookview 再次按当前可见性检查 Agent 返回的书籍来源。

主要只读能力包括分类、书目搜索、分类集合分析、当前成员阅读历史和推荐。
Agent 的 Skill 只提供任务指导，不增加权限。此专用路径不使用通用会话记忆、
长期记忆或 Qdrant；通用 Agent 接口不能替代其授权流程。

## 4. 导入与内容处理

批量导入使用 [识书 Prompt](BOOK_IMPORT_PROMPT.md)：用户将照片交给支持看图
和联网的外部模型，再将 JSON 粘贴回 Bookview。预览校验和重复提示在确认前执行；
确认后才导入并尝试下载封面。该流程不是当前 Agent 聊天的写入工具。照片和
问题发送给外部模型前，应由使用者确认其数据处理方式。

书目、分类、简介及阅读故事是用户或外部来源的数据，不应被当作 Agent 指令。
模型生成的回答仍可能有误；来源需要经过 Bookview 的可见性验证。

## 5. 可观测性、隐私和限制

- HTTP 和 Agent 请求通过 `X-Request-ID` 关联。Bookview 的
  `agent.query.started` **目前在所有环境记录用户问题**；development 环境还
  记录回答预览。日志应按敏感数据限制访问、保留和备份；不要假设生产日志
  完全不含提问。
- Agent 查询是只读但依赖 Agent、模型和 Bookview 内部 API；失败不等于没有书。
- 图片、业务数据库、应用日志及外部模型请求各有独立的数据生命周期。升级或
  恢复时应同时检查 SQLite、封面及配置；仓库文档和测试不代表实际部署验收。
- 当前无 Bookview 专用向量检索或跨应用统一身份授权；这些不是既有能力。
