# 云枢智算（PivotCloud）

## 企业级跨云大模型供给与智能调度基础设施

### 商业计划书暨项目立项方案

**版本：V0.2**\
**文档状态：立项讨论稿**\
**目标读者：公司管理层、BD 团队、潜在投资人、核心项目团队**\
**预算口径：人民币**

---

# 一、执行摘要

## 1.1 项目定位

云枢智算（PivotCloud）定位为面向企业 AI 应用的跨云大模型供给与智能调度基础设施。

随着大模型从单点 API 调用逐步进入企业生产系统，企业面临的问题已经不再只是能否访问某一个模型，而是如何在多 Provider、多模型、多 Deployment 的环境下，实现稳定接入、成本管理、用量核算、智能调度和企业级治理。

PivotCloud 通过统一的技术平台，建设两条相互协同但产品边界清晰的业务线：

- **PivotCloud Direct：企业级模型供给与 Usage/Billing 管理服务。** 面向现有及新增企业客户，提供官方 Provider 资源接入、客户凭证管理、Usage 采集、成本核对和客户账单能力。
- **PivotCloud Router：企业级 LLM Gateway 与智能路由服务。** 面向 AI 应用开发团队、Agent Platform Builders 和企业 AI 平台团队，提供统一模型 API、多 Provider 路由、故障切换、成本治理及面向 Coding Workload 的优化能力。

两条业务线共享必要的平台基础能力，但在 Provider 凭证、资源池、客户权限、数据访问和业务账务边界上保持隔离。

## 1.2 为什么现在建设

企业 AI 应用正在从试验阶段走向生产阶段，模型调用量、供应商数量和业务复杂度持续增加。

企业需要解决的核心问题包括：

1. 多 Provider、多模型的接入与维护成本。
2. Provider 可用性、延迟、限流和价格变化带来的不确定性。
3. 企业内部不同团队、项目和客户之间的 Usage 归属与成本核算。
4. Agent 和 Coding Workload 的多轮调用、长任务连续性及成本控制。
5. 模型选择不能只追求 Token 价格，还必须考虑质量、成功率、延迟和任务完成成本。

单纯的 Token 转售或 API 聚合难以充分解决这些问题。PivotCloud 的战略方向是从模型资源供给进一步延伸至企业级调用管理和智能调度基础设施。

## 1.3 双引擎业务模型

| 业务线               | 核心定位              | 主要客户                               | 核心价值                    |
| ----------------- | ----------------- | ---------------------------------- | ----------------------- |
| PivotCloud Direct | 企业模型供给及账单管理       | 现有企业客户、需要官方 Provider 资源的企业         | 稳定供给、资源管理、Usage 透明、账单可信 |
| PivotCloud Router | 多模型 Gateway 与智能路由 | AI 应用开发团队、Coding Agent 团队、企业 AI 平台 | 统一接入、可靠性、成本优化、任务级路由     |

Direct 以现有客户关系、Provider 采购能力和运营经验为基础，承担业务稳定和现金流支撑作用。

Router 是面向未来的产品增长引擎，目标是逐步从通用 Gateway 发展为具备 Workload-aware Routing 和企业级治理能力的产品。

## 1.4 MVP 建设目标

本项目采用双产品线、分阶段交付的方式推进。

**Direct MVP：**

建立从客户、Provider 资源和凭证管理，到 Usage 采集、客户归属、Provider Billing 采集、对账和客户账单生成的业务闭环。

**Router MVP：**

建立可供真实客户使用的多 Provider LLM Gateway，具备基础路由、能力约束、请求级计量、可靠的计费基础，并为 Coding Workload 提供 Task-aware Metadata 和 Session Stickiness 等扩展能力。

MVP 不建设完整 Agent Runtime，不提前投入复杂的自主路由模型训练和强化学习系统。

## 1.5 投入计划

建议采用以下资金规划：

| 资金层级        | 规划金额           | 用途                           |
| ----------- | -------------- | ---------------------------- |
| MVP 建设与验证   | 650–900 万元     | Direct、Router 及共享平台基础能力建设    |
| 首年产品建设与商业验证 | 1,000–1,500 万元 | MVP、产品迭代、客户试点、商业验证和必要扩充      |
| 公司级战略资金框架   | 3,000 万元       | 产品研发、业务扩张、Provider 预付款及营运资金等 |

上述金额是不同层级的规划口径，不应简单相加。3,000 万元是公司级资金安排框架，不代表 MVP 必须一次性投入 3,000 万元。

Provider 预付款、账期和采购资金应根据实际业务规模单独测算。

---

# 二、市场机会与行业趋势

## 2.1 企业大模型使用正在从单模型走向多 Provider

企业使用大模型的方式正在发生变化：

- 从单一模型供应商转向多个模型和多个云平台。
- 从人工选择模型转向基于成本、质量和可用性的自动选择。
- 从简单 API 调用转向 Agent、多步骤工作流和长时间运行的 Coding 任务。
- 从单纯关注 Token 单价转向关注业务任务的综合成本和完成质量。

企业通常需要同时考虑模型能力、上下文长度、工具调用能力、响应延迟、区域部署、数据合规、价格和可用性。

这些因素使模型接入与管理逐渐成为企业 AI 基础设施的一部分。

## 2.2 两类明确的客户需求

### A. 企业模型供给与账单管理

企业客户需要：

- 稳定、合规的官方模型资源。
- 对不同 Provider 和模型的统一管理。
- 清晰的客户、部门或项目级用量归属。
- 可核对的 Provider Cost 和客户账单。
- 可审计的用量、价格及账单数据。

这类需求与 PivotCloud Direct 的产品定位直接对应。

### B. 企业 AI 调用管理与智能路由

AI 应用团队需要：

- 统一的模型调用接口。
- 多 Provider 故障切换。
- 不同模型的能力约束和路由策略。
- 请求级成本和 Usage 管理。
- 针对不同 Workload 的模型选择和优化。
- 企业级权限、预算和审计。

这类需求对应 PivotCloud Router。

## 2.3 首个垂直场景：Coding Workload

Coding Agent 是 Router MVP 优先验证的场景。

Coding Agent 通常包含规划、代码理解、代码生成、调试、测试分析和结果评估等多个阶段。不同阶段对模型能力、成本、延迟、上下文和工具调用的要求并不相同。

例如：

- Repository Exploration 更关注上下文理解和长上下文能力。
- Code Generation 更关注代码生成质量及工具调用兼容性。
- Debugging 可能需要更强的推理能力。
- Review 和 Testing Analysis 可以根据任务复杂度选择不同成本档位的模型。

因此，Coding Workload 为验证任务感知路由、Session Continuity 和单位成功任务成本提供了明确场景。

需要强调：Agent Runtime 负责任务拆解、工具执行和任务完成判断；PivotCloud Router 负责其中每一次 LLM Request 的接入、路由、执行尝试和请求级计量。

## 2.4 市场规模与商业假设

目前不将未经验证的市场规模数字作为立项依据。

项目初期应重点验证以下指标：

- 可触达的 Agent Platform Builders 数量。
- 企业 AI Platform Teams 的潜在客户数量。
- Coding Agent 团队的实际模型 API 支出。
- 企业是否愿意为独立 Gateway、Routing、Governance 和 Billing 能力付费。
- 客户是否愿意为了可靠性、成本透明度和路由优化迁移现有调用链。

建议在商业验证阶段通过客户访谈、现有客户数据和试点合同建立自下而上的市场测算。

---

# 三、产品战略与双引擎业务模型

## 3.1 产品总体战略

PivotCloud 采用 Hybrid 产品战略：

- Direct 解决企业模型资源供给、客户 Usage 管理和账单运营问题。
- Router 解决企业多模型调用、可靠性和智能调度问题。
- 共享平台提供 Provider 元数据、价格信息、标准化数据模型、计量能力和运营管理基础设施。

长期目标是形成一个企业级跨云模型基础设施平台，而不是简单的 Token 转售商或 API 转发服务。

## 3.2 PivotCloud Direct

### 产品定位

面向企业客户提供官方 Provider 模型资源服务及配套的 Usage/Billing 管理能力。

Direct 的核心价值是让企业和平台运营人员能够清楚回答：

- 客户使用了哪些 Provider、模型和 Deployment？
- 客户实际消耗了多少 Usage？
- Provider 提供了哪些 Cost 和账单数据？
- 哪些 Usage 可以精确归属到客户？
- 客户账单如何计算，能否追溯？
- Provider Cost 与客户账单之间存在什么差异？

### 当前业务基础

现有 BD 业务中，公司为每个客户分配独立的官方 Provider API Key，客户直接调用 Provider。公司在账期结束后获取 Provider Usage 或账单数据，并生成客户对账单。

Direct MVP 的核心任务是将这套流程平台化、自动化和标准化。

### Direct MVP 范围

1. Provider Account、Resource 和 Deployment 管理。
2. 客户与 Provider 资源关联管理。
3. 客户独立 API Key 或相应访问凭证登记。
4. Provider Usage 数据采集。
5. 客户 Usage 归属与标准化。
6. Provider Billing/Cost 数据采集。
7. Usage 与 Cost 对账。
8. 客户价格规则和账单生成。
9. 运营管理、权限和审计。

### Direct 的数据归属原则

客户独立 API Key 是客户归属的重要基础，但不保证 Provider 提供 Key 粒度的 Usage 数据。

Direct 对客户 Usage 归属采用三种等级：

| 等级           | 定义                               | 处理方式              |
| ------------ | -------------------------------- | ----------------- |
| Exact        | Provider 数据直接提供客户或 Key 级标识       | 作为精确客户 Usage      |
| Mapped       | 通过 Resource、Deployment、日志或调用身份映射 | 记录映射依据并归属客户       |
| Unattributed | Provider 数据粒度不足，无法可靠区分客户         | 保留在未归属数据池，不虚构精确归属 |

Usage 数据和 Billing 数据是两条独立管道。Provider Cost 不等同于逐请求 Usage，也不保证能够按客户拆分。

## 3.3 PivotCloud Router

### 产品定位

PivotCloud Router 是企业级多 Provider LLM Gateway 和智能路由服务。

MVP 以 Gateway-first 为原则，先提供生产级统一接入和可靠调用，再逐步扩展到任务感知路由和 Workload 优化。

### Router MVP 核心能力

- OpenAI-compatible API 接入。
- 多 Provider / Model / Deployment 管理。
- 统一鉴权和 Tenant 隔离。
- 基础路由与候选 Provider 筛选。
- Provider Capability Registry。
- 超时、失败和安全重试。
- 基础 Fallback。
- Request / Provider Attempt 分离。
- Request 级 Usage、Cost 和 Customer Billing。
- Reservation、Settlement 和 Immutable Ledger。
- 请求日志、成本分析和路由解释。
- 可选 Task-aware Metadata。
- Session 级关联和基础 Stickiness。
- Coding Workload 基础 Benchmark。

### 不属于 Router MVP 的内容

- 完整 Agent Runtime。
- 自主 Planner 和任务拆解。
- Shell、文件编辑、测试等 Tool Execution。
- Agent Checkpoint、Resume 和 Task Scheduler。
- 自主质量重试和完整任务闭环。
- 大规模强化学习路由模型训练。
- 全面的多模态 Workload 优化。

## 3.4 共享平台与产品隔离

平台总体采用统一控制面、隔离的数据面。

共享能力包括：

- Provider 元数据和能力描述。
- 模型、Deployment 和价格元数据。
- 标准化 Usage 和 Cost 数据结构。
- 通用审计和运营基础设施。
- 必要的客户和组织管理能力。

必须保持隔离的内容包括：

- Direct 和 Router 的 Provider 凭证。
- Provider 资源池和调用权限。
- 客户数据访问范围。
- Direct 客户账单与 Router Request Settlement。
- 两条产品线各自的业务权限和审计边界。

共享平台不意味着共用所有凭证、账务记录或数据访问权限。

---

# 四、总体技术架构与产品边界

## 4.1 总体架构

PivotCloud 采用分层架构：

1. **产品入口层**：Direct、Router。
2. **统一控制面**：Tenant、客户、Provider、Model、Deployment、Pricing、Policy 和权限管理。
3. **数据与执行层**：Provider Connector、Gateway Execution、Usage Metering、Billing、Reconciliation。
4. **数据存储层**：业务数据库、不可变财务记录、事件 Outbox、日志和分析数据。
5. **外部 Provider 层**：云厂商、模型供应商及部署型模型服务。

Direct 和 Router 通过统一的 Provider 元数据与标准化数据模型减少重复建设，但执行和账务路径独立。

## 4.2 Direct 技术架构

Direct 重点建设两个独立的数据管道。

**Usage Pipeline：**

Provider Usage API / Monitoring / Invocation Logs\
→ 原始数据采集\
→ 标准化\
→ 客户归属\
→ Usage 汇总\
→ 客户账单计算

**Billing Pipeline：**

Provider Billing API / Cost Details / CUR / Export\
→ 原始账单采集\
→ 标准化\
→ Cost 归集\
→ Usage / Cost 对账\
→ 差异处理和报表

两条管道通过 Provider Account、Resource、Deployment、Model、时间窗口等维度关联。

Provider Connector 应支持定时采集、增量同步、历史补采、幂等处理和采集状态追踪。

## 4.3 Router 技术架构

Router 的核心执行链路：

Client\
→ Authentication / Tenant Policy\
→ Request Validation\
→ Model Resolution\
→ Candidate Filtering\
→ Pricing Snapshot\
→ Reservation\
→ Routing Decision\
→ Provider Attempt Execution\
→ Usage Observation\
→ Settlement\
→ Ledger / Outbox / Observability

路由决策、Provider 执行和财务结算应保持职责分离。

### Request 与 Provider Attempt 分离

- Request 表示客户提交的一次逻辑请求。
- Provider Attempt 表示一次具体的 Provider 调用尝试。
- 一个 Request 可以存在多个 Provider Attempts。
- 每个 Attempt 独立记录状态、成本和 Usage Observation。
- 客户计费以 Request 为边界，Provider 成本以 Attempt 为边界。

### 财务可信度

系统必须支持：

- Request-level Reservation。
- Attempt-level Provider Cost。
- Request-level Customer Settlement。
- Immutable Ledger。
- Outbox Event。
- 幂等消费。
- 异常恢复与 Reconciliation。

事件采用 at-least-once 投递，依靠幂等和事务设计保证财务效果不会重复。不能将跨系统消息投递描述为 exactly-once。

超时或客户端断开不等于 Provider 一定没有执行。对于执行结果未知的请求，应进入恢复和对账流程，不能直接释放预留资金。

## 4.4 Provider Connector 设计原则

Provider Connector 应统一封装：

- Authentication。
- API Protocol。
- Model / Deployment Mapping。
- Context Window 和 Output Limit。
- Tool Calling。
- Structured Output。
- Streaming。
- Usage Normalization。
- Pricing。
- Error Mapping。
- Rate Limit。
- Health Status。
- Prompt Cache Usage（如 Provider 提供）。

不同 Provider 的接口能力不完全一致，系统应保留能力差异，而不是通过统一接口掩盖真实限制。

## 4.5 安全与企业治理

MVP 应具备：

- Tenant 数据隔离。
- API Key 和 Provider Credentials 加密存储。
- 权限和角色管理。
- 敏感信息脱敏。
- 操作审计。
- Provider 凭证访问控制。
- 账务数据变更审计。
- 基础告警和异常恢复能力。

---

# 五、智能路由与 Coding Workload 产品策略

## 5.1 路由能力分阶段演进

PivotCloud Router 不以一开始训练复杂 Routing Model 为目标，而是逐步建设可解释、可验证的路由能力。

### L1：可靠性与能力约束路由

根据以下条件筛选候选模型和 Provider：

- 模型能力是否满足请求要求。
- Context Window 是否足够。
- Tool Calling 和 Structured Output 是否兼容。
- Provider 是否健康。
- 是否满足 Tenant Policy、区域和预算限制。
- 价格和延迟是否可接受。

L1 是 MVP 的核心路由能力。

### L2：Session Continuity 与 Prompt Cache 亲和

对长任务和多轮调用，支持基于 Session 或 Cache Affinity 的软偏好路由。

当原 Provider 健康、兼容且满足约束时，优先保持同一 Provider 或 Deployment，以改善连续性和 Provider-native Prompt Cache 的利用率。

Stickiness 不是硬约束。如果原 Provider 不健康、能力不兼容或成本显著不合理，应允许切换。

### L3：Coding 场景经济性路由

在有足够数据和外部结果反馈后，逐步支持 Coding Workload 的策略优化。

优化目标不是单纯降低 Token 价格，而是降低：

**Cost per Successful Coding Task（每个成功 Coding Task 的成本）。**

## 5.2 Agent Runtime 与 Gateway 的职责边界

Agent Runtime 负责：

- Task / Step Lifecycle。
- Planning 和 Decomposition。
- Scheduling。
- Repository Context。
- Tool Execution。
- Checkpoint / Resume。
- Quality Retry。
- Task Budget。
- Completion / Outcome Evaluation。

Gateway 负责：

- Individual LLM Request。
- Authentication / Policy。
- Candidate Filtering。
- Routing。
- Provider Attempts。
- Transport Retry / Fallback。
- Request-level Reservation / Usage / Settlement。
- Request / Attempt Observability。
- Task / Session Cost Aggregation。
- 外部 Evaluation Feedback 接收。

Gateway 不接管完整 Task Lifecycle。

Agent 的 Planning、Understanding、Debugging、Review 等 LLM 调用，只要 Agent 允许配置 Model Endpoint，也可以通过 Gateway。Shell、文件编辑和测试执行等工具调用不经过 Gateway。

## 5.3 Task-aware Metadata

建议预留以下可选字段：

| 字段               | 用途                                   |
| ---------------- | ------------------------------------ |
| task_id          | 任务关联                                 |
| session_id       | 多轮会话关联                               |
| task_type        | 任务类型，例如 coding                       |
| stage            | planning、code_generation、debugging 等 |
| subtask_id       | 子任务关联                                |
| agent_id         | Agent 实例或产品标识                        |
| iteration        | 任务迭代次数                               |
| routing_strategy | 调用方建议的路由策略                           |

Metadata 是可选上下文，不是 Gateway 管理 Task 的依据。

缺少 Metadata 时，Gateway 仍然提供通用路由能力。不得只凭 Prompt 推断 Task / Stage 并将其当作可靠事实。

## 5.4 Coding Benchmark

Router MVP 应建立基础 Benchmark Harness，用于对比：

- Static Routing。
- 基础规则路由。
- 不同 Provider / Model 组合。
- Session Stickiness。
- 能力约束下的 Fallback。

主要指标：

- Task Success Rate。
- Test Pass Rate。
- Cost per Successful Task。
- Total LLM Cost。
- Completion Time。
- Retry Rate。
- Provider Failure Rate。
- Cache Performance。
- Human Intervention。

Gateway 本身无法直接知道代码是否通过测试或任务是否成功，需要 Agent Runtime、SDK 或 Benchmark Harness 提供可信 Outcome Signal。

## 5.5 接入策略

优先选择支持自定义 Model Endpoint 的 Coding Agent 和 Agent Platform。

对于支持 OpenAI-compatible Endpoint 的客户端，可以通过配置 Base URL、API Key 和 Model 接入。

不承诺所有封闭 Coding Agent 都可以零改造接入。对于无法配置 Provider Endpoint 的产品，需要评估是否有 SDK、插件或其他集成方式。

---

# 六、计费、Usage 与财务可信度

## 6.1 Direct 与 Router 的计量边界

Direct 与 Router 都涉及 Usage 和 Cost，但业务语义不同。

| 项目            | Direct                                       | Router                                          |
| ------------- | -------------------------------------------- | ----------------------------------------------- |
| 主要数据来源        | Provider Usage、Monitoring、Invocation Logs    | Gateway Request、Provider Attempt、Provider Usage |
| 客户归属          | Provider Key、Account、Resource、Deployment 或日志 | Authenticated Tenant / API Key                  |
| Usage 粒度      | 由 Provider 实际数据能力决定                          | Request / Attempt                               |
| Provider Cost | Provider Billing / Cost 数据                   | Provider Attempt Cost                           |
| 客户账单          | 按客户合同和价格规则                                   | 按 Request Settlement 和价格快照                      |
| 核心问题          | Usage 是否能准确归属客户                              | Request 计费和 Provider 成本是否可靠                     |

## 6.2 Provider Usage 与 Provider Billing 是两条管道

Usage 数据回答“客户使用了多少”。

Billing / Cost 数据回答“Provider 对公司收取了多少”。

两者不能互相替代。

MVP 应支持原始数据留存、标准化、来源追踪、历史补采、重复识别和差异分析。

## 6.3 Request Reservation 与 Settlement

Router 必须在 Provider Dispatch 之前完成必要的价格解析和预算预留。

基本顺序：

1. Authenticate。
2. Validate Request。
3. Resolve Model。
4. Filter Candidate Deployments。
5. Resolve Customer Price。
6. Determine Maximum Customer Exposure。
7. Reserve。
8. Persist Request / Reservation。
9. Dispatch Provider Attempt。

Settlement 时必须保证价格快照、Usage、Billable Attempt 和 Reservation 状态一致。

Reservation 过期只是恢复触发条件，不代表可以自动释放。只有在所有 Attempts 已终结或完成对账、没有未解决的执行和 Usage 风险，并且 No-charge 或 Settlement 结果已经持久化后，才允许释放。

## 6.4 Immutable Ledger

财务账本必须不可变。

- 账本记录不允许直接覆盖或删除。
- 错误修正通过补偿交易完成。
- 每个 Request 具有明确的 Settlement 结果。
- Zero-charge Request 也应具有持久化的结算记录。
- 每笔客户收费都能追溯到 Request、Usage 和 Pricing Snapshot。

## 6.5 Usage 标准化

Usage 数据应区分：

- Uncached Input Tokens。
- Cached Input Tokens。
- Output Tokens。
- Reasoning Tokens。
- 其他模态 Usage。

不同 Provider 的计量语义可能不同。Reasoning Tokens 应明确采用包含、替代还是仅作为信息字段的规则，避免重复计费。

## 6.6 Provider Cost 与 Provider Payable

Provider Cost 是运营成本归因数据，不自动等同于正式 Provider Payable。

MVP 重点建设 Provider Cost 采集、归集和 Reconciliation。

正式应付账款、会计过账和付款流程可以后续建设，并单独设计财务系统集成方案。

---

# 七、商业模式与单位经济性

## 7.1 Direct 商业模式

Direct 的收入来源包括：

- 模型资源供给服务收入。
- Provider 资源采购与客户价格之间的合理价差。
- 企业级资源管理和运营服务。
- 后续可扩展的 Usage/Billing 管理增值服务。

Direct 的重点不是单纯追求调用量，而是提高现有客户运营效率、客户留存和业务规模。

## 7.2 Router 商业模式

Router 可逐步探索：

- 按调用量或 Token Usage 收费。
- 平台订阅和企业版功能收费。
- 企业级治理和成本管理服务。
- 私有化部署和技术支持。
- 后续基于可验证业务价值的优化服务。

初期不应过度依赖复杂的按结果收费模式。应先验证客户是否愿意为 Gateway、可靠性、治理和成本优化能力付费。

## 7.3 单位经济性

需要持续跟踪：

- Provider 成本。
- 客户收入。
- 资源采购和支付成本。
- 运营和支持成本。
- 请求执行成本。
- 客户获取成本。
- 客户留存与扩张收入。

Direct 重点关注客户毛利、账单处理成本和运营效率。

Router 重点关注请求贡献毛利、客户调用规模、留存率，以及 Cost per Successful Task。

## 7.4 价格与成本优化原则

不能将 Token 单价下降直接等同于客户业务成本下降。

Router 的优化应同时考虑：

- 模型质量。
- 成功率。
- 延迟。
- Provider 失败概率。
- 重试成本。
- Cache 利用情况。
- 任务结果。

30%–45% 的成本优化可以作为后续实验目标或客户试点假设，但不能作为已经验证的普遍成果或无条件承诺。

---

# 八、竞争策略与市场进入

## 8.1 竞争格局

PivotCloud 面临的竞争包括：

- 通用 LLM Gateway 和模型聚合服务。
- 开源 Gateway 和自托管方案。
- Provider 自身的 API 与模型管理平台。
- 企业自建的多 Provider 调用管理系统。
- 企业云平台和 AI 基础设施服务商。

基础 API 转发、模型列表和简单负载均衡并不是长期差异化壁垒。

## 8.2 竞争差异化

PivotCloud 的潜在差异化方向：

1. Direct 业务基础和企业客户资源。
2. 跨 Provider 的 Usage / Cost / Billing 管理。
3. Request / Attempt 级财务可信度。
4. Coding Workload 的任务感知路由。
5. Session Continuity 和 Provider-native Prompt Cache 亲和。
6. Cost per Successful Task 的衡量与优化。
7. 面向企业客户的治理、审计和成本透明度。

这些能力需要通过客户试点和受控 Benchmark 验证，不能仅凭功能清单宣称已经形成竞争壁垒。

## 8.3 为什么客户需要独立 Gateway

客户可能选择直接使用 Provider API，也可能选择 LiteLLM、New API 或其他开源 Gateway。

PivotCloud 必须回答：

- 为什么客户不直接调用 Provider？
- 为什么客户不自行部署开源 Gateway？
- PivotCloud 能否降低多 Provider 维护成本？
- 能否改善稳定性、成本透明度和治理能力？
- Coding Workload 的受控 Benchmark 是否能够证明其价值？

竞争策略应以客户实际问题和对照实验为依据，而不是只比较功能数量。

## 8.4 市场进入策略

### Direct

从现有客户和 BD 渠道出发，先完成内部运营流程平台化，再选择部分客户进行试点，逐步推广。

### Router

优先接触：

- Agent Platform Builders。
- Coding Agent 团队。
- 企业 AI Platform Teams。
- 有多个 Provider 和较高模型调用支出的开发团队。

优先选择能够控制 Model Endpoint 的客户和产品作为早期试点对象。

---

# 九、12 个月产品路线图与交付计划

## 9.1 总体计划

项目采用 Direct 和 Router 两条独立产品交付流，并共享必要的平台基础能力。

| 阶段      | 时间         | Direct 重点                                   | Router 重点                                          |
| ------- | ---------- | ------------------------------------------- | -------------------------------------------------- |
| Phase 1 | 第 1–2 个月   | Provider、客户、凭证管理；首批 Usage/Billing Connector | Gateway 基础、Provider Adapter、认证和 Request 模型         |
| Phase 2 | 第 3–4 个月   | Usage 归属、数据标准化、Cost 对账                      | Routing、Capability Registry、Attempt 执行和基础 Fallback |
| Phase 3 | 第 5–6 个月   | 客户账单、运营后台、试点验收                              | Reservation、Settlement、Ledger、Observability        |
| Phase 4 | 第 7–9 个月   | 扩展 Provider 和运营效率优化                         | Coding Metadata、Session Stickiness、Benchmark 和客户试点 |
| Phase 5 | 第 10–12 个月 | 商业运营和客户覆盖扩展                                 | 路由策略优化、客户反馈闭环和产品商业验证                               |

该计划是目标节奏，具体 Provider 数量、客户数量和上线时间应根据接入权限、数据能力和客户试点条件调整。

## 9.2 PivotCloud Direct MVP 详细交付

### 建设目标

将现有 Direct 业务从依赖人工处理的客户资源和账单流程，升级为可持续运营的管理平台。

### D1：基础管理与数据接入（第 1–2 个月）

交付：

- Provider Account 管理。
- Resource / Deployment 管理。
- 客户和客户资源关联。
- 独立 Provider API Key 或访问凭证管理。
- 首批 Usage Connector。
- 首批 Billing / Cost Connector。
- 原始数据存储和标准化数据模型。
- 定时采集、失败重试和采集状态管理。

验收：

- 能完成首批目标 Provider 的连接和配置。
- 能采集并保存真实 Provider 数据。
- 能追溯原始数据来源。
- 凭证安全存储，客户之间权限隔离。

### D2：Usage 归属与对账（第 3–4 个月）

交付：

- 客户 Usage 归属规则。
- Exact / Mapped / Unattributed 分类。
- Usage 数据补采和去重。
- Provider Cost 数据归集。
- Usage 与 Cost 对账。
- 差异识别和处理流程。
- 基础运营报表。

验收：

- Usage 记录有明确归属依据。
- 无法精确归属的数据不会被错误计入客户。
- 支持历史补采和重复数据处理。
- 能识别缺失、重复和不匹配数据。
- 对账差异有记录和处理状态。

### D3：客户账单与运营上线（第 5–6 个月）

交付：

- 客户价格规则。
- 周期性客户账单生成。
- Usage 明细和账单明细。
- 运营审核与账单发布。
- 管理后台。
- 权限和审计。
- 试点客户验证。

验收：

- 客户账单可以追溯到 Usage、价格规则和账单周期。
- Provider Cost 可以追溯到原始 Provider 数据。
- 完成至少一个完整账单周期的内部验证。
- 完成试点客户账单审核和验收。
- 关键异常有明确处理流程。

### Direct MVP 功能清单

| 模块          | MVP 交付                            | 验收重点       |
| ----------- | --------------------------------- | ---------- |
| Provider 管理 | Account、Resource、Deployment       | 连接和资源管理可用  |
| 客户管理        | 客户、组织、资源关联                        | 客户归属清晰     |
| 凭证管理        | API Key / 访问凭证                    | 安全存储和隔离    |
| Usage 采集    | Provider Usage Connector          | 自动采集、重试、补采 |
| Usage 归属    | Exact / Mapped / Unattributed     | 归属依据可追溯    |
| Billing 采集  | Provider Cost / Billing Connector | 原始数据可追溯    |
| 对账          | Usage / Cost Reconciliation       | 差异可识别和解释   |
| 客户账单        | 价格规则和账单生成                         | 金额计算可追溯    |
| 管理后台        | 运营管理                              | 基本运营可用     |
| 审计权限        | 操作日志和权限控制                         | 关键操作可追踪    |

### Direct MVP 不包含

- 自动化 Provider Payable、会计记账和付款。
- 所有 Provider、所有区域和所有计量接口的全覆盖。
- 无法由 Provider 数据支持的客户级精确 Usage 归属。
- 复杂 ERP 集成。
- 自动化税务和发票系统。
- Router 智能路由能力。

## 9.3 PivotCloud Router MVP 详细交付

### Phase R1：Gateway 基础能力（第 1–2 个月）

- OpenAI-compatible API。
- 多 Provider Adapter。
- Tenant / API Key 认证。
- Model / Deployment 管理。
- 基础 Request 记录。
- Provider Error Normalization。
- 基础日志和监控。

### Phase R2：可靠路由与执行（第 3–4 个月）

- Candidate Filtering。
- Capability Registry。
- 基础规则路由。
- Provider Attempt 模型。
- 超时和失败处理。
- 安全 Retry / Fallback。
- Request / Attempt 关联。

### Phase R3：计费与财务可信度（第 5–6 个月）

- Customer Pricing Snapshot。
- Reservation。
- Usage Observation。
- Request Settlement。
- Immutable Ledger。
- Outbox 和幂等消费。
- Reconciliation。
- Billing Release Gate 测试。

### Phase R4：Coding Workload 验证（第 7–9 个月）

- Optional Task-aware Metadata。
- Session ID 关联。
- 基础 Session Stickiness。
- Coding Stage Taxonomy。
- Provider-native Prompt Cache Usage 观测。
- Coding Benchmark Harness。
- Cost per Successful Task 指标。

### Phase R5：商业验证和路由优化（第 10–12 个月）

- 试点客户反馈。
- Route Explanation。
- 规则路由参数优化。
- Canary 和回归测试。
- Workload Profile 扩展准备。
- 客户商业化验证。

## 9.4 MVP 明确不做的事项

- 完整 Agent Runtime。
- 自主 Planner。
- Task Scheduler 和 Checkpoint / Resume。
- 自主质量重试。
- 大规模 Routing Model 训练。
- RL（Reinforcement Learning） 路由优化。
- 暂不建设完整的多模态产品体系。
- 完整 Provider Payable Accounting。

这些能力可以在 MVP 商业验证通过后，按实际客户需求和投资回报逐步建设。

---

# 十、团队组织与研发资源

## 10.1 团队原则

项目需要同时建设两个产品交付流和共享基础设施。

不能仅以少量开发人员加一个算法人员完成全部工作作为预算依据。系统涉及 Provider Adapter、Gateway 执行、账务一致性、数据采集、运营后台、测试和生产运维，需要具备相应的工程能力。

建议采用约 8–9 FTE 的核心建设团队，并根据阶段进行人员爬坡。

## 10.2 建议团队配置

| 岗位                            | 人数 | 主要职责                                            |
| ----------------------------- | -- | ----------------------------------------------- |
| 技术负责人 / 架构师                   | 1  | 技术架构、跨产品边界、关键技术决策                               |
| Backend / Gateway Engineer    | 3  | Gateway、Provider Adapter、Request / Attempt、路由执行 |
| Billing / Data Engineer       | 1  | Usage、Cost、Billing、Ledger、Reconciliation        |
| Frontend Engineer             | 1  | Direct 和 Router 管理后台                            |
| QA / SRE Engineer             | 1  | 自动化测试、故障注入、监控和生产运维                              |
| Routing / Evaluation Engineer | 1  | Capability Registry、路由策略、Benchmark              |
| Product / Project Manager     | 1  | 产品规划、交付管理、客户试点协调                                |

峰值约 9 人。人员可按阶段招聘和投入，不要求所有岗位在第一个月全部到位。

## 10.3 人员投入阶段

| 阶段         | 重点投入                                        |
| ---------- | ------------------------------------------- |
| 第 1–2 个月   | 技术负责人、Backend、Billing/Data、Product          |
| 第 3–4 个月   | 补充 Backend、Frontend、QA/SRE                  |
| 第 5–6 个月   | 加强 Billing、测试、运营后台和财务验证                     |
| 第 7–9 个月   | Routing / Evaluation 加强，进行 Coding Benchmark |
| 第 10–12 个月 | 客户试点、性能优化和产品化                               |

人员成本按全成本口径估算，包含薪酬、雇主承担的社保公积金、奖金及合理招聘和人员调整预留。实际预算应在招聘和薪酬方案确定后进一步校准。

---

# 十一、预算与资金使用计划

## 11.1 MVP 建设预算

建议 MVP 建设与验证周期按 8–9 个月规划，预算审批范围为 **650–900 万元**。

### 人员成本

| 岗位                   | 人数   | 预计投入 | 月综合成本   | 估算成本            |
| -------------------- | ---- | ---- | ------- | --------------- |
| 技术负责人 / 架构师          | 1    | 8 个月 | 7–9 万   | 56–72 万         |
| Backend / Gateway    | 3    | 8 个月 | 5.5–7 万 | 132–168 万       |
| Billing / Data       | 1    | 8 个月 | 5–7 万   | 40–56 万         |
| Frontend             | 1    | 6 个月 | 4–5.5 万 | 24–33 万         |
| QA / SRE             | 1    | 8 个月 | 4.5–6 万 | 36–48 万         |
| Routing / Evaluation | 1    | 6 个月 | 5.5–7 万 | 33–42 万         |
| Product / PM         | 1    | 8 个月 | 4.5–6 万 | 36–48 万         |
| **直接人员成本**           | <br> | <br> | <br>    | **357–467 万**   |
| 招聘、奖金及人员调整预留         | <br> | <br> | <br>    | 35–70 万         |
| **人员成本预算**           | <br> | <br> | <br>    | **约 400–550 万** |

上述岗位成本为规划假设，不是已确认的实际薪酬报价。需要在最终招聘方案中明确 FTE、到岗月份及全成本口径，避免重复计算奖金和雇主成本。

### 非人员成本

| 项目            | 预算范围          | 用途                                |
| ------------- | ------------- | --------------------------------- |
| 云资源与基础设施      | 40–70 万       | 开发、测试、生产环境、数据库、监控、日志              |
| LLM API 与测试调用 | 40–70 万       | Provider 测试、Coding Benchmark、模型评测 |
| 安全、法务与合规      | 25–45 万       | 安全评审、合同和合规支持                      |
| 客户试点与集成       | 35–60 万       | 客户接入、试点实施和必要支持                    |
| 预备金           | 50–85 万       | 不确定性和额外工程投入                       |
| **非人员成本合计**   | **190–330 万** | <br>                              |

人员和非人员成本基础估算合计约 590–880 万元。考虑招聘节奏、预算波动和不可预见支出，建议按 650–900 万元进行 MVP 预算审批。

## 11.2 首年产品建设与商业验证预算

建议首年预算框架为 **1,000–1,500 万元**。

覆盖：

- MVP 建设。
- MVP 后续迭代。
- Direct 客户推广和运营。
- Router 客户试点与集成。
- 必要的基础设施扩容。
- 产品安全和可靠性建设。
- 商业验证和市场拓展。

该预算是首年产品建设和商业验证的整体规划，不应与 MVP 预算重复相加。

## 11.3 公司级 3,000 万元资金框架

3,000 万元可作为公司级战略资金安排框架，包含：

1. 产品研发和人员投入。
2. 客户拓展和市场费用。
3. Provider 预付款及采购资金。
4. 客户账期带来的营运资金需求。
5. 业务扩张和风险准备金。

其中 Provider 预付款和营运资金需求，应根据 Direct 客户合同、Provider 付款周期、客户回款周期和业务增长预测单独测算。

## 11.4 预算控制原则

- MVP 按阶段释放预算。
- 每个阶段设置明确交付物和验收 Gate。
- 未通过关键 Gate 时，先复盘范围、成本和技术方案，不自动进入下一阶段。
- Provider 预付款不与研发预算混算。
- 重大新增功能必须进行成本和收益评估。
- 每月向管理层汇报预算消耗、人员投入、进度和风险。

---

# 十二、主要风险与应对策略

## 12.1 Provider 数据能力不一致

**风险：** 不同 Provider 的 Usage 和 Billing 数据粒度、接口和延迟存在差异，部分客户无法获得精确 Usage 归属。

**应对：**

- Usage 与 Billing 分离建设。
- Connector 能力分级。
- Exact / Mapped / Unattributed 明确标记。
- 保留原始数据和归属依据。
- 不承诺 Provider 本身不支持的计量精度。

## 12.2 财务数据不一致

**风险：** Provider Usage、客户收费和 Provider Cost 可能存在时间差、重复、缺失和计量口径差异。

**应对：**

- 原始数据留存。
- 幂等采集。
- Immutable Ledger。
- Reservation 和 Settlement。
- Outbox 和 Reconciliation。
- 真实资金流量上线前完成独立 Billing Release Gate。

## 12.3 Provider 接口和模型能力变化

**风险：** Provider API、模型版本、价格、限流和参数可能变化。

**应对：**

- Adapter 解耦。
- Capability Registry。
- 自动化回归测试。
- Provider 版本和价格快照。
- 异常监控和快速回滚。

## 12.4 Coding 场景效果难以证明

**风险：** 单次请求成本下降不一定意味着整个 Coding Task 成本下降，模型切换可能导致任务质量下降。

**应对：**

- 使用固定 Agent Runtime 和任务集进行受控 Benchmark。
- 统计 Test Pass Rate、Task Success Rate 和 Cost per Successful Task。
- 不将未经验证的降本比例作为销售承诺。
- 通过 Agent Runtime 或 Benchmark Harness 获取 Outcome Signal。

## 12.5 客户接入阻力

**风险：** 部分 Agent 产品不允许客户自由配置 Model Endpoint，接入可能需要 SDK 或额外开发。

**应对：**

- 优先选择支持自定义 Endpoint 的客户。
- 提供 OpenAI-compatible 接入。
- 提供集成示例和接入模板。
- 对封闭产品单独评估合作和集成成本。

## 12.6 MVP 范围膨胀

**风险：** 过早建设 Agent Runtime、RL、全模态和复杂企业财务系统，导致项目投入过大、交付延期。

**应对：**

- 坚持 Gateway-first。
- Direct 和 Router 分别设置 MVP。
- 所有非 MVP 功能进入后续路线图。
- 按 Gate 进行阶段投资决策。

## 12.7 人员和交付风险

**风险：** 关键工程岗位招聘周期长，Provider Adapter 和账务系统工程量可能被低估。

**应对：**

- 优先招聘技术负责人、Backend 和 Billing/Data。
- 按阶段爬坡。
- 将账务可靠性测试纳入关键路径。
- 对关键模块进行技术评审和代码审查。

---

# 十三、经营指标与阶段验收体系

Direct 和 Router 使用不同的产品指标和验收 Gate。共享底层组件不意味着共享产品验收结果。

## 13.1 PivotCloud Direct 验收体系

### D-G1：接入可用

验收内容：

- Provider Account、Resource、Deployment 管理可用。
- 客户和资源关联正确。
- 凭证安全存储。
- 首批目标 Provider 连接验证通过。

### D-G2：数据可信

验收内容：

- Usage 和 Billing 数据能够自动采集。
- 支持失败重试、重复数据识别和历史补采。
- 原始数据可追溯。
- 采集状态和异常可查看。

### D-G3：客户归属可信

验收内容：

- Usage 记录具有明确的归属依据。
- Exact、Mapped、Unattributed 分类有效。
- 无法精确归属的数据不会错误计入客户。
- 能够按 Provider 和资源维度统计归属情况。

### D-G4：对账可信

验收内容：

- Provider Cost 与 Usage 数据能够按可匹配维度进行核对。
- 缺失、重复和不匹配数据可识别。
- 差异具有处理状态和记录。
- 无法解释的差异不会被标记为已对平。

### D-G5：运营可用

验收内容：

- 客户价格规则和账单生成可用。
- 客户账单可追溯到 Usage 和价格规则。
- 完成至少一个完整账单周期的内部验证。
- 试点客户完成账单审核和验收。
- 管理后台和审计流程可用。

### Direct 核心经营指标

| 指标                               | 目的        |
| -------------------------------- | --------- |
| Provider 接入覆盖率                   | 衡量资源接入进度  |
| Usage 采集完整率                      | 衡量数据完整性   |
| Usage 采集延迟                       | 衡量数据及时性   |
| 采集失败率和补采成功率                      | 衡量数据管道可靠性 |
| Exact / Mapped / Unattributed 占比 | 衡量客户归属能力  |
| Cost 对账覆盖率                       | 衡量对账范围    |
| 未解释差异金额                          | 衡量财务数据质量  |
| 客户账单准确率                          | 衡量账单计算可靠性 |
| 月度账单生成时间                         | 衡量运营效率    |
| 账单线上化率                           | 衡量业务平台化程度 |

具体百分比目标应在 D1 完成 Provider 接入后，根据实际接口能力和历史运营数据建立 Baseline，再确定量化门槛。

不应对 Provider 本身不提供的数据粒度设置虚假的 100% 客户归属目标。

### Direct 阶段决策

| 时间     | 关键 Gate        | 管理层决策         |
| ------ | -------------- | ------------- |
| 第 2 个月 | D-G1           | 是否继续投入数据归属和对账 |
| 第 4 个月 | D-G2、D-G3、D-G4 | 是否进入客户账单和运营上线 |
| 第 6 个月 | D-G5           | 是否正式转入运营并扩大覆盖 |

## 13.2 PivotCloud Router 验收体系

### R-G1：Gateway 可用

- OpenAI-compatible API 可用。
- 至少接入首批目标 Provider。
- Tenant 和 API Key 隔离正确。
- 请求能够完成基础调用和日志记录。

### R-G2：路由与执行可靠

- Candidate Filtering 正确。
- Capability Registry 生效。
- Provider Attempt 状态可追踪。
- Retry / Fallback 遵循安全条件。
- 超时和未知执行结果处理符合设计。

### R-G3：计费可信

- Reservation 在 Provider Dispatch 前完成。
- Request 与 Attempt 分离。
- Usage Observation 可追溯。
- Settlement 幂等。
- Immutable Ledger 正常。
- Reconciliation 和故障恢复测试通过。

真实资金流量上线前，必须通过独立 Billing Release Gate，包括 PostgreSQL 端到端测试、并发测试、故障注入、对账、安全评审和告警验证。

### R-G4：Coding Workload 验证

- Task-aware Metadata 可选接入。
- Metadata 缺失时通用路由正常。
- Session Stickiness 符合软偏好原则。
- Benchmark 能够运行并记录结果。
- 能够统计 Cost per Successful Task（前提是获得可信 Outcome Signal）。

### R-G5：商业验证

- 完成目标客户接入。
- 客户真实流量运行。
- 具备成本、稳定性和路由效果报告。
- 获取客户反馈和付费意愿验证。
- 形成下一阶段产品迭代计划。

### Router 核心指标

| 指标                                | 目的           |
| --------------------------------- | ------------ |
| Request Success Rate              | 请求成功率        |
| Provider Failure Rate             | Provider 故障率 |
| Fallback Success Rate             | 故障切换有效性      |
| p50 / p95 Latency                 | 响应延迟         |
| Cost per Request                  | 单请求成本        |
| Billing Reconciliation Difference | 计费差异         |
| Reservation Recovery Success      | 预留资金恢复能力     |
| Task Success Rate                 | Coding 任务成功率 |
| Test Pass Rate                    | 测试通过率        |
| Cost per Successful Task          | 单位成功任务成本     |
| Customer Retention / Usage Growth | 商业验证         |

## 13.3 公司级经营指标

除产品验收外，管理层应关注：

- Direct 客户收入和贡献毛利。
- Direct 账单线上化率和运营成本。
- Router 活跃客户数和真实调用量。
- Router 客户留存和付费转化。
- 客户获取成本和回收周期。
- 研发预算执行率。
- Provider 采购和营运资金占用。

产品功能完成不等同于商业模式验证成功。必须分别评估技术交付和客户商业价值。

---

# 十四、立项决策与投资计划

## 14.1 立项建议

建议批准 PivotCloud 双引擎产品建设计划，采用分阶段投入方式。

第一阶段重点完成：

- Direct MVP 基础管理和数据接入。
- Router Gateway 基础能力。
- 共享 Provider 元数据和必要平台基础设施。
- 核心技术架构与财务可信度建设。

第二阶段根据 Direct 和 Router 各自 Gate 的结果，决定客户覆盖扩展和智能路由能力投入。

## 14.2 建议立项审批事项

| 审批事项   | 建议                                     |
| ------ | -------------------------------------- |
| 产品战略   | 批准 Direct + Router 双引擎                 |
| MVP 范围 | 批准 Direct 数据与账单闭环；Router Gateway-first |
| 技术边界   | 不建设完整 Agent Runtime                    |
| 首期预算   | 650–900 万元                             |
| 首年预算框架 | 1,000–1,500 万元                         |
| 公司资金框架 | 3,000 万元战略资金规划，单独核算营运资金                |
| 团队配置   | 核心团队约 8–9 FTE，分阶段到位                    |
| 验收制度   | Direct / Router 独立 Gate                |
| 资金释放   | 按阶段交付和验收结果释放                           |

## 14.3 投资与阶段释放原则

建议按以下方式管理资金：

1. 首期批准 MVP 建设预算。
2. 第 2 个月检查 Direct D-G1 和 Router R-G1。
3. 第 4 个月检查 Direct 数据与对账 Gate，以及 Router 路由与执行 Gate。
4. 第 6 个月检查 Direct MVP 运营验收和 Router 计费可靠性。
5. 第 9 个月检查 Router Coding Workload 验证结果。
6. 第 12 个月根据客户付费意愿、真实调用量和单位经济性决定下一年度投入。

阶段 Gate 未通过时，应根据问题决定修复、缩小范围或调整计划，不应自动扩大团队和预算。

## 14.4 立项成功的定义

项目成功不应仅以“系统上线”衡量。

Direct 需要证明：

- 现有业务关键流程已经平台化。
- Usage 和 Billing 数据具备可追溯性。
- 客户账单可信。
- 运营效率得到改善。
- 可以持续扩大客户和 Provider 覆盖。

Router 需要证明：

- 多 Provider Gateway 能够稳定运行。
- 请求级计量和财务结算可靠。
- 具备明确的客户接入路径。
- Coding Workload 有可重复的 Benchmark。
- 客户愿意为产品能力付费。

---

# 十五、长期发展方向

## 15.1 从双引擎走向统一模型基础设施

长期而言，PivotCloud 可以在 Direct 和 Router 的基础上逐步扩展为统一的企业模型基础设施平台。

Direct 提供企业资源、Provider 关系和账单运营能力。

Router 提供统一调用、策略控制、智能调度和 Workload 优化能力。

二者共享必要的模型元数据、价格信息、Provider 能力描述和运营基础设施。

## 15.2 Router 的长期产品演进

未来可按客户需求和技术验证逐步建设：

- 更丰富的 Workload Profiles。
- 多模态路由。
- 企业自定义路由策略。
- Benchmark-driven Routing。
- Outcome-aware Optimization。
- 更丰富的 Session 和 Cache Affinity。
- 企业级治理和私有化部署。
- 更成熟的任务级成本分析。

这些能力应在基础 Gateway 和计费系统稳定后逐步投入。

## 15.3 长期竞争壁垒

PivotCloud 的长期竞争优势不应建立在简单的模型转发能力上，而应逐步积累：

1. 企业客户和 Provider 资源关系。
2. 生产级 Usage、Cost 和调用数据。
3. 跨 Provider 的可靠性和能力数据。
4. 不同 Workload 下的模型表现数据。
5. 可解释、可验证的路由策略。
6. 企业级财务可信度和治理能力。
7. 与客户 AI 应用和 Agent Platform 的集成关系。

这些资产需要通过持续的真实业务运行和客户反馈积累，不是 MVP 上线即可自动形成。

---

# 附录：项目关键原则

## A. 产品边界

- Direct 和 Router 是两条独立产品线。
- 共享控制面不意味着共享所有数据面和账务边界。
- Agent Runtime 不属于 Router MVP。
- Gateway 管理 Request，不管理完整 Agent Task。

## B. 计量和财务原则

- Usage 与 Billing 是两条独立数据管道。
- Provider Cost 不等同于 Provider Payable。
- Request 与 Provider Attempt 分离。
- 客户收费以 Request 为边界。
- Provider 成本以 Attempt 为边界。
- Ledger 不可变。
- 事件至少一次投递，依靠幂等保证财务效果。
- 未知执行结果必须进入恢复和对账流程。

## C. 路由原则

- 先做能力和可靠性约束，再做经济性优化。
- Task Metadata 是可选上下文。
- Session Stickiness 是软偏好，不是强制约束。
- 不以 Prompt 自动推断替代可信 Metadata。
- 不以 Token 单价下降替代任务成功成本优化。
- Outcome-aware Routing 必须有可信外部结果信号。

## D. 投资原则

- MVP 先证明产品可交付和客户愿意使用。
- 先建设基础设施和数据可信度，再建设复杂智能策略。
- Direct 和 Router 分别验收。
- 预算分阶段释放。
- 市场规模、降本比例和客户付费意愿均需通过真实数据验证。

