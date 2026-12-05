这条记录很有价值。它让我们可以把 PivotCloud Direct 从抽象的“Provider Billing Connector + 客户账单”设计，进一步落实到真实的 Azure Cost 数据结构。

我先给出一个核心判断：

**这条记录属于 Azure Cost/Billing 明细，而不是客户逐请求的 Token Usage 明细。PivotCloud Direct 可以用它做 Provider 成本归集、成本核对和客户账单的成本基础，但不能直接把它当作客户的实际 Token Usage 记录。**

这会影响我们之前 BP 中几个重要设计：Usage 与 Billing 双管道、客户归属、计费粒度、价格规则和对账。

下面具体拆解。

## **1. 这条记录实际告诉了我们什么？**

从字段看，它很像 Azure Cost Management Cost Details / Exports 的明细结构，记录了一笔 Azure OpenAI / Foundry Models 的消费费用。

几个关键字段：

| 字段                          | 当前记录的值                               | 对 Direct 的意义            |
| --------------------------- | ------------------------------------ | ----------------------- |
| `billingProfileName`        | Serendipity One Inc.                 | Billing Profile 维度      |
| `servicePeriodStartDate`    | 2026-10-01                           | 服务周期开始                  |
| `servicePeriodEndDate`      | 2026-11-01                           | 服务周期结束                  |
| `date`                      | 2026-10-09                           | 费用发生日期                  |
| `serviceFamily`             | AI + Machine Learning                | 服务分类                    |
| `consumedService`           | Microsoft.CognitiveServices          | Azure 服务                |
| `meterName`                 | 5.6 sol ShortCo Inp Std Gl 1M Tokens | 计费 Meter 描述             |
| `meterCategory`             | Foundry Models                       | 产品分类                    |
| `meterSubCategory`          | Azure OpenAI GPT5                    | 模型/服务分类                 |
| `meterRegion`               | US East 2                            | Meter 区域                |
| `resourceLocation`          | eastus2                              | Azure Resource Location |
| `effectivePrice`            | 3.16                                 | 实际生效单价                  |
| `quantity`                  | 0.06708                              | 消耗数量                    |
| `unitOfMeasure`             | 1M                                   | 计量单位                    |
| `costInBillingCurrency`     | 0.2119728 USD                        | 实际费用                    |
| `paygCostInBillingCurrency` | 0.26832 USD                          | Pay-as-you-go 参考成本      |
| `pricingModel`              | OnDemand                             | 计价模式                    |
| `tags`                      | deployment、project                   | 可用于辅助归属                 |

有一个值得注意的计算：

\\[ 0.06708 \times 3.16 = 0.2119728 \\]

这与 `costInBillingCurrency` 完全一致。

也就是说，这条记录的实际成本可以由 `quantity × effectivePrice` 解释。

而：

\\[ 0.06708 \times 4.00 = 0.26832 \\]

对应 `paygCostInBillingCurrency`，说明这条记录的实际生效单价低于 Pay-as-you-go 参考价格。

**因此，Direct 必须同时保留实际成本和参考成本，不能只保留一个 Price 字段。**

## **2. 对 PivotCloud Direct 最重要的五个注意点**

### **2.1 Cost 明细不等于 Token Usage 明细**

这是最重要的区别。

这条记录有：

- `quantity = 0.06708`
- `unitOfMeasure = 1M`
- `meterName = 5.6 sol ShortCo Inp Std Gl 1M Tokens`

从 Meter 名称看，它很可能对应某一种特定的模型输入 Token 计量项。但我们还不能仅凭这条账单记录，就断言它等于某个客户某一天的完整 Input Token Usage。

例如，它没有提供：

- Request ID
- API Key ID
- 单次请求的 Token 数
- 客户 ID
- 完整的 Usage 统计
- 可直接关联的 Gateway 请求日志

因此，Direct 应该把这条数据存为 **Provider Cost Record**，而不是直接存为客户的 Usage Record。

建议采用两套标准数据模型：

| 数据对象                  | 主要字段                                              | 数据来源                            |
| --------------------- | ------------------------------------------------- | ------------------------------- |
| Provider Usage Record | model、deployment、tokens、date、resource、usage type  | Azure Usage / Monitoring / Logs |
| Provider Cost Record  | meter、quantity、effective price、cost、currency、date | Azure Cost Details / Export     |

两套数据通过 Provider Account、Resource、Deployment、Model、Meter 和时间窗口进行关联。

这样即使 Azure 账单数据和 Usage 数据存在延迟、粒度差异，也不会混淆。

### **2.2 客户归属要重点关注 Tags**

这条记录有一个非常有价值的字段：

`tags = {"deployment":"gpt-5.6-sol","project":"xx8-openai"}`

但以下字段为空：

- `SubscriptionId`
- `resourceGroupName`
- `ResourceId`
- `billingAccountId`
- `invoiceId`

这意味着，至少在这条样本中，我们不能依靠 Resource ID、Subscription ID 或 Invoice ID 来完成客户归属。

Tags 可能成为重要的辅助归属依据。

我建议 Direct 建立一套显式映射：

| Azure 字段                           | PivotCloud 内部映射          |
| ---------------------------------- | ------------------------ |
| `billingProfileId`                 | Provider Billing Profile |
| `SubscriptionId`                   | Provider Subscription    |
| `ResourceId`                       | Provider Resource        |
| `tags.project`                     | Internal Project         |
| `tags.deployment`                  | Model Deployment         |
| `meterName`                        | Provider Meter           |
| `ProductName` / `meterSubCategory` | Model / Service          |

其中，`project` 和 `deployment` 应当作为可配置的映射规则，而不是直接把 Tag 值当成客户 ID。

例如：

`xx8-openai → PivotCloud Project P001 → Customer C001`

这个映射应有生效时间、维护人和审计记录。

还有一个重要问题：Azure Tags 不一定存在于所有 Cost Records 中，也不保证每次修改 Tag 后都能追溯到历史成本。因此，不能把 Tags 当作唯一的客户归属依据。

**我的建议：Direct 的客户归属模型应支持多维度映射，并明确记录每条 Cost Record 的归属依据和置信等级。**

### **2.3 必须区分实际成本、Pay-as-you-go 成本和客户售价**

这条记录恰好提供了三个不同的价格概念：

| 字段                          | 数值         | 含义                 |
| --------------------------- | ---------- | ------------------ |
| `effectivePrice`            | $3.16      | 本次消费实际生效单价         |
| `PayGPrice`                 | $4.00      | Pay-as-you-go 参考单价 |
| `costInBillingCurrency`     | $0.2119728 | 实际成本               |
| `paygCostInBillingCurrency` | $0.26832   | 按 PayG 参考价格计算的成本   |

两种成本之间的差额：

\\[ 0.26832 - 0.2119728 = 0.0563472 \\]

相对于 PayG 参考成本，实际成本低约 21%。

这里有三个不同的商业概念：

1. **Provider Actual Cost**：公司实际承担的 Provider 成本。
2. **Provider Reference Cost**：例如 PayG 参考价格，用于比较和分析。
3. **Customer Selling Price**：PivotCloud 与客户约定的销售价格。

这三个价格不能混为一谈。

例如，公司与客户约定按 $3.60 / 1M 计费，那么客户账单就应该依据客户合同中的价格规则计算，而不是直接使用 Azure 的 `effectivePrice` 或 `PayGPrice`。

我建议 Direct 的价格体系至少保留：

- Provider Effective Cost。
- Provider PayG Reference Price。
- Customer Contract Price。
- Customer Billing Amount。
- Margin / Cost Difference。

此外，`isAzureCreditEligible = TRUE` 只表示这项费用符合 Azure Credit Eligibility 条件，不能据此认定已经使用了 Credit 或者实际成本已经被抵扣。

### **2.4 必须处理多种时间维度**

这条记录同时出现：

- `date = 2026-10-09`
- `servicePeriodStartDate = 2026-10-01`
- `servicePeriodEndDate = 2026-11-01`
- `billingPeriodStartDate` 和 `billingPeriodEndDate` 为空

这提醒我们，Direct 不能只用一个 `date` 字段表达所有时间。

建议标准数据模型区分：

| 时间字段                       | 用途                      |
| -------------------------- | ----------------------- |
| `usage_date`               | Provider 记录的费用发生日期      |
| `service_period_start/end` | 服务计费周期                  |
| `billing_period_start/end` | Provider Billing Period |
| `invoice_date`             | 发票日期                    |
| `ingested_at`              | PivotCloud 实际采集时间       |
| `source_updated_at`        | 来源数据更新时间（如有）            |

特别要注意：Cost Export 可能发生历史修订或补充数据。系统不能假设某一天采集到的数据就是最终值。

因此应支持：

- 历史数据重新拉取。
- 数据版本或快照。
- 增量更新。
- 重复数据识别。
- 历史账单差异追踪。

### **2.5 Cost Record 不能只用 Invoice ID 去重**

这条记录的 `invoiceId` 为空。

如果系统使用 `invoiceId + date` 作为唯一键，就无法处理这类数据。

建议采用源记录 ID 优先、复合业务键兜底的策略：

- 如果 Provider 提供稳定的原始记录 ID，优先使用。
- 如果没有，使用来源、Billing Profile、服务日期、Meter、Resource、Deployment、价格、数量和成本等字段构建复合识别键。
- 对历史 Export 的重新导入，应通过批次和数据版本管理，避免把同一条数据重复累计。

但也要注意：两个完全相同的成本明细不一定就是重复记录。因此，复合键需要结合 Azure Export 的实际数据粒度、导出批次和更新机制验证，不能简单地把字段完全相同的两行都删除。

## **3. 这对 Direct MVP 的功能设计有什么影响？**

我认为需要在现有 BP 的 Direct MVP 中明确增加或强化以下功能。

| 功能模块                      | 基于这条记录需要特别增加的能力                                      | 优先级 |
| ------------------------- | ---------------------------------------------------- | --- |
| Azure Cost Connector      | 支持 Cost Details / Export 字段完整采集                      | P0  |
| 标准化数据模型                   | 保留原始字段，并标准化 Meter、Price、Quantity、Cost                | P0  |
| Customer Attribution      | 支持 Tag、Deployment、Project、Resource 多维映射              | P0  |
| Cost Classification       | 区分 Effective Cost、PayG Reference Cost、Customer Price | P0  |
| Historical Reconciliation | 支持补采、修订、重复识别和差异追踪                                    | P0  |
| Usage Connector           | 单独接入 Token Usage / Monitoring 数据                     | P0  |
| Margin Analysis           | 按客户、Deployment、Model 统计毛利                            | P1  |
| Invoice Management        | Provider Invoice 与 Cost Export 的关联                   | P1  |

这里有个值得特别强调的架构原则：

**不要把 Azure Cost Export 的字段直接作为 PivotCloud 的核心业务数据模型。**

应该采用两层结构：

1. Raw Provider Data：完整保留 Azure 原始记录，确保可追溯。
2. Canonical Cost Record：转换为 PivotCloud 自己的标准 Cost 数据模型。

这样未来接入 AWS Bedrock 或其他 Provider 时，不需要围绕 Azure 的字段重新设计整个系统。

## **4. 我建议把这条记录转化成三个具体的 BP 修改**

**修改一：第 4 章 Direct 技术架构**

明确 Azure Cost Connector 必须支持 Cost Details / Exports 的原始字段，并保留 Billing Profile、Subscription、Resource、Tags、Meter、Pricing Model、Quantity、Effective Price 和 Cost 等维度。

**修改二：第 9 章 Direct MVP**

增加一项明确交付：

> Azure Cost 数据归集与多维客户归属：支持基于 Billing Profile、Subscription、Resource、Deployment、Project Tag 和 Meter 的成本映射；保留归属依据，无法可靠归属的记录进入 Unattributed Cost Pool。

**修改三：第 13 章 Direct 验收**

增加三个验收项目：

- Cost 数据能够从原始 Azure Export 追溯到标准化 Cost Record。
- 同一成本记录经过重复导入、历史补采和数据修订后，不会造成错误累计。
- Cost 能够按客户、Project、Deployment、Model、Meter 等维度分析，并区分已归属和未归属成本。

## **5. 我还想特别确认一个业务问题**

从这条记录看，Azure 提供给我们的成本维度已经比较丰富，但还没有证明我们能拿到同一 Deployment 对应的实际 Token Usage。

这决定了 Direct 应该采用哪一种客户计费模式：

- **模式 A：** 按 Provider 实际 Usage（例如 Token 数量）向客户计费。
- **模式 B：** 按 Provider Cost 加约定 Margin 向客户计费。
- **模式 C：** 两种模式并存，由客户合同决定。

我的建议是让系统支持 C，而不是把 Direct 的账单模型设计成只能按 Token 计费。

另外，`meterName` 中的 `Inp` 看起来可能表示 Input Token，但需要用 Azure 对应 Meter 的官方定义或价格表进一步核实，不能仅凭名称确认其精确计量语义。

**我建议下一步优先做一件事：** 用这份真实 Azure 账单作为样本，设计 PivotCloud Direct 的 Canonical Usage Record 和 Canonical Cost Record，并明确两者如何关联。这会比继续抽象讨论 Direct 功能范围更有价值。