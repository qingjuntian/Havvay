# 保无忧 · 理清保单，全家无忧

一个本地优先的家庭保险档案 MVP，用于整理保单、缴费安排、受益人和分红/回馈信息。

系统架构、登录流程、FF-Agent 接口和数据库设计见 [DESIGN.md](DESIGN.md)。

## 使用

启动服务后，才能使用保单、家庭成员、条款归档和 Agent 问答功能。在 macOS 终端进入项目文件夹并运行：

```sh
python3 src/server.py
```

首次启动会使用系统 Swift 编译一个 PDFKit/Vision 小工具；随后在浏览器访问 `http://127.0.0.1:8765`。默认仅监听本机地址，认证默认关闭。可以从“产品条款库”上传通用条款，也可以在保单详情上传或关联条款；同一份条款可关联多份保单。原始 PDF 和提取文本保存在 baoview 的 NAS 数据目录/SQLite 中，baoview 把按页提取的文本交给 Agent 建立向量索引。上传条款不会尝试填入个人保单表单。Agent 索引失败时，原件和提取文本仍保留，可在条款库中重试。

## 日志

应用将 JSON 日志写入标准输出，供现有 Alloy 收集；不创建应用日志文件。`LOG_LEVEL` 默认 `INFO`，可设为 `DEBUG`、`INFO`、`WARNING`、`ERROR` 或 `CRITICAL`。健康检查仅在 DEBUG 级别记录。响应的 `X-Request-ID` 可用于关联请求日志；传入的 UUID 会被沿用，其他值会被替换。`FF_ENVIRONMENT`（未设置时回退到 `ENV`，默认 `development`）为 `development` 时，聊天问题会显示对应的 request ID；其他环境隐藏该信息。动态 URL 段不会写入日志，仅记录路由模板；仅应用生成的保单 ID 会记录，以免泄露导入的个人数据。异常堆栈只包含文件名、行号和函数名，不包含异常消息或源码。

## 产品条款上传与旧版本地索引

上传支持最大 20 MB、500 页的非加密 PDF。FF 使用 macOS PDFKit/Vision 或 Linux PDF 提取程序读取一次文字，并把分页文本、产品名称/保险公司等可识别元数据保存到主 SQLite 数据库；原始文件保存在 `data/policy-documents/`。保单详情可上传新条款，或关联条款库中的已有文档；关联只更新保单与文档的关系，不复制或删除 PDF。同一文档可关联多份保单。FF 通过服务令牌把同一份分页文本和元数据提交给 Agent；Agent 脱敏证件号和手机号、分块并生成 embedding，写入 `INSURANCE_CONTRACTS_COLLECTION` 指定的专用 collection（默认 `insurance_contracts`）；该 collection 也会加入 Agent 检索范围。条款库展示归档、关联保单和索引状态，并提供失败后的重试操作。

FF 仍保留旧版 `/index-pdf` 和 `/rag-search` 本机接口，索引保存在 `data/.ff-rag-index.sqlite3`，使用本地中文字符 n-gram，仅用于相似文本定位，不是模型问答。新上传的产品条款走 Agent 的 Qdrant collection，不写入这个旧索引。

## 群晖远程访问与 Authentik Passkey

远程使用时由 Authentik 完成登录，FF 使用 OIDC 验证身份并保护页面和数据 API。家人先在 Authentik 为自己的账号注册 Passkey；iPhone Safari 登录时会通过 WebAuthn 调用 Face ID。Face ID/Passkey 不由 FF 保存或验证。

1. 在 Authentik 创建 OAuth2/OpenID Provider 和对应 Application，授权范围至少包含 `openid`、`email`、`profile`。Provider 的 Redirect URI 使用严格匹配：`https://<FF 公网域名>/auth/callback`，并登记退出后的回跳地址 `https://<FF 公网域名>/`。使用默认的 Provider-specific Issuer 模式，并从 Provider 页面复制 Issuer、Client ID 和 Client Secret；不要自行拼接 Issuer。
2. 为 Provider 配置 RS256 或 ES256 签名证书，并使用 `client_secret_basic` 客户端认证。FF 会通过 discovery/JWKS 验证 ID Token；未配置签名证书时 Authentik 可能使用 HS256，当前 FF 不接受该算法。
3. 建立专用的无密码认证流程：使用只允许 `webauthn` 设备类型的 Authenticator Validation stage，并以 User Login stage 结束；将它接入 Authentik 实际用于 FF 登录的入口，也可从 Identification stage 的 Passwordless flow 链接进入。若要求只能用 Passkey，不能保留可绕过到密码登录的入口。需要 Passkey 自动填充时，使用支持 discoverable credential 的注册方式；WebAuthn Hints 可选 `Client device` 以优先使用 iPhone 本机认证器，浏览器仍可能忽略提示。
4. 在 Authentik 配置 WebAuthn Authenticator Setup stage，让家人注册各自的 Passkey；将需要访问 FF 的家人加入该 Application 的授权策略/组。Authenticator Validation stage 应只允许 WebAuthn，并对未注册的账号拒绝或引导注册，不要静默跳过。
5. FF 会要求 ID Token 中 `email_verified=true`，且邮箱必须在 `FF_OIDC_ALLOWED_USERS` 中。Authentik 2025.10 起 email scope 的 `email_verified` 默认值为 `false`；需配置可信的邮箱验证流程/Scope mapping，使已核验邮箱获得 `true`，不要仅为通过检查就给未核验地址标记为已验证。
6. 确认 Authentik 和 FF 都使用有效 HTTPS 证书，并能通过各自公网域名访问。iPhone 的 Passkey 依赖 HTTPS 和正确的域名；Face ID 是否每次都出现，还受 Authentik 的 SSO 会话及认证流程策略影响。
7. 若希望从 FF 退出时同时结束 Authentik SSO，在 Provider 的 Advanced flow settings 中将 Invalidation Flow 设为 `default-invalidation-flow`。默认的 `default-provider-invalidation-flow` 只结束 FF 对应的应用会话，不会结束 Authentik 全局会话。
8. 在群晖容器的环境变量中配置以下值。Issuer 必须原样使用 Authentik Provider 给出的地址；允许列表使用每位家人的已验证邮箱。

```dotenv
FF_HOST=0.0.0.0
LOG_LEVEL=INFO
FF_AUTH_ENABLED=true
FF_OIDC_ISSUER=https://<Authentik 域名>/application/o/<provider-slug>/
FF_OIDC_INTERNAL_BASE_URL=http://authentik-server:9000
FF_OIDC_CLIENT_ID=<Client ID>
FF_OIDC_CLIENT_SECRET=<Client Secret>
FF_OIDC_REDIRECT_URI=https://<FF 公网域名>/auth/callback
FF_OIDC_ALLOWED_USERS=family1@example.com,family2@example.com
FF_SESSION_SECRET=<至少 32 字节的随机值>
```

可用 `openssl rand -hex 32` 生成 `FF_SESSION_SECRET`。设置 `FF_OIDC_INTERNAL_BASE_URL` 后，FF 仅对 `auth.havvay.net` 的 OIDC 服务端请求使用这个内部 HTTP base URL，并附带正式的 `Host`、`X-Forwarded-Host` 和 `X-Forwarded-Proto: https`；Discovery 返回的 endpoint 数据和 ID Token Issuer 仍保留公网 HTTPS 地址，浏览器授权重定向也继续使用公网地址。Authentik 必须信任 FF 容器所在的来源网段，才能采用这些代理头；检查 `AUTHENTIK_LISTEN__TRUSTED_PROXY_CIDRS` 是否包含实际的 Docker 网络 CIDR，并尽量只信任确实受控的代理/容器网段。若 Discovery 提供 UserInfo endpoint，FF 会通过该端点校验 UserInfo 的 `sub` 与 ID Token 一致；会话仅保留显示姓名，不保存其他个人资料。未设置该变量时，OIDC 请求仍走 Issuer 公网地址。群晖反向代理将 FF 公网域名的 HTTPS 流量转发到容器的 `8765` 端口；不要把容器端口直接映射到公网，避免绕过认证的直连路径。`FF_HOST=0.0.0.0` 只用于容器内监听，外部访问仍应经过 HTTPS 反向代理。部署后从 iPhone Safari 打开 FF 域名，完成 Authentik 登录并注册/使用 Passkey。

FF 本地会话有效期为 12 小时；页面退出会清除 FF 会话并跳转到 Authentik OIDC end-session endpoint。若已按上文配置完整失效流程，Authentik SSO 也会结束。FF 保存 Authentik 提供的显示姓名，并仅在姓名唯一精确匹配时关联家庭成员档案；重名或未匹配时不会自动关联。Authentik 的登录方式、Passkey 注册和 SSO 时长由 Authentik 管理。不要将 Client Secret 或会话密钥提交到版本库。

管理员/只读权限保存在家庭成员档案中。成员可填写可选且唯一的登录邮箱；首次 OIDC 登录时优先按已验证邮箱关联，未填写邮箱时才按规范化后的姓名唯一匹配。FF 随后保存 OIDC `issuer + sub` 与成员 ID 的绑定；后续登录按稳定绑定读取成员当前权限，不再依赖姓名。重名或未匹配账号不会自动绑定。

启用 OIDC 后，FF 首次启动会把当时 `FF_OIDC_ALLOWED_USERS` 中的全部邮箱记录为初始管理员，并将能唯一匹配的成员档案设为管理员。尚无成员匹配的初始白名单账号会临时保留引导管理员权限，以便补全成员邮箱/关联；关联成功后，以成员档案的权限为准。之后新加入允许列表的邮箱默认只读，除非管理员预先将其匹配成员档案设为管理员。只读用户可以查看、搜索、聊天和导出，但不能修改保单/成员、导入备份或建立索引；UI 禁用编辑控件，服务端仍对写 API 做管理员校验。成员档案不再展示“本人/配偶/子女”关系标签；已有数据库字段保留以兼容旧数据。

## Agent 问答连接

聊天输入框按 Enter 发送，按 Shift+Enter 换行。“清空”会移除当前页面消息并开始新对话；正在处理的旧请求不会显示在新对话中，但不会因此停止服务端处理，也不会删除服务端历史或日志。

服务信任边界、请求委托、凭证配置、扩展登记和迁移说明见
[Agent Service Integration Design](../docs/design/agent-service-integration.md)。

Baoview 提供家庭成员和保单结构化 API。启用 OIDC 后，聊天通过注册服务端点 `/integrations/baoview/query` 调用 `agent-starter`；旧 `/ff/query` 保留为兼容入口。Baoview 只从已验证的服务端会话签发带有 issuer `baoview`、audience `agent-starter`、`baoview.read` scope 和 request ID 的短期委托，并用独立服务凭证认证。Agent 查询 Baoview 数据时使用 `FF_AGENT_TOKEN` 调用 `/api/internal/tools/...`，且每次调用都必须附带匹配的 request ID 和有效委托；仅有工具令牌的请求会被拒绝。其他 Agent 客户端必须先登记服务策略；未启用 OIDC 的本机 `/query` 一般对话不会伪造用户身份，也不能访问 Baoview 数据工具。直接调用内部工具的外部集成必须迁移为提供受信任 Baoview 会话签发的委托。两个服务都在 Mac 主机运行时，配置如下。

可在问题中写出保单名称或名称片段，查询单份保单及其已关联条款；如需指定被保险人，请在保单名称之外写出完整姓名，模型会按语义提取，不限分隔符格式。指定保单查询中若使用本人或亲属称谓，需改用被保险人姓名；其他成员查询仍使用已验证身份解析。后端核对姓名、保单记录和已知冲突；无法唯一确定时需在保单列表中核对。无关联且已索引的条款或检索不到证据时，不能确认保障和合同条件；名称、否定及多目标识别是保守启发式，记录匹配不能证明模型完全理解了用户意图。

在 `agent-starter/.env` 中设置 FF 地址和共享随机令牌：

```dotenv
FF_BASE_URL=http://127.0.0.1:8765
FF_AGENT_TOKEN=<Agent 到 FF 只读工具的随机令牌>
FF_AGENT_SERVICE_TOKEN=<FF 到 Agent 的另一随机令牌>
FF_AGENT_DELEGATION_SECRET=<双方共享的独立签名密钥>
```

先启动 `agent-starter`（Qdrant 和 API），再在 FF 项目的另一个终端启动 FF：

```sh
export AGENT_BASE_URL=http://127.0.0.1:8000
export FF_AGENT_TOKEN='<与 agent-starter 相同的只读工具令牌>'
export FF_AGENT_SERVICE_TOKEN='<与 agent-starter 相同的 FF 服务令牌>'
export FF_AGENT_DELEGATION_SECRET='<与 agent-starter 相同的委托签名密钥>'
python3 src/server.py
```

三项凭证都必须是不同的随机值，服务端令牌和签名密钥至少 32 字节；只由服务端读取，不要写入浏览器代码或提交到版本库。Baoview 查询需要启用 OIDC 并从有效的登录会话取得主体；浏览器请求体中的身份字段不会被采用。Agent 默认登记 `baoview` 和 `bookview`；未来集成在 Agent `AGENT_TRUSTED_SERVICES` JSON 配置中登记唯一 client ID、独立凭证环境变量、固定 audience、只读 `.read` scopes、delegation header/mode 和工具上下文后，可使用 `/integrations/{service_id}/query`，无需为服务身份另写路由。未登记 client、scope 或凭证混用都会失败关闭。若 `agent-starter` 在 Docker 容器内运行，容器中的 `127.0.0.1` 指向容器自身；需要配置容器网络和 Baoview 可访问地址。服务目前只绑定本机回环地址，不要为了容器互通直接暴露到公网。

保单与家庭成员数据保存在本机 `data/.ff-policies.sqlite3`；用“导出备份”下载 JSON 文件，也可用“导入备份”恢复。导入会替换当前列表，确认前请先备份现有档案。旧版浏览器本地存储中的保单只会在数据库为空时提示迁移。

可以先点“载入示例数据”体验列表和缴费提醒。示例均为虚构资料，会替换当前列表；应用会在替换前要求确认。

## 日期与金额

- 下一次缴费日按“首次缴费日 + 已缴期数 × 缴费间隔”计算，月末日期会按目标月份最后一天对齐。
- 新保单默认按合同生效/首次缴费日、缴费频率和当前日期估算已缴期数；初始期计为 1 期，后续只计入日期早于今天的期次，当天应缴期不计为已缴。这个估算不能证明保费实际到账，表单允许取消自动模式并按实际记录修正。
- 缴费总期数按缴费年限与频率估算。遇到宽限期、保费豁免、缴费日调整或保单批注等情形，应以保险公司账单和正式合同为准。
- 年度保费是仍在缴费保单的每期保费按频率折算之和，不是投资收益或保险价值。
- 收益率字段只是手工记录，不会推断真实 IRR，也不区分保证/非保证利益；请在备注和正式资料中核对。
- 现金价值目前只记录合同保证的现金价值，可按估值日期维护历史记录，并在保单详情及看板中查看按年末汇总的走势；看板从当前年度开始展示，保单详情保留完整年度历史，年度节点可展开保单与原估值日期。某年没有新记录时沿用此前最近记录；若该年末最新记录没有保底现金价值，则保持未知、不回填旧值，也不按 0 计入合计。当前界面不录入或展示退保价值、未来现金价值预期及分红演示；数据库中的旧字段和旧预期记录暂予保留，不会因界面简化而删除。

## 当前范围

- 已有：保单录入、编辑、删除、搜索筛选、详情查看、缴费日期计算、30 天内提醒、本机 SQLite 保存、JSON 导入/导出、本机 PDF 文字提取和候选字段填入、聊天面板与 Agent API 转发；年金险可记录领取频次及每次额度；现金价值支持保底现金价值历史记录。
- FF 提交和重试条款索引；Agent 知识库的索引、来源引用和端到端问答质量取决于 `agent-starter` 的配置与入库状态。
- 尚未有：系统通知、云同步或静态数据加密。远程访问可通过 Authentik OIDC 登录保护；登录默认关闭，群晖部署需按上文显式配置。
- “哪些适合留给孩子”目前通过家庭备注和受益人资料整理，不给出留保/退保建议。

## 隐私

保单数据库、条款提取文本、NAS 上的原始 PDF、SQLite 合同索引和导出的 JSON 文件**没有加密**。提取文本会发送给 Agent 和配置的 embedding 服务；聊天问题和检索到的条款片段也可能发送给 Agent 配置的模型服务商。上传前请确认相关服务的数据处理方式，妥善限制 NAS 卷、备份和导出文件的访问权限。