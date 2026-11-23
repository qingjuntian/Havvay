#!/usr/bin/env python3
"""Serve the local insurance app and extract PDF text with macOS PDFKit."""

import json
import hashlib
import os
import subprocess
import tempfile
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit, parse_qs
from urllib.request import Request, urlopen

from policy_store import (
    PolicyNotFoundError,
    PolicyValidationError,
    create_policy,
    delete_policy,
    family_summary,
    get_policy,
    list_policies,
    payment_schedule,
    replace_policies,
    upcoming_payments,
    update_policy,
)
from member_store import (
    MemberNotFoundError,
    MemberValidationError,
    age_summary,
    create_member,
    delete_member,
    get_member,
    list_members,
    member_insurance_summaries,
    update_member,
)
from rag_index import list_documents, search_index, upsert_document


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8765
MAX_PDF_BYTES = 20 * 1024 * 1024
ALLOWED_FILES = {"index.html", "app.js", "styles.css", "README.md"}
RAG_DATABASE = ROOT / "data" / ".ff-rag-index.sqlite3"
POLICY_DATABASE = ROOT / "data" / ".ff-policies.sqlite3"
AGENT_BASE_URL = os.environ.get("AGENT_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
FF_AGENT_TOKEN = os.environ.get("FF_AGENT_TOKEN", "")
MAX_JSON_BYTES = 512 * 1024


def build_pdf_extractor(directory: str) -> Path:
    executable = Path(directory) / "pdf_extract"
    subprocess.run(
        ["swiftc", str(ROOT / "pdf_extract.swift"), "-o", str(executable)],
        check=True,
    )
    return executable


class LocalAppHandler(BaseHTTPRequestHandler):
    extractor: Path

    def send_json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, max_bytes: int = MAX_JSON_BYTES) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise PolicyValidationError("无效的请求长度。") from error
        if length <= 0 or length > max_bytes:
            raise PolicyValidationError("JSON 请求为空或过大。")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise PolicyValidationError("无法读取 JSON 请求。") from error
        if not isinstance(value, dict):
            raise PolicyValidationError("请求必须是 JSON 对象。")
        return value

    def require_agent_token(self) -> bool:
        if not FF_AGENT_TOKEN or self.headers.get("Authorization") != f"Bearer {FF_AGENT_TOKEN}":
            self.send_json(401, {"error": "Agent 服务令牌无效。"})
            return False
        return True

    def do_GET(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path == "/health":
            self.send_json(200, {"ok": True, "pdfKit": True, "rag": True, "policies": True, "agent": bool(AGENT_BASE_URL)})
            return
        elif path == "/api/policies":
            query = parse_qs(urlsplit(self.path).query)
            self.send_json(200, {"policies": list_policies(POLICY_DATABASE, query=query.get("query", [""])[0])})
            return
        elif path == "/api/members":
            query = parse_qs(urlsplit(self.path).query)
            self.send_json(200, {"members": list_members(POLICY_DATABASE, query=query.get("query", [""])[0])})
            return
        elif path == "/api/members/age-summary":
            self.send_json(200, {"members": age_summary(POLICY_DATABASE)})
            return
        elif path == "/api/members/insurance-summary":
            self.send_json(200, {"members": member_insurance_summaries(POLICY_DATABASE)})
            return
        elif path.startswith("/api/members/"):
            member = get_member(POLICY_DATABASE, unquote(path.removeprefix("/api/members/")))
            if member is None:
                self.send_json(404, {"error": "家庭成员不存在。"})
                return
            self.send_json(200, {"member": member})
            return
        elif path == "/api/payments/upcoming":
            query = parse_qs(urlsplit(self.path).query)
            try:
                start = date.fromisoformat(query.get("from", [date.today().isoformat()])[0])
                end = date.fromisoformat(query.get("to", [""])[0])
                self.send_json(200, {"payments": upcoming_payments(POLICY_DATABASE, start, end)})
            except (ValueError, PolicyValidationError) as error:
                self.send_json(400, {"error": str(error)})
            return
        elif path == "/rag-documents":
            self.send_json(200, {"documents": list_documents(RAG_DATABASE)})
            return
        else:
            name = path.lstrip("/")
        if name not in ALLOWED_FILES:
            self.send_error(404)
            return
        body = (ROOT / name).read_bytes()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".md": "text/plain; charset=utf-8",
        }.get(Path(name).suffix, "application/octet-stream")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/rag-search":
            self.search_contracts()
            return
        if path == "/api/policies":
            self.policy_action("create")
            return
        if path == "/api/policies/import":
            self.policy_action("import")
            return
        if path == "/api/members":
            self.member_action("create")
            return
        if path == "/api/chat":
            self.chat()
            return
        if path.startswith("/api/internal/tools/"):
            self.internal_tool(path.removeprefix("/api/internal/tools/"))
            return
        if path not in ("/extract-pdf", "/index-pdf"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "无效的文件长度。"})
            return
        if length <= 0 or length > MAX_PDF_BYTES:
            self.send_json(413, {"error": "PDF 文件为空或超过 20 MB。"})
            return
        pdf_data = self.rfile.read(length)
        if not pdf_data.startswith(b"%PDF-"):
            self.send_json(415, {"error": "文件内容不是有效的 PDF。"})
            return

        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="ff-contract-", suffix=".pdf", delete=False) as pdf_file:
                temp_path = pdf_file.name
                pdf_file.write(pdf_data)
            result = subprocess.run(
                [str(self.extractor), temp_path],
                check=True,
                capture_output=True,
                text=True,
                timeout=180,
            )
            extracted = json.loads(result.stdout)
            text = extracted.get("text", "")
            if len(text) > 2_000_000:
                text = text[:2_000_000]
            if path == "/index-pdf":
                filename = self.headers.get("X-Contract-Filename", "").strip()
                filename = unquote(filename)
                if not filename or Path(filename).name != filename or filename in (".", ".."):
                    self.send_json(400, {"error": "合同文件名无效。"})
                    return
                pages = extracted.get("pages", [])
                if not any(str(page).strip() for page in pages):
                    self.send_json(422, {"error": "PDF 中没有可检索的文字，无法建立索引。"})
                    return
                chunk_count = upsert_document(
                    RAG_DATABASE,
                    filename,
                    hashlib.sha256(pdf_data).hexdigest(),
                    pages,
                )
                self.send_json(200, {
                    "filename": filename,
                    "pageCount": extracted.get("pageCount", len(pages)),
                    "chunkCount": chunk_count,
                })
                return
            self.send_json(200, {"pageCount": extracted.get("pageCount", 0), "text": text})
        except subprocess.TimeoutExpired:
            self.send_json(504, {"error": "PDF 解析或本机 OCR 超时，请尝试较小或较短的文件。"})
        except subprocess.CalledProcessError as error:
            message = error.stderr.decode("utf-8", errors="replace").strip() if isinstance(error.stderr, bytes) else (error.stderr or "").strip()
            self.send_json(422, {"error": message or "无法读取这个 PDF。"})
        except (json.JSONDecodeError, OSError):
            self.send_json(500, {"error": "本机 PDF 解析失败，请重试。"})
        finally:
            if temp_path:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass

    def search_contracts(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 16_384:
                self.send_json(400, {"error": "检索请求无效。"})
                return
            request = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self.send_json(400, {"error": "无法读取检索请求。"})
            return
        query = str(request.get("query", "")).strip()
        filename = request.get("filename")
        if not query or len(query) > 500:
            self.send_json(400, {"error": "请输入不超过 500 字的检索内容。"})
            return
        if filename is not None and not isinstance(filename, str):
            self.send_json(400, {"error": "合同筛选条件无效。"})
            return
        results = search_index(RAG_DATABASE, query, filename=filename, limit=8)
        self.send_json(200, {"results": results})

    def log_message(self, format_string: str, *args) -> None:
        print("[%s] %s" % (self.log_date_time_string(), format_string % args), flush=True)

    def do_PUT(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/api/members/"):
            self.member_action("update", path.removeprefix("/api/members/"))
            return
        prefix = "/api/policies/"
        if not path.startswith(prefix):
            self.send_error(404)
            return
        self.policy_action("update", path.removeprefix(prefix))

    def do_DELETE(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/api/members/"):
            member_id = path.removeprefix("/api/members/")
            if delete_member(POLICY_DATABASE, member_id):
                self.send_json(200, {"deleted": True, "id": member_id})
            else:
                self.send_json(404, {"error": "家庭成员不存在。"})
            return
        prefix = "/api/policies/"
        if not path.startswith(prefix):
            self.send_error(404)
            return
        policy_id = path.removeprefix(prefix)
        if delete_policy(POLICY_DATABASE, policy_id):
            self.send_json(200, {"deleted": True, "id": policy_id})
        else:
            self.send_json(404, {"error": "保单不存在。"})

    def policy_action(self, action: str, policy_id: str | None = None) -> None:
        try:
            body = self.read_json()
            if action == "create":
                self.send_json(201, {"policy": create_policy(POLICY_DATABASE, body.get("policy", body))})
            elif action == "update":
                self.send_json(200, {"policy": update_policy(POLICY_DATABASE, policy_id or "", body.get("policy", body))})
            elif action == "import":
                policies = replace_policies(POLICY_DATABASE, body.get("policies"))
                self.send_json(200, {"policies": policies, "count": len(policies)})
        except PolicyNotFoundError:
            self.send_json(404, {"error": "保单不存在。"})
        except PolicyValidationError as error:
            self.send_json(400, {"error": str(error)})

    def member_action(self, action: str, member_id: str | None = None) -> None:
        try:
            body = self.read_json()
            value = body.get("member", body)
            if action == "create":
                self.send_json(201, {"member": create_member(POLICY_DATABASE, value)})
            elif action == "update":
                self.send_json(200, {"member": update_member(POLICY_DATABASE, member_id or "", value)})
        except MemberNotFoundError:
            self.send_json(404, {"error": "家庭成员不存在。"})
        except MemberValidationError as error:
            self.send_json(400, {"error": str(error)})

    def internal_tool(self, tool_name: str) -> None:
        if not self.require_agent_token():
            return
        try:
            body = self.read_json()
            if tool_name == "query_policies":
                result = {"policies": list_policies(POLICY_DATABASE, query=str(body.get("query", "")), limit=int(body.get("limit", 50)))}
            elif tool_name == "get_policy":
                policy = get_policy(POLICY_DATABASE, str(body.get("policyId", "")))
                if policy is None:
                    self.send_json(404, {"error": "保单不存在。"})
                    return
                result = {"policy": policy}
            elif tool_name == "get_payment_schedule":
                policy = get_policy(POLICY_DATABASE, str(body.get("policyId", "")))
                if policy is None:
                    self.send_json(404, {"error": "保单不存在。"})
                    return
                result = {"schedule": payment_schedule(policy)}
            elif tool_name == "get_upcoming_payments":
                start = date.fromisoformat(str(body.get("from", date.today().isoformat())))
                end = date.fromisoformat(str(body["to"]))
                result = {"payments": upcoming_payments(POLICY_DATABASE, start, end)}
            elif tool_name == "get_family_summary":
                result = {"summary": family_summary(POLICY_DATABASE)}
            elif tool_name == "get_family_members":
                result = {"members": age_summary(POLICY_DATABASE)}
            elif tool_name == "get_member_insurance_summary":
                member_id = str(body.get("memberId", ""))
                summaries = member_insurance_summaries(POLICY_DATABASE)
                member = next((item for item in summaries if item["id"] == member_id), None)
                if member is None:
                    self.send_json(404, {"error": "家庭成员不存在。"})
                    return
                result = {"member": member}
            else:
                self.send_json(404, {"error": "未知的工具。"})
                return
            self.send_json(200, {"sourceType": "structured_policy", **result})
        except (KeyError, ValueError, TypeError, PolicyValidationError) as error:
            self.send_json(400, {"error": str(error)})

    def chat(self) -> None:
        try:
            body = self.read_json()
            message = str(body.get("message", "")).strip()
            session_id = str(body.get("sessionId", "default")).strip() or "default"
            if not message or len(message) > 4000:
                self.send_json(400, {"error": "消息必须为 1 到 4000 字。"})
                return
            payload = json.dumps({"prompt": message, "session_id": session_id}, ensure_ascii=False).encode("utf-8")
            request = Request(
                f"{AGENT_BASE_URL}/query",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request, timeout=90) as response:
                result = json.load(response)
            self.send_json(200, {"message": result.get("response", ""), "sessionId": result.get("session_id", session_id), "usage": result.get("usage", {})})
        except PolicyValidationError as error:
            self.send_json(400, {"error": str(error)})
        except HTTPError as error:
            self.send_json(502, {"error": "Agent 请求失败。", "status": error.code})
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            self.send_json(502, {"error": "暂时无法连接 Agent 服务。"})

def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ff-pdfkit-") as temp_dir:
        LocalAppHandler.extractor = build_pdf_extractor(temp_dir)
        server = ThreadingHTTPServer((HOST, PORT), LocalAppHandler)
        print("家账已启动: http://%s:%s" % (HOST, PORT), flush=True)
        print("PDF 文件仅由本机 PDFKit 读取；按 Ctrl+C 停止。", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n家账服务已停止。", flush=True)
        finally:
            server.server_close()


if __name__ == "__main__":
    main()