问题：
我理解我们的gateway目标client是agent，但是coding agent目前比较大的就是那几个，他们有使用我们的gateway的动机吗？


回答：
我认为这是我们现在必须认真验证的一个商业问题，而且它可能会影响产品定位。

我的初步判断是：大型 Coding Agent 厂商未必是我们最容易获得的客户，甚至未必有很强的动机接入一个第三方 Gateway。真正值得优先争取的，可能是正在构建 Coding Agent、但不想自己维护完整模型基础设施的团队，以及企业内部的 Agent 平台团队。

这里要区分两件事：

1. 谁是我们产品的技术使用者？——Agent。
2. 谁最有可能为 Gateway 付费？——不一定是 Agent 厂商，也可能是企业、Agent 平台运营方或开发者工具平台。

我从客户动机、竞争关系和接入成本三个角度分析一下。

## 1. 先看几个代表性 Coding Agent：它们有没有接入动机？

我把市场上的 Agent 分成三类。它们的商业动机差异很大。

### A. 大型商业 Coding Agent：Cursor、GitHub Copilot、Devin

[Cursor - AI Code Editor Tool for Faster Development & Developers | itirupati.com](https://images.openai.com/static-rsc-4/VpUBKVJVXV7fNb9cW9lC0WwEL7Ev1STMOU_rUGs7nYGJI1GxggS-Un3YnjzA5gGYQhB5TsMPr_szy4uKNTPoR996TcSkTRzp6q98AszBFPpQTz4JehMRk9sFuSdUZGXAliKMx7PidH8Qz62gY_LIw3fa7y4qecELtwYCHI2tAJw?purpose=inline)

Cursor

接入动机偏弱

- 它自己已经有模型选择和路由能力。
- 核心产品体验、模型调用成本和用户订阅收入都掌握在自己手里。
- 引入第三方 Gateway 会增加延迟、故障点和供应商依赖。

但有一个重要例外：Cursor 的部分本地 Chat / Agent 功能支持自定义 OpenAI-compatible Base URL，也支持通过 AI Gateway 使用模型。Cloud、Background Agents、Tab、Auto 等功能并不都支持外部 Gateway。

[image](https://www.google.com/s2/favicons?domain=https://help.openai.com\&sz=32)

OpenAI Help Center+1



[Jual Github Copilot 12 Months Private | Shopee Indonesia](https://images.openai.com/static-rsc-4/yiRC1zIxJnt3bg3KS5QBJdb-bQnGsC8ovHkaHsMSj9MtIvxLzUyHVBOKuehXqoNdvbO6sesOQ8oFITkMlQ2hQ3dR18JwnvUsgDE0ZilZkcTtTVXtKYKcsdEi925sXAuOaeNUDEW_AqU5F0RDTgXDtT5-E2Kfl-4MB02F3ysOgK4?purpose=inline)

GitHub Copilot

直接接入动机偏弱

- GitHub 已经提供模型选择、BYOK 和 Enterprise Custom Models。
- 企业管理员可以配置自定义模型，包括 OpenAI-compatible providers。
- 它有动力控制自己的模型生态和企业使用数据。

GitHub 的企业 Custom Models 由 GitHub 管理配置并通过 Copilot API 路由；这说明它可能需要 Gateway 能力，但不代表它需要采购我们的第三方 Gateway。

[image](https://www.google.com/s2/favicons?domain=https://docs.github.com\&sz=32)

GitHub Docs+2



[Devin IA - Ingeniero de software autónomo para equipos de desarrollo](https://images.openai.com/static-rsc-4/XjqwnDBYpK0mdiEZ-VmR2E09eJWYb1vHMxjnDDfIWkOU2nCtMqNde5SKTMoh9I8wXkpPd3xcW6RcmOXUH8fmDxDFA13d2eAI4bACO_x4IpvyLxxLcwLi50WiDh5k6JtgYRAwpQCNaBZ8V4Vp3L1Iq5JeG0zX7J_RnawHsR7Z81w?purpose=inline)

Devin

接入动机偏弱，需验证

- 它的核心价值是端到端软件工程执行。
- 如果模型路由已经是内部能力，外部 Gateway 很难成为优先采购项。
- 但大型企业客户对模型供应商选择、成本透明和数据边界可能有独立需求。

我的判断：这些厂商可以作为潜在客户，但不应该作为 MVP 的主要获客假设。

尤其不能因为它们使用多个模型，就推断它们愿意把模型流量交给我们。它们完全可能自己构建路由系统。

### B. 开源或可配置 Coding Agent：Cline、Continue 等

[How to Use Cline - Getting Started Guide (2026) | Delv](https://images.openai.com/static-rsc-4/WPUdIU2mXuVmC_QQBSo75nkF44Wt19lM8IWVJ9que8sN5GHIjgNUiCdgE4m1LcYSZCjdYqoqKkUno0jPJnzrJDzm__z5vApWwl-lGPIW6ryYdUiHyNxZRbhOYpPLkXRj5pelH9P6wNCm2-P0dsLnay0PD3SBPPG4SQsvBxFAouI?purpose=inline)

Cline

接入条件较好，但竞争激烈

- 已经支持 OpenRouter。
- 支持多种模型 Provider。
- 有 OpenAI-compatible Provider 扩展模式。

Cline 已经把 OpenRouter 作为可配置 Provider，因此接入 Gateway 的技术门槛不高。但这也意味着我们必须回答：为什么不用 OpenRouter？

[image](https://www.google.com/s2/favicons?domain=https://openrouter.ai\&sz=32)

OpenRouter+1



[Shipyard | Continue.dev](https://images.openai.com/static-rsc-4/H3WMvA06JME4A14rH46u2w02lu2pQlStUplQldfbvVk8NsOPfVv_UcxxSeESjANl47_PajYkM-hX6hp_e2bv3HdgdpJrikhgsBKP49yvhUCgskuApJLpQ_Tjd0QORGgMw0mzydxYKf6UpNQpP302ZSf0T7bvZm6PKrUHoBLZq1Q?purpose=inline)

Continue

值得验证

- 这类可配置 Agent 更容易替换模型 Endpoint。
- 不需要我们控制它们的 Agent Runtime。
- 可以通过兼容 API 的方式接入。

这类产品是更现实的集成对象，但也存在一个问题：开源用户未必愿意为 Gateway 付费，产品维护团队也未必有采购预算。

### C. 正在开发自己 Agent 的团队和企业内部平台

我认为最值得优先验证

例如：

- AI Coding Startup：正在开发自己的 Coding Agent。
- Enterprise AI Platform Team：为内部开发者构建统一 Agent Platform。
- AI Software Development Company：用 Agent 自动处理内部软件工程任务。
- Agent Infrastructure Startup：构建多 Agent、多模型的执行平台。

这些客户通常没有必要自己从零构建完整的模型基础设施。

他们可能同时使用 OpenAI、Anthropic、Google 和其他 Provider，也可能需要处理多个 Agent、多个团队、不同成本预算和不同模型策略。

对他们来说，Gateway 是基础设施，而不是额外的产品依赖。

## 2. 为什么这些客户会愿意使用我们的 Gateway？

我认为客户真正购买的不是「又一个模型 API」，而是以下五种能力。

| 客户痛点                | Gateway 能提供的价值                          |
| ------------------- | --------------------------------------- |
| 多模型、多 Provider 管理复杂 | 一个统一 API、统一凭证和模型目录                      |
| 模型成本越来越高            | 按任务阶段优化模型选择，降低 Cost per Successful Task |
| Provider 不稳定        | Retry、Fallback、Health-aware Routing     |
| 企业难以控制 AI 支出        | Tenant / Team / Agent 级成本统计与预算策略        |
| 无法知道哪个模型真正有效        | 关联 Agent 执行结果，分析模型的实际任务表现               |

这里有一个特别重要的区别：

普通 LLM Gateway 卖的是 Model Access、Routing 和 Observability；我们希望进一步卖的是 Agent Workload Economics。

举个例子：

某企业有 100 个开发者，使用 3 种 Coding Agent，连接 4 家模型 Provider。

如果没有统一 Gateway：

- 每个 Agent 自己配置 Provider。
- 每个团队自己管理 API Key。
- 成本分散在不同 Provider 账单中。
- 企业难以比较不同模型的实际任务完成成本。
- 故障和模型切换策略分散在各个 Agent 中。

如果使用我们的 Gateway：

- 企业统一管理模型入口。
- Agent 不必关心底层 Provider。
- 可以按照 Coding Stage 选择模型。
- 可以统一控制成本、Fallback 和权限。
- 可以分析每种路由策略的任务完成效果。

这才是企业付费的理由。

## 3. 但我们面临一个更大的问题：为什么不直接使用 OpenRouter？

这是我们真正需要回答的竞争问题。

OpenRouter 已经具备：

- 多 Provider 统一 API。
- 模型选择和自动路由。
- Coding 专用 Auto Code Router。
- Provider Fallback。
- 模型价格和使用量信息。
- 与 Cline 等 Coding Agent 的集成。

参考：[OpenRouter Auto Router / Auto Code](https://openrouter.ai/blog/announcements/auto-and-auto-code-routers/?utm_source=chatgpt.com)、[Cline integration](https://openrouter.ai/works-with-openrouter/cline?utm_source=chatgpt.com)。

因此，如果我们的产品只有：

- `task_type`
- `stage`
- Model Selection
- Provider Fallback
- Cost Tracking

那么我认为竞争力还不够。

因为这些能力很容易被 OpenRouter 或其他 Gateway 逐步覆盖。

我们需要建立更有价值的能力：

| 维度              | 普通 Gateway               | 我们希望提供                    |
| --------------- | ------------------------ | ------------------------- |
| Routing         | 单次 Request 优化            | 跨 Task 的 Request 优化       |
| Context         | Request 级信息              | Task / Session Continuity |
| Model Selection | 按模型能力、价格选择               | 按 Stage 和历史执行效果选择         |
| Switching       | Provider 故障时切换           | 考虑上下文兼容性和切换收益             |
| Cost            | Cost per Token / Request | Cost per Successful Task  |
| Evaluation      | API 调用成功率                | Coding Task 完成率、测试通过率     |

但要强调：右边是我们的目标能力，并不是已经验证的竞争壁垒。特别是 Task Outcome Feedback 和 Cost per Successful Task，需要我们真正建立数据闭环。

## 4. 我建议重新定义我们的 Target Customer

我会把潜在客户分成三个优先级：

Priority 1：Agent Platform Builders

最优先

正在开发 Coding Agent 或其他长程 Agent 的初创公司和技术团队。

购买动机： 不想自己维护复杂的多模型路由、成本管理和 Provider 故障处理。

Priority 2：Enterprise AI Platform Teams

高价值

为企业内部多个 Agent 和开发团队建设统一 AI 基础设施的团队。

购买动机： 统一模型访问、成本治理、权限、安全和审计。

Priority 3：Existing Coding Agent Vendors

战略客户

Cursor、Cline、Continue 等已经有模型调用能力的产品。

购买动机： 外部模型接入、企业客户需求、成本优化和模型路由能力补充。

问题： 它们可能自己构建，或已经有 OpenRouter 等供应商。

## 5. 这对我们的 MVP 意味着什么？

我建议做一个重要调整：不要把 MVP 的成功标准定义成「成功接入几个大型 Coding Agent」。

因为大型厂商有很强的议价能力，也有能力自己实现 Gateway。

MVP 更应该证明：

1. 一个 Agent 开发团队可以在较低改造成本下接入我们的 Gateway。
2. 不需要修改 Agent Planner、Tool Execution 和 Task Lifecycle。
3. 普通 OpenAI-compatible API 调用也能正常工作。
4. 提供 Task Metadata 时，能够获得更好的 Stage-aware Routing。
5. 在固定 Agent Harness 和任务集的 Benchmark 中，能够降低 Cost per Successful Task，或者提高任务完成率。
6. 企业能够从统一 Gateway 获得真正有价值的成本和运行数据。

特别是第 2 点：我们不应该要求客户为了使用 Gateway 而重写自己的 Agent。

## 6. 我认为现在最值得做的商业验证

在继续扩大 Doc 04 的技术设计之前，我建议做一轮 Customer Discovery。

不是问客户「你们需不需要一个 Intelligent Gateway」，而是问他们目前真实的模型基础设施问题：

- 你们现在直接调用 Provider，还是使用 OpenRouter / LiteLLM？
- 谁负责模型选择和 Fallback？
- 每月模型成本是多少？是否有明确的优化目标？
- 是否能统计每个 Coding Task 的真实成本和成功率？
- 是否愿意把模型调用流量经过第三方 Gateway？
- 如果愿意，最重要的采购条件是什么？价格、稳定性、数据安全，还是模型路由效果？

我建议先找 10 个正在开发 Coding Agent 的团队，以及 5 个企业 AI Platform 团队访谈。

如果他们最大的痛点只是「想便宜地访问更多模型」，OpenRouter 已经是强竞争者。

如果他们真正的痛点是「多个 Agent 的模型成本、执行质量和可靠性无法统一管理」，那才是我们更值得切入的市场。

我的最终判断：我们的客户不应该被狭义定义为 Coding Agent，而应该是需要管理多个 Agent、多个模型和长程 AI Workload 的平台运营方。Coding Agent 是第一个垂直场景，不一定是最终客户边界。

这也意味着我们之前确定的 Hybrid 方向仍然合理：MVP 做 Gateway，架构为 Task-aware Routing 做准备，但商业定位应当从第一天就考虑 Agent Platform 和 Enterprise，而不是只盯着几家知名 Coding Agent 厂商。

下一步我建议把这套分析整理成一份简短的 Target Customer & Go-to-Market Strategy，并据此调整 Doc 04 的 Product Scope。