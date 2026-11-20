# 中国与海外双市场合规架构

**来源：** 提取自 `documents/DesignDiscussion/Architecture_design.md` §9
**状态：** 合规设计参考文档
**日期：** 2026-11-12

---

## 双市场架构原则

这是本项目与普通 OpenRouter Clone 最大的架构区别之一。

### Region-aware Architecture

从第一天就把 Region 作为核心概念：

1. Tenant 创建时确定主 Region。
2. 请求只能进入允许的数据处理 Region。
3. Provider Deployment 带有 Region 属性。
4. 请求日志默认保存在所属 Region。
5. Prompt、Response 不默认跨 Region 复制。
6. 密钥按 Region 管理。
7. Region 之间通过受控 API 交换必要的非敏感配置。

**注意：** 逻辑隔离示意图不代表所有控制面数据都可以跨境同步。

## 中国市场特别考虑

需要区分两种商业模式：

- **模式 A：** 向中国开发者销售海外 Provider API 的转售服务。
- **模式 B：** 在中国境内提供 AI API Gateway，并接入境内模型服务。

这两种模式涉及的合同、数据处理和合规要求可能完全不同。

### 产品设计阶段必须研究

- Provider 是否允许商业转售。
- 是否允许代理或转发其 API。
- 数据是否会跨境传输。
- 个人信息处理与跨境数据流动要求。
- 面向境内公众提供生成式 AI 服务时的适用要求。
- 境内云资源、域名、备案和网络服务要求。
- 不同 Provider 的数据保留和训练政策。

**重要提醒：** 不能因为 Provider 提供了 API，就默认拥有再销售该 API 的权利。

**建议：** 上线前分别让熟悉中国个人信息保护、数据出境和生成式 AI 监管的律师，以及目标海外市场的律师进行业务模式审查。具体义务要根据实际运营主体、客户、用户、数据类型和服务范围判断。

## Provider Registry 合规字段

建议增加 `ProviderCompliance` 字段：

```
ProviderCompliance
  ├── commercial_resale_allowed
  ├── proxy_access_allowed
  ├── supported_regions
  ├── data_processing_region
  ├── data_retention_policy
  ├── training_data_policy
  ├── zdr_supported
  ├── compliance_review_status
  ├── contract_reference
  └── review_expiry_date
```

**关键：** 这些字段应该参与 Router 的 Candidate Filtering，而不只是展示给管理员。

---

**相关文档：**
- 路由策略与候选过滤见 `documents/design/Doc_01_Request_Lifecycle_Intelligent_Routin.md` §5
- 安全与租户契约见 `documents/design/Doc_03_Cross_Document_Architecture_Contract.md` §12
- 安全设计（规划中）见 Document 05 — Tenant & Security Design
