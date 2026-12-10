# 书无忧（Bookview）

书无忧是由 Authentik 保护的家庭书架。每本书只记录书名、作者姓名、封面、分类、少于 200 字的内容简介，以及可选的豆瓣读书链接。分类支持多选和自定义；界面保留“护眼”和“台灯”主题。

## 阅读足迹

家人可以按实际日期追加三类足迹：买到这本书时的心情和想解决的问题、开始阅读的日期，以及读书心得感悟。足迹会显示记录成员和发生日期。

## 批量导入和封面

打开 **录入书籍 → 批量导入**，将 [`BOOK_IMPORT_PROMPT.md`](BOOK_IMPORT_PROMPT.md) 和书籍照片交给支持看图、联网搜索的 DeepSeek，再把返回的 JSON 粘贴到书无忧。预览会校验字段并提示重复书目；只有确认导入后，服务端才尝试下载封面。

导入时可提供已核实的 ISBN-13；设置 `BOOKVIEW_TANSHU_API_KEY` 后，书无忧会在确认导入时调用探数 ISBN API 查询封面并下载到本地（探数返回的图片链接有效期为 30 天）。只有探数返回书名与导入书名在 Unicode NFKC 规范化、忽略大小写、空白和标点后完全一致，才会下载探数封面；标题缺失或不一致时书目及其他元数据仍会导入，但跳过探数封面。探数返回的图片地址只允许来自 `static.tanshuapi.com/isbn/` 或 ShowAPI 图片主机 `static1.showapi.com/app2/isbn/`；HTTP 地址会升级为 HTTPS，其他主机或路径会被拒绝。封面下载限制 5 MiB，并以图片签名判定 PNG、JPEG、GIF 或 WebP 格式；响应的 Content-Type 不一致时仍按文件签名保存和提供正确 MIME，非图片数据仍会拒绝。下载来源和重定向均会校验。ISBN 仅用于本次导入查询，不会保存到书目数据库；预览阶段不会调用 ISBN API。

## 数据库

新目录使用 SQLite 文件 `./data/bookview-v2.sqlite3`（容器内为 `/app/data/bookview-v2.sqlite3`）。新版从空目录启动，不会迁移旧 schema；旧的 `bookview.sqlite3` 保持不变。生产部署可查看 [`DEPLOYMENT.md`](DEPLOYMENT.md)。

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
uvicorn src.main:app --host 127.0.0.1 --port 8766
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

当前为家庭书架提供只读检索接口：

```text
GET /api/internal/catalog/search?query=...
Authorization: Bearer <BOOKVIEW_AGENT_TOKEN>
```

自然语言 Agent 集成和向量检索尚未接入。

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
