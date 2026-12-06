# PivotCloud 技术设计文档中文摘要

## 文档定位

本文汇总当前 Doc_01–Doc_04 的技术设计，并按 BP v0.3 的产品边界、路线图和商业假设校准，帮助产品、业务与工程团队快速理解请求与账务主链路、Coding 工作负载路由及阶段 Gate。本文是导航和摘要，不替代详细设计；字段、状态、异常处理和验收规范以原始设计文档为准。Doc_01 与 Doc_02 仍为 Proposed；Doc_03 虽为 Proposed，但定义 Doc_01/02 共享的架构语义；Doc_04 为工作负载方案提案。共享契约以 Doc_03 为准，工作负载能力以 Doc_04 当前提案和后续确认结果为准。

## 1. 产品边界：Direct 与 Router

| 维度 | PivotCloud Direct | PivotCloud Router |
|---|---|---|
| 客户调用路径 | 客户使用官方 Provider Key，直接调用 Provider；PivotCloud 回收调用日志与 Usage，并采集 Provider Cost/Billing 数据 | 客户请求经 PivotCloud Gateway，由 Gateway 选择模型与 Provider 并发起调用 |
| 关键记录 | Provider 调用日志/Usage 与 Cost/Billing Export 分别采集、规范化和核对；Cost 数据用于实际成本归集，不直接等同于客户逐请求 Usage | 一个逻辑 Request 可包含多个 Provider Attempt；Usage Observation 与 Provider Cost 按 Attempt 记录 |
| 客户结算 | 依据可用数据进行周期性事后结算，并区分 Exact、Mapped、Unattributed 归属精度；无法可靠匹配的记录进入未归属或差异处理 | 请求前创建 Request-level Reservation，调用完成后进行 Request-level Settlement |
| 产品范围 | 官方 Key 直连日志回捞、数据归属、对账和周期结算 | Gateway 请求入口、供应商调度、请求级预留与结算、路由观测 |

两条产品线可复用部分 Provider、模型和用量的规范化能力，但分别保留调用凭证、请求路径、账务时序和数据归属边界。Direct 的事后计费不并入 Router 的请求前 Reservation 流程。Doc_01–Doc_04 聚焦 Router 的详细设计，不构成 Direct Provider 数据能力的通用承诺。

## 2. Doc_01：Request 生命周期与智能路由

Doc_01 定义 Router 对单次模型调用的处理主链路：接收请求并完成租户鉴权、参数校验与幂等识别；根据模型、部署、能力和策略形成候选集；确定客户价格并在 Provider Dispatch 前创建 Reservation；记录路由决策，发起一个或多个 Provider Attempt；采集 Usage Observation 与 Provider Cost；最后形成面向客户的 Request-level Settlement。

关键术语：

- **Request**：Gateway 接收的一次逻辑模型调用，是客户计费与结算的边界。
- **Provider Attempt**：该 Request 对某个 Provider 的一次具体调用。重试或回退会产生独立 Attempt。
- **Reservation**：调用前为 Request 预留的客户资金或额度。
- **Usage Observation**：按 Attempt 记录的用量观测，可有初始值及后续校正。
- **Settlement**：按 Request 确认最终客户费用；财务状态与请求执行状态分别管理。

同一租户、端点和 Idempotency-Key 配合相同请求内容时，重复提交映射回原 Request；相同 Key 对应不同内容则冲突。Provider 结果不确定时，Request 保持关联并进入恢复/核对流程，不以零 Usage 结算，也不默认再次执行。客户主动发起新调用并使用新的 Idempotency-Key 时，会形成新的 Request。MVP 为每个 Request 保留一个最终可计费 Attempt；失败或被替代的 Attempt 仍保留成本记录，平台行为导致的重试成本由平台承担。

**设计提案细化：**幂等键规则、每个 Request 选定一个最终可计费 Attempt，以及平台行为导致的重试成本由平台承担，属于 Doc_01 的技术设计约束；BP v0.3 承诺的是 Request/Attempt 分层、异常恢复和可靠计费，不将这些实现细节扩展为额外商业条款。Doc_01 仍为 Proposed，Request 执行状态机以其后续确认版本为准；共享 Request、Attempt 和账务语义以 Doc_03 为准。未知 Provider 结果的恢复策略需结合 Provider 安全重放能力处理。

## 3. Doc_02：Billing、Settlement 与 Ledger

Doc_02 提出将账务拆分为不同生命周期的实体，而非用单一交易记录代替：

1. **客户 Pricing Policy 与价格快照**：确定客户收费规则，并在 Request 执行时保存适用版本。
2. **Reservation**：对进入计费执行的 Request，在调用 Provider 前预留；执行期间按其状态管理，不因重试而创建另一笔逻辑 Request。
3. **Usage Observation 与 Provider Cost**：以 Attempt 为单位记录用量和实际成本，可通过追加观测/校正保留变化过程。
4. **Request Settlement 与 Ledger**：以 Request 为客户结算边界，写入不可变、可核对的复式账本；零费用结果也保留 Settlement。余额等读取视图可从账本重建，账务修正以明确的调整记录表达。

重复事件、进程中断和消息乱序通过持久化状态、Transactional Outbox、幂等消费及 Reconciliation（对账/重建）处理。异步处理与用户响应解耦，但财务结果仍需最终持久化、幂等且可恢复；未决结果由核对流程解决。Provider Cost Record 用于成本归属与毛利分析；Provider Payable 的确认、发票核对及付款属于独立会计流程，Doc_03 的 ADR-0306 仍待确认。

以上实体与事件处理是 Doc_02 的技术设计细化。BP v0.3 明确请求级 Reservation、Settlement、Ledger 与异常恢复；钱包实现、具体会计科目及 Provider Payable 处理仍以设计决策、商业模式和会计评估为准。“平台预付钱包 + 按使用计费”在 BP v0.3 中仍是待验证方案，Reservation 设计本身不代表该收费政策已获确认。

## 4. Doc_03：跨文档架构契约

Doc_03 是 Doc_01/02 共享术语、关系基数、事件和发布条件的统一契约。面向 Router 的核心关系如下：

```text
一个进入计费执行的 Request
  ├─ 一个 Reservation
  ├─ 一个或多个 Provider Attempt
  │    ├─ 零个或多个 Usage Observation
  │    └─ 对应 Attempt-level Provider Cost
  └─ 一个 Request-level Settlement
       └─ 不可变 Ledger entries
```

Request 承担客户收费边界；Attempt 承担一次 Provider 调用及其 Usage/Cost 观测。Settlement 选定的 billable Attempt 在结算后保持稳定。Request 与 Reservation 的状态分别记录，通过契约映射；持久化的账务操作需具备业务幂等键。重复投递可安全处理，账本修正通过新记录完成，不能以覆盖历史记录代替审计轨迹。

Doc_03 中 P0 ADR-0301–0305、0307 已在技术设计范围内接受；P1 事项仍待定，包括 Provider Payable、事件信封、策略变更/重放及超额预留处理。此状态记录描述设计文档内部的决策进度，并非 BP 的额外业务或商业承诺；实现前应把待定事项按详细文档中的决策流程收敛，避免在 Doc_01/02 中形成分叉定义。

Doc_03/02 将共享 Billing Release Gate 细化为 PostgreSQL 端到端账务、重复请求与事件、模糊 Provider 超时、工作进程故障、客户端断开、并发预留、对账及账本投影重建、租户隔离与安全检查，并要求记录明确的发布批准。该清单是财务发布的工程验收细化；BP v0.3 的商业口径是 Gate 通过前不开放真实收费流量，不能以单元测试通过替代端到端验证。

## 5. Doc_04：Coding Workload 智能路由

Doc_04 提出以 Coding Agent 长任务作为 Router 智能路由的首个重点验证工作负载。此类任务由规划、代码生成、测试、调试和审查等多个步骤构成，其中有些步骤需要模型调用，也有许多是外部工具执行。

**边界原则：Gateway 对 Task-aware，但不拥有 Task 执行。**外部 Agent Runtime 负责 Task/Step 生命周期、任务规划、仓库操作、工具执行、测试、上下文与 Checkpoint/Resume、任务级预算及完成判断；Gateway 负责每个模型 Request 的鉴权、候选筛选、Provider 调用与 Attempt、传输层重试/回退、Request 级账务和路由观测。调用方提供 `task_id`、`session_id`、阶段等关联信息时，Gateway 可用于跨请求分析；其精确字段、生命周期和保留规则仍待接口确认。

路由能力按验证顺序推进：先验证模型能力匹配、可靠性与基本候选筛选；再评估长任务中的模型/Session 连续性及可安全切换；在获得外部任务结果信号后，比较每个成功任务的成本与质量。Benchmark 应可复现，并结合任务成功、测试结果、成本、完成时间和故障恢复等信号分析；Doc_04 的路由效果、字段/API、外部反馈接口与阈值均属待验证提案，不构成已达成的客户效果或性能承诺。

## 6. BP v0.3 路线图与设计 Gate 对照

BP v0.3 以月份描述 Direct 与 Router 的共同推进节奏，并将 7–9 个月用于 Coding 首个工作负载验证。下表先列 BP v0.3 的规划口径，再列 Doc_01–Doc_04 的技术设计细化；设计细节属于实现提案或验收要求，仍须通过需求、技术和阶段 Gate 确认。

| BP v0.3 阶段 | BP v0.3 规划交付 | 技术设计细化（提案/验收方向） |
|---|---|---|
| **第 1–2 个月** | Direct：客户、资源、凭证及首批数据连接；Router：Gateway、认证、Provider Adapter 与 Request 模型 | Doc_01/02 进一步提出 API、模型/部署注册、请求记录和基础监控等实现细节 |
| **第 3–4 个月** | Direct：用量归属、规范化与 Cost 对账；Router：基础调度、Attempt 执行、熔断与恢复 | 候选筛选、Capability Registry、规则路由及安全 Retry/Fallback 属于 Doc_01 技术设计细化 |
| **第 5–6 个月** | Direct：客户账单和完整周期内部核验；Router：Reservation、Settlement、Ledger 与 Observability | 价格快照、Outbox、幂等消费、Reconciliation 及发布 Gate 测试为 Doc_02/03 的实现和验收细化 |
| **第 7–9 个月** | Direct 试点运营；Router 以 Coding Agent 长时、多步骤任务验证连续性、故障恢复、请求成本归因和可复现评测 | Doc_04 提出的 task/session/stage 元数据、Session Stickiness、Benchmark Harness 与 Cost per Successful Task 均为待验证设计，不是已实现能力或效果承诺 |
| **第 10–12 个月** | 扩大已验证的客户和 Provider 覆盖，改善运营效率与产品化 | Canary、路由解释、规则调优及更多 Workload Profile 准备属于路线图下的设计建议，按试点结果确认 |

Doc_02 另以 Phase 1–6 描述技术实现与发布顺序：前四阶段使用免费测试额度，Phase 5 为真实资金发布 Gate，Phase 6 为分析和高级路由等后续能力。该编号是技术设计文档的阶段标记，不与 BP v0.3 的月份一一对应；只有 Gate 通过并取得明确批准后才开放真实收费流量。

## 7. 阅读时的决策状态提示

- BP v0.3 提供产品边界、12 个月节奏、预算和商业假设口径；Router 的实体定义、状态及财务不变量由 Doc_01–Doc_03 细化。
- Direct 的日志回捞与事后结算是独立产品流程；不得套用 Router 的调用前 Reservation 和请求级 Settlement。
- Doc_04 中 Coding 路由与评测为 Proposed；任务元数据、Session 连续性及成功任务成本等需要接口、客户需求和可复现实验进一步验证。Coding 是 BP v0.3 确认的 Router 首个重点验证工作负载，具体实现和效果仍待验证。
- Provider Cost 的运营归属与 Provider Payable 的会计确认是不同问题；后者按 ADR-0306 单独决策。
- 多模态扩展按 BP v0.3 §3.1 的客户需求、技术可行性及预算 Gate 分阶段评估；本摘要与 Doc_01–Doc_04 不将其纳入现行 MVP 承诺。

## 参考文档

- `documents/investor/BP-v0.3.md`：产品边界、路线图、商业假设与多模态扩展策略
- `documents/design/Doc_01_Request_Lifecycle_Intelligent_Routin.md`
- `documents/design/Doc_02_Billing_Ledger_Design.md`
- `documents/design/Doc_03_Cross_Document_Architecture_Contract.md`
- `documents/design/Doc_04_Intelligent_Routing_for_Long_running_Coding_Workloads.md`
