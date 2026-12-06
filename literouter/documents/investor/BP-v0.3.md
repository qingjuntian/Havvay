# PivotCloud 商业计划书

**版本：V0.3｜讨论稿**  
**目标读者：潜在投资人、BD 与项目决策者｜预算口径：人民币**

## 1. 项目摘要

PivotCloud 面向企业 AI 应用提供模型资源管理与调用基础设施，分为两条边界清晰的产品线：

- **PivotCloud Direct**：延续官方 Provider Key 直连业务，平台负责资源运营、Usage/成本数据采集、客户归属、对账和周期结算。
- **PivotCloud Router**：经 PivotCloud Gateway 发起模型请求，提供统一入口、多 Provider 调度、故障处理，以及请求级计量和结算基础。

Direct 立足现有客户与运营流程，优先把数据和账单链路做得可追溯；Router 建设可验证的企业级调用底座，并将 Coding Agent 作为近期重点验证的首个工作负载，关注长时、多步骤调用中的连续性、故障恢复、请求成本归因和可复现评测，不预设优化效果。二者可以共享必要的平台组件，但凭证、请求路径、计量来源和财务生命周期必须隔离。

**本轮建议聚焦**：在 8–9 个月 MVP 建设与验证周期内完成 Direct 运营闭环和 Router 可收费前的可靠调用、计量及账务基础；按阶段验收后，再决定扩展投入。预算为估算，不代表已批准融资或确定的商业条款。

## 2. 客户问题与切入点

企业从单一模型试用走向生产后，主要遇到三类问题：多 Provider 的接入和故障处理成本上升；团队、模型与资源之间的用量和成本难以核对；模型调用进入 Agent 等多步骤工作流后，单看 Token 单价不足以判断可靠性和任务成本。

优先客户包括已有模型资源管理需求的企业（Direct），以及能够控制 Model Endpoint、需要统一 Gateway 或多 Provider 故障切换的 AI 应用团队、Coding Agent 团队和企业 AI 平台（Router）。Coding Agent 是 Router 近期首个重点验证场景：长时、多步骤任务会带来跨 Request 的连续性、故障恢复和成本归因需求。先由现有客户流程和受控试点验证需求，不以未经验证的市场规模或节省比例作为投资结论。

## 3. 产品策略与边界

| 维度 | PivotCloud Direct | PivotCloud Router |
|---|---|---|
| 客户与调用者 | 企业客户；客户应用直接调用 Provider | AI 应用或企业平台；客户请求经 PivotCloud Gateway |
| 调用路径 | 客户 → Provider；PivotCloud 不在同步请求主链路中 | 客户 → Gateway → 选定 Provider；请求可能产生多个 Provider Attempt |
| Usage / 成本来源 | 回收 Provider 调用日志或 Usage；另行采集 Provider Cost/Billing Export | Gateway 请求及各 Attempt 的 Usage Observation；按 Attempt 记录 Provider Cost |
| 计费与结算 | 事后归属、核对并按周期生成客户账单（post-settled） | Provider Dispatch 前做 Request-level Reservation；结束后以 Request-level Settlement 确认客户财务结果 |
| MVP 范围 | 官方资源、客户/凭证关联、采集、归属、成本对账、客户账单 | 统一入口、基础 Provider 调度与熔断、Attempt 记录、Reservation、Settlement、账本及恢复；以 Coding Agent 为首个工作负载验证 |
| 明确非目标与隔离 | 按上游数据实际粒度标注客户 Usage 归属；Direct 使用事后结算流程 | Router 采用独立请求账务；当前 MVP 聚焦 Gateway、基础路由与可靠计费，不建设完整 Agent Runtime 或复杂自主路由训练 |

Direct 的归属精度分为 **Exact**（来源直接给出客户/Key 标识）、**Mapped**（由资源、Deployment、日志或经审计映射推导）和 **Unattributed**（证据不足，保留未归属）。映射须记录依据；不因账单需要而把不确定数据伪装成精确用量。

### 3.1 多模态扩展路径

现有 Router 架构提供可扩展基础：Request、Provider Attempt、Usage/Cost 记录、Request-level Settlement 和 Ledger 等核心生命周期可延续到新模态。实施路径是在复用核心财务模型的基础上，逐步补充模态适配与计量能力，并据此评估工程和运营投入。

按具体工作负载，需要扩展 Provider Adapter 与能力登记，规范模态请求和 Usage，定义相应计价单位，并将 Reservation 按模态价格、可计费金额和风险上限计算。路由策略、质量/延迟评测与 Benchmark 也需覆盖对应模态。实时音视频、大型媒体和异步处理场景还需专项评估传输、存储、隐私保护及数据生命周期，可能涉及更广泛的能力改造。

当前阶段聚焦文本调用和 Coding Agent 首个验证工作负载。多模态作为后续扩展方向，按客户需求、技术可行性及 API、评测、运营和工程预算评估结果设置 Gate，再分阶段规划与交付。

## 4. MVP：两条可验证的业务闭环

MVP 围绕四条运营主线交付：**模型调用主链路、供应商调度与熔断、账单结算与对账、异常处理与故障升级**。

**Direct 闭环**：登记 Provider Account、资源、客户与凭证关系；通过 Provider 支持的 push、pull 或文件导入回收调用日志/Usage 和 Cost Export；保留原始记录，设置 watermark（采集进度点），去重、规范化、补采并记录数据版本；按可靠维度归属；核对差异后依据客户合同规则生成周期账单及审计记录。采集或结算异步执行可以不阻塞客户请求，但必须持久化、幂等、可重试和可恢复，最终形成可核验的财务处理结果。

Direct 的 Provider 调用日志/Usage 与 Cost/Billing Export 是两条独立管道：前者反映调用用量，后者用于 Provider 成本归集与核对，不能直接视为逐请求客户 Usage 证据。只有能够可靠关联的记录才用于客户归属；证据不足的部分进入未归属或差异处理。Direct 是官方 Key 直连后的日志回捞与事后结算，不与 Router 请求前 Reservation、请求级 Settlement 的模式混用。

**Router 闭环**：认证客户并建立逻辑 Request；完成模型、候选 Provider 与客户价格解析；Provider Dispatch 前原子创建一次 Request-level Reservation；每次 Provider 调用独立记录为 Provider Attempt；记录各 Attempt 的 Usage Observation 与 Provider Cost；最后对 Request 写入一次 Settlement（包括零收费结果），释放或结转预留差额。未知 Provider 结果进入 Reconciliation，不得按零用量处理或默认重放。

**账务不变量**：一个逻辑 Request 可以有多个 Attempt，但客户收费与 Settlement 以 Request 为边界，Provider Cost 以 Attempt 为边界；账务操作幂等、持久、可审计，财务结果不可通过覆盖旧记录来修改。真实资金流量应在账务发布 Gate 通过后开放。

## 5. 商业模式与验证假设

Direct 的收入基础是客户合同约定的资源服务和结算规则，实际销售价格、Provider 成本、参考价格与客户账单金额分别管理；不把 Provider 实际成本或参考价自动等同于客户售价。

Router 的收费意愿、费率结构及客户预付方式仍需试点验证。**“平台预付钱包 + 按使用计费”是待验证方案，不是已确认政策**；订阅席位、BYOK、分销、项目级预算及其他收费方式也不作为既定事实写入 MVP。商业验证重点是客户是否愿意为统一接入、可靠性、治理和成本可见性付费，以及扣除 Provider 成本后的请求贡献毛利是否可持续。

## 6. 12 个月路线图与阶段决策

| 时间 | 交付重点 | 阶段判断 |
|---|---|---|
| 第 1–2 个月 | Direct 客户/资源/凭证和首批数据连接；Router Gateway、认证、Provider Adapter 与 Request 模型 | 验证数据源可接入、请求路径和权限边界 |
| 第 3–4 个月 | Direct 用量归属、规范化与 Cost 对账；Router 基础调度、Attempt 执行、熔断与恢复 | 验证归属证据及故障路径 |
| 第 5–6 个月 | Direct 客户账单和完整周期内部核验；Router Reservation、Settlement、Ledger、Observability | 财务发布 Gate 未通过前不开放真实收费流量 |
| 第 7–9 个月 | Direct 试点运营；Router 以 Coding Agent 长时、多步骤任务开展首个工作负载验证，评测连续性、故障恢复、请求成本归因和可复现基准 | 以受控试点检验工作负载适配与可靠性，不承诺未经验证的优化效果 |
| 第 10–12 个月 | 扩大已验证的客户和 Provider 覆盖，改善运营效率与产品化 | 根据试点结果决定下一年度范围和预算 |

路线图为目标节奏，取决于 Provider 数据权限、接入条件、团队招聘和客户试点；后续架构扩展依据需求、技术评估和预算 Gate 分阶段推进。

## 7. 团队与交付能力

以下为按阶段配置的**约 8–9 FTE 核心能力规划**，用于估算交付所需职能，不代表现有实名团队或已确认的招聘承诺。

| 职能 | 规划人数 | 主要职责 |
|---|---:|---|
| 技术负责人 / 架构师 | 1 | 技术架构、Direct/Router 边界及关键决策 |
| Gateway / Backend | 3 | Gateway、Provider Adapter、Request/Attempt 与路由执行 |
| Billing / Data | 1 | Usage、Cost、Billing、Ledger 与 Reconciliation |
| Frontend | 1 | Direct 和 Router 管理界面 |
| QA / SRE | 1 | 自动化测试、可观测性、可靠性与生产运维 |
| Routing / Evaluation | 1 | 能力登记、路由策略与 Benchmark |
| Product / PM | 1 | 产品规划、交付管理和客户试点协调 |

投入应随交付爬坡：第 1–2 个月优先技术负责人、Backend、Billing/Data 和 Product；第 3–4 个月补充 Gateway/Backend、Frontend、QA/SRE；第 5–6 个月聚焦账务验证与测试；第 7–9 个月加强 Routing/Evaluation 和受控评测；第 10–12 个月支持试点、性能优化与产品化。具体到岗节奏和全成本待招聘及预算校准。

## 8. 竞争替代与定位假设

客户可根据控制权、接入便利、运维能力和跨 Provider 需求选择不同方案。下表描述的是替代路径及待验证的 PivotCloud 适配假设，不是对竞品能力或市场表现的结论。

| 替代方案 | 客户可能选择的原因 | PivotCloud 可验证的适配假设 |
|---|---|---|
| 直接调用 Provider | 直接连接所选供应商，链路和管理关系清晰 | Direct 可围绕已有官方资源服务补充跨资源用量归属、成本核对和周期结算；Router 是否能在多 Provider 或治理需求下提供额外价值，需由试点验证 |
| Provider 原生平台 | 使用该 Provider 提供的模型、资源和管理能力 | 若客户需要跨 Provider 调用与统一成本/用量视图，PivotCloud 可验证其跨供应商管理是否有用；不替代客户已有的原生工具 |
| 开源或自托管 Gateway（如 LiteLLM、New API） | 自主部署、按自身要求配置和运营 | 验证托管交付、Direct 运营衔接及请求级账务能力是否能降低客户自建维护负担；不假设开源方案存在普遍缺陷 |
| 企业自建 | 贴合内部架构、流程和控制要求 | 验证复用 PivotCloud 是否能缩短接入与对账工作；若客户的内部控制或定制要求更重要，自建仍可能是合适选择 |

当前的差异化方向是 Direct 资源与账单运营经验、跨 Provider Usage/Cost 管理、Request/Attempt 分层财务记录，以及以 Coding Agent 为首个验证场景的工作负载评测与路由。Coding 的连续性、故障恢复、请求成本归因等价值仍是待验证假设；需通过客户访谈、受控试点和可复现 Benchmark 衡量，不预设客户迁移意愿、成本改善或竞争优势。

## 9. 预算与资金口径

| 口径 | 估算金额 | 覆盖范围 |
|---|---:|---|
| MVP 建设与验证 | **650–900 万元** | 按 8–9 个月规划，覆盖 Direct、Router 及必要共享能力 |
| 首年产品建设与商业验证 | **1,000–1,500 万元** | 12 个月整体规划，包含 MVP、后续迭代、试点、运营及必要扩充 |

两个数字是不同周期口径：首年预算是全年整体规划，**不得与 MVP 预算相加**。均为当前估算，岗位全成本、到岗节奏、云资源、API/测试、客户集成及不确定性储备须随实施计划校准。Provider 预付款和客户账期等营运资金需求应另行按合同及回款周期测算，不在上述数字上推定或虚构金额。预算建议按阶段 Gate 释放。

## 10. 关键风险、控制措施与指标

- **Provider Usage 与 Cost 口径不一致或延迟修订**：双管道保留原始数据、来源和版本；使用 Exact/Mapped/Unattributed 标记；对账差异可追踪，未解决项不伪造客户用量。
- **Router 重试、超时或客户端断开造成重复成本/错误结算**：以 Request 和 Attempt 分层记录；Reservation 与 Settlement 幂等；结果不确定时保留状态并 Reconciliation。
- **Provider 接口、价格、限流或模型能力变化**：Adapter 隔离并按实际接入能力维护；将可用性、延迟、质量和成本共同纳入验证。
- **MVP 范围与客户接入风险**：按 Direct 账单闭环和 Router 文本调用底座分阶段交付；其他架构扩展根据已验证需求、技术评估和预算 Gate 排期，完整 Agent Runtime 与复杂自动优化另行评估。
- **单位经济性和付费意愿未经验证**：通过真实试点检查账单准确性、归属分布、请求成功率、延迟、客户留存、贡献毛利及必要时的任务完成成本，不把假设写成承诺。

关键阶段 Gate：Direct 至少完成一个完整账期的内部核验并能审计差异；Router 在真实收费前证明 Reservation、Usage、Settlement、Ledger 与恢复流程端到端一致；试点通过后再批准扩大 Provider、客户或产品范围。

## 11. 待确认事项与依据

影响下一阶段范围的事项：首批 Provider 及其 Usage/Cost 数据权限和更新周期；Direct 客户合同的价格与结算规则；Router 试点客户、预付/收费方案及上线验收标准；后续架构扩展的需求优先级和阶段投入。

详细实现和验收以项目设计文档为准：`documents/design/Doc_01_Request_Lifecycle_Intelligent_Routin.md`、`Doc_02_Billing_Ledger_Design.md`、`Doc_03_Cross_Document_Architecture_Contract.md`、`Doc_04_Intelligent_Routing_for_Long_running_Coding_Workloads.md`；流程用语参考 `documents/requirement/02_业务流程图与运营流程图.html`。

## 附录 A｜产品架构与 Direct / Router 边界

| 边界 | PivotCloud Direct | PivotCloud Router |
|---|---|---|
| 调用路径 | 客户持官方 Provider Key，客户应用直接调用 Provider；PivotCloud 不经过同步请求链路 | 客户应用调用 PivotCloud Gateway，由 Gateway 认证、选择 Provider 并转发请求 |
| 用量与成本 | 分别回收 Provider 调用日志/Usage 与 Cost/Billing Export；前者用于用量归属，后者用于成本归集和核对；按周期事后结算 | Gateway 创建一个逻辑 Request，可产生多个 Provider Attempt；Usage Observation 与 Provider Cost 按 Attempt 记录，客户按 Request Settlement 结算 |
| 共享与隔离 | 可复用经确认的 Provider/模型元数据及通用运维能力；客户凭证、授权、原始数据和 Direct 账务隔离管理 | Router 使用独立 Gateway 凭证和请求账务；不把 Direct 的账单导入当作 Router Reservation 或请求 Usage |

两条产品线的账务时序不同：Direct 是官方 Key 直连后的日志回捞、归属核对和事后结算；Router 则在 Provider 调用前进行 Request-level Reservation，随后记录 Attempt，最后做 Request-level Settlement。Cost Export 不等于逐请求客户 Usage；无法可靠归属的数据进入未归属或差异处理。

## 附录 B｜智能路由与财务可信度

Router 按四条业务主线组织：**模型调用主链路**接收和校验客户请求；**供应商调度与熔断**筛选可用候选、记录调用尝试并隔离故障；**账单结算与对账**将用量与价格规则形成可追溯财务结果；**异常处理与故障升级**负责恢复不确定请求、处理差异并留下审计记录。

财务对象关系可简化为：

`Request（一笔客户逻辑请求） → Reservation（调用前暂留额度） → Provider Attempt（一笔上游调用，可有多笔） → Usage Observation（每笔 Attempt 的用量观测）及 Provider Cost（每笔 Attempt 的成本） → Request Settlement（该 Request 唯一的客户结算结果） → Ledger（不可变账本记录）`

Reservation 和 Settlement 属于 Request；Usage Observation 与 Provider Cost 属于 Attempt。结算可包括明确的零收费结果；账务操作须幂等（重复处理不重复记账）、持久化且可恢复。异步处理可以与响应并行，同时通过可靠事件交付与 Reconciliation（对账及恢复）确保最终完成。Provider 结果未知时，保留 Reservation 并进入 Reconciliation，待结果确认后再结算；仅在上游语义确认安全的情况下重试。

Coding Agent 场景中，Gateway 可在调用方提供时利用 task/session/stage 等关联信息，评估多 Request 的连续性与成本；Gateway 仍只负责单次模型 Request 的路由和执行，不接管外部 Agent Runtime 的任务规划、工具执行或测试。首轮验证聚焦长时、多步骤调用、故障恢复、请求成本归因及可复现 Benchmark，不将评测假设写成已实现效果。

## 附录 C｜MVP 技术里程碑与验收 Gate

| 阶段 | 主要交付 | 阶段完成条件（摘要） |
|---|---|---|
| 第 1–2 个月：D1 / R1 | Direct 建立客户、资源、凭证和首批 Usage/Cost 数据连接；Router 完成认证、Provider Adapter、模型管理及基础 Request 记录 | 数据来源可追溯、凭证与客户权限隔离；Gateway 能记录请求并规范化基础 Provider 错误 |
| 第 3–4 个月：D2 / R2 | Direct 建立归属分类、补采去重、Cost 归集与差异处理；Router 建立候选筛选、能力登记、规则路由、Attempt 和安全故障处理 | 归属依据可审计，无法可靠归属的数据不计入客户；路由决策与 Attempt 可追踪，未知结果不触发不安全重试 |
| 第 5–6 个月：D3 / R3 | Direct 生成可追溯客户账单、完成完整周期内部核验和试点审核；Router 完成价格快照、Reservation、Usage Observation、Settlement、Ledger、幂等事件和 Reconciliation | Direct 账单可回溯至用量与价格；Router 的预留、结算和账本通过端到端一致性及恢复测试 |
| 第 7–9 个月：R4 | 在 Direct 试点运营基础上，将 Coding Agent 作为 Router 首个工作负载验证；评估调用方提供的 task/session/stage 元数据、跨 Request 连续性、故障恢复、请求成本归因和可复现 Benchmark | 试点与评测支持是否继续投入的判断；不预设效果或量化改善，也不把 Gateway 扩成 Agent Runtime |
| 第 10–12 个月：R5 | 汇总客户反馈，迭代可解释路由、规则参数、Canary/回归测试并完成商业化验证 | 根据真实试点、可靠性和单位经济性决定下一阶段范围，不自动扩张 |

阶段顺序与正文 12 个月计划一致；上述为验收摘要，不替代详细技术验收标准。阶段性开发和测试流量不得视为真实收费放行。开放 Router 真实资金流量前，须通过财务发布 Gate：Reservation 并发正确且不超额，Settlement/账本幂等且可重建；重复请求、模糊 Provider 超时、客户端断开、工作进程故障、事件重复/乱序和 Reconciliation 均通过测试；租户隔离与凭证安全检查通过，并完成明确的发布审批。不得以未定义的量化阈值替代这些验证。

