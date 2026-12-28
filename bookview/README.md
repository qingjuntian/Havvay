# 书无忧（Bookview）

系统边界和 Agent 调用流程见 [架构设计](DESIGN.md)；跨服务凭证与委托契约见 [Agent 集成设计](../docs/design/agent-service-integration.md)。

书无忧是由 Authentik 保护的家庭书架。每本书只记录书名、作者姓名、封面、分类、少于 200 字的内容简介，以及可选的豆瓣读书链接。分类支持多选和自定义；删除分类时可指定现存分类接替，关联书籍会同步调整。书架卡片最多显示两个分类。批量导入提示词会动态列出当前分类，DeepSeek 只能从中选择，不合适时留空。

## 阅读故事

家人可以按实际日期追加四类故事：买书故事、开始阅读、阅读完毕，以及读书心得感悟。每条故事会显示记录成员和发生日期；书籍详情页先显示五条，更多故事可展开查看。

故事支持点赞和评论，评论可以继续被回复或点赞；评论与故事遵循相同的可见范围。分享一条家庭成员可见的故事，或有人点赞、评论当前用户的故事/评论时，会向对应家庭成员发送站内消息。账户名旁的信封显示未读消息；关闭消息对话框后，已展示的消息会从数据库删除。可接收消息的家庭成员来自 `BOOKVIEW_OIDC_ALLOWED_USERS`。

账户菜单中的“年度统计”按成员显示读完书目、发表故事、送出点赞、评论他人故事、获赞故事（去重）和获评论故事；仅统计当前成员可见的故事，作者自己的私密故事只计入作者本人数据。读书数按完成日期统计且同一本书计一次，故事及互动按记录时间统计。送出点赞包含故事赞与评论赞；获赞故事只计收到他人点赞的不同故事，因此两项数量不必相等。点赞统计依据仍保留的赞记录，取消赞不会保留历史。主界面藏书总数旁的统计图标可打开藏书统计，查看分类分布、故事记录最多的书和读者人数最多的书，各排行最多显示五本；一本书有多个分类时会分别计入各分类。读者排行按读过相关书籍的不同成员人数统计。

## 访客与共享范围

家庭成员仍通过 Authentik 登录。打开 `https://bookview.havvay.net?guest=true` 可直接进入访客模式，不经过 Authentik；访客只能查看标记为“访客和家庭成员可见”的书籍与故事，不能录入、编辑、导入、上传封面或记录阅读故事。访客故事还必须关联同样允许访客查看的书籍。

书籍共享范围为“家庭成员”或“访客和家庭成员”，新书默认允许访客查看；DeepSeek 提示词也会要求该共享级别，API 在导入未提供级别时仍会默认设为访客可见。故事范围为“仅作者”“家庭成员”或“访客和家庭成员”，新故事默认仅作者可见。家庭成员可修改共享范围；家庭成员可见家庭级和访客级故事，作者也可查看自己的私密故事。已有数据库升级时，旧书迁移为访客可见、旧故事迁移为家庭可见。

## 批量导入和封面

打开 **录入书籍 → 批量导入**，将 [`BOOK_IMPORT_PROMPT.md`](BOOK_IMPORT_PROMPT.md) 和书籍照片交给支持看图、联网搜索的 DeepSeek，再把返回的 JSON 粘贴到书无忧。预览会校验字段并提示重复书目；只有确认导入后，服务端才尝试下载封面。

导入时可提供已核实的 ISBN-13；设置 `BOOKVIEW_TANSHU_API_KEY` 后，书无忧会在确认导入时调用探数 ISBN API 查询封面并下载到本地（探数返回的图片链接有效期为 30 天）。只有探数返回书名与导入书名在 Unicode NFKC 规范化、忽略大小写、空白和标点后完全一致，才会下载探数封面；标题缺失或不一致时书目及其他元数据仍会导入，但跳过探数封面。探数返回的图片地址只允许来自 `static.tanshuapi.com/isbn/` 或 ShowAPI 图片主机 `static1.showapi.com/app2/isbn/`；HTTP 地址会升级为 HTTPS，其他主机或路径会被拒绝。封面下载限制 5 MiB，并以图片签名判定 PNG、JPEG、GIF 或 WebP 格式；响应的 Content-Type 不一致时仍按文件签名保存和提供正确 MIME，非图片数据仍会拒绝。下载来源和重定向均会校验。ISBN 仅用于本次导入查询，不会保存到书目数据库；预览阶段不会调用 ISBN API。

## 数据库

新目录使用 SQLite 文件 `./data/bookview-v2.sqlite3`（容器内为 `/app/data/bookview-v2.sqlite3`）。当前 schema 会原位迁移此前的 Bookview schema 1/2/3 数据及封面引用，并把旧的购买心情与待解决问题合并为买书故事；更早的旧 `bookview.sqlite3` 保持不变，不会自动导入。生产部署可查看 [`DEPLOYMENT.md`](DEPLOYMENT.md)。

## 日志

服务通过标准库 `logging` 输出单行 JSON 日志到 stdout，包含服务名、环境、事件和 UTC 时间。每个 HTTP 响应带有 `X-Request-ID`，并接受有效 UUID 请求头用于关联；常规 HTTP 请求日志记录 URL 路径（不含查询参数）、状态码和耗时。**Agent 查询开始事件目前会在所有环境记录用户问题**；development 环境还会记录回答预览，因此这些日志可能包含敏感内容，应限制访问和保留期限。书目和故事操作日志不记录标题、故事/评论正文；异常堆栈会保留调用位置，但不包含异常消息。`/health` 的常规探测不写请求日志。

使用 `LOG_LEVEL` 配置日志级别（`DEBUG`、`INFO`、`WARNING`、`ERROR` 或 `CRITICAL`）；兼容旧变量 `BOOKVIEW_LOG_LEVEL`。生产默认 `INFO`。集中采集由 NAS 上的日志采集器负责读取容器 stdout。

## 本地运行

需要 Python 3.11 或更新版本：

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
cp .env.example .env
```

配置 `.env` 中独立的 Bookview Authentik OIDC 客户端后运行：

```sh
set -a
. ./.env
set +a
uvicorn src.main:app --host 127.0.0.1 --port 8766 --no-access-log
```

书架地址为 `http://127.0.0.1:8766/`；本地 API 文档默认为
`http://127.0.0.1:8766/docs`。

## Authentik

使用现有 Authentik 实例，为 Bookview 配置独立的 OIDC Application/Provider 和客户端密钥；OIDC redirect URI 为：

```text
https://<Bookview 域名>/auth/callback
```

`BOOKVIEW_OIDC_ISSUER` 必须填写 Authentik Provider 的准确 issuer。允许登录的邮箱由 `BOOKVIEW_OIDC_ALLOWED_USERS` 限制。若容器不能访问 Authentik 公网端点，可在共享 Docker 网络中配置 `BOOKVIEW_OIDC_INTERNAL_BASE_URL`；相关路由仅用于服务端 OIDC 请求，不改变浏览器登录地址。

## Agent API

聊天输入框按 Enter 发送，按 Shift+Enter 换行。

代码已接入现有 Havvay Agent Service，完成服务端凭据配置后可提供经过 Bookview 登录会话授权的只读自然语言查询：书目搜索、分类/主题分析、当前成员自己的阅读记录分析，以及按可见书架和个人阅读分类排序的推荐。访客只会检索访客可见书目，且没有个人阅读记录。

```text
POST /api/agent/query
{"prompt":"推荐几本适合喜欢科幻的书"}
```

浏览器请求使用已验证的 Bookview session 或显式访客 session；不接受用户 ID 参数或请求头。Bookview 会签发 60 秒有效、绑定当前 Request ID 和固定只读 scope 的 HMAC principal capability。Agent 只可调用固定 allowlist 的 Bookview GET API；Bookview 仍负责书目/故事可见性检查。Agent 请求不写入通用会话记忆或 Qdrant，也不修改 Bookview 数据。返回的书籍来源由 Bookview 再次按当前用户可见性校验。

Bookview 与 Agent Service 使用不同的服务凭证：`BOOKVIEW_AGENT_SERVICE_TOKEN` 用于 Bookview → Agent；`BOOKVIEW_AGENT_TOKEN` 用于 Agent → Bookview；`BOOKVIEW_AGENT_DELEGATION_SECRET` 是 Bookview 专用签名密钥。两端服务凭证须在对应服务的 `.env` 中分别配置为匹配值，签名密钥至少 32 字节。设置 `BOOKVIEW_AGENT_SERVICE_URL` 为现有 Agent Service 的 HTTP(S) 服务根地址；Agent 端设置 `BOOKVIEW_BASE_URL` 为 Bookview 服务根地址。自然语言查询不使用向量检索或 Qdrant。

## 本地视觉预览

`demo_server.py` 仅绑定 `127.0.0.1:8767`，会绕过 Authentik，不能部署或暴露到公网：

```sh
BOOKVIEW_DATABASE_PATH=data/demo-v2.sqlite3 .venv/bin/python import_demo_book.py
.venv/bin/python demo_server.py
```

## 测试

```sh
python -m pytest -q
```
