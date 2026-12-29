#!/usr/bin/env python3
"""Serve the local insurance app and extract PDF text with macOS PDFKit."""

import json
import hashlib
import base64
import hmac
import logging
import os
import re
import secrets
import subprocess
import sqlite3
import sys
import tempfile
import time
import unicodedata
import uuid
from http.cookies import SimpleCookie
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit, parse_qs
from urllib.request import Request, urlopen

from baoview_logging import (
    configure_logging,
    content_fields,
    event,
    request_id,
    safe_policy_id,
)
from delegation import issue_delegation, principal_reference, verify_delegation
from cash_value_store import (
    CashValueNotFoundError,
    CashValueValidationError,
    create_cash_value_record,
    get_cash_value_timeline,
    import_cash_value_records,
    initialize_cash_value_store,
    list_cash_value_records,
    update_cash_value_record,
)
from auth_store import (
    ensure_auth_user,
    initialize_member_roles,
    resolve_member_identity,
)
from policy_store import (
    PolicyNotFoundError,
    PolicyValidationError,
    create_policy,
    delete_policy,
    family_summary,
    find_named_policies,
    get_policy,
    list_policies,
    list_policy_insured_names,
    mentions_policy_name,
    payment_schedule,
    replace_policies,
    upcoming_payments,
    update_policy,
)
from member_store import (
    LastAdminMemberError,
    MemberNotFoundError,
    MemberValidationError,
    age_summary,
    create_member,
    delete_member,
    get_member,
    list_member_names,
    list_members,
    member_insurance_summaries,
    query_member_policies,
    update_member,
)
from document_store import (
    create_document,
    document_path,
    get_document,
    list_documents as list_policy_documents,
    set_policy_documents,
    set_extraction_result,
    set_index_status,
)
from rag_index import list_documents, search_index, upsert_document


ROOT = Path(__file__).resolve().parent.parent
ENVIRONMENT = os.environ.get(
    "FF_ENVIRONMENT", os.environ.get("ENV", "development")
).strip().lower()
HOST = os.environ.get("FF_HOST", "127.0.0.1")
PORT = 8765
MAX_PDF_BYTES = 20 * 1024 * 1024
ALLOWED_FILES = {"index.html", "app.js", "styles.css", "favicon.svg", "README.md"}
RAG_DATABASE = ROOT / "data" / ".ff-rag-index.sqlite3"
POLICY_DATABASE = ROOT / "data" / ".ff-policies.sqlite3"
DOCUMENT_DIRECTORY = ROOT / "data" / "policy-documents"
AGENT_BASE_URL = os.environ.get("AGENT_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
FF_AGENT_TOKEN = os.environ.get("FF_AGENT_TOKEN", "")
FF_AGENT_SERVICE_TOKEN = os.environ.get("FF_AGENT_SERVICE_TOKEN", "")
FF_AGENT_DELEGATION_SECRET = os.environ.get("FF_AGENT_DELEGATION_SECRET", "")
MAX_JSON_BYTES = 512 * 1024
AUTH_ENABLED = os.environ.get("FF_AUTH_ENABLED", "false").lower() == "true"
OIDC_ISSUER = os.environ.get("FF_OIDC_ISSUER", "").strip()
OIDC_CLIENT_ID = os.environ.get("FF_OIDC_CLIENT_ID", "")
OIDC_CLIENT_SECRET = os.environ.get("FF_OIDC_CLIENT_SECRET", "")
OIDC_REDIRECT_URI = os.environ.get("FF_OIDC_REDIRECT_URI", "")
OIDC_INTERNAL_BASE_URL = os.environ.get("FF_OIDC_INTERNAL_BASE_URL", "").strip().rstrip("/")
SESSION_SECRET = os.environ.get("FF_SESSION_SECRET", "")
ALLOWED_USERS = {
    email.strip().lower()
    for email in os.environ.get("FF_OIDC_ALLOWED_USERS", "").split(",")
    if email.strip()
}
SESSION_MAX_AGE = 12 * 60 * 60
AUTH_FLOW_COOKIE_NAMES = ("ff_oidc_state", "ff_oidc_nonce", "ff_oidc_verifier")
OIDC_INTERNAL_ALLOWED_HOST = "auth.havvay.net"


class OIDCValidationError(ValueError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def validate_auth_config(host: str = HOST) -> None:
    if not AUTH_ENABLED:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise RuntimeError("非本机监听必须启用 Authentik OIDC 认证。")
        return
    if not all((OIDC_ISSUER, OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_REDIRECT_URI)):
        raise RuntimeError("启用认证时必须设置完整的 Authentik OIDC 配置。")
    if not ALLOWED_USERS:
        raise RuntimeError("FF_OIDC_ALLOWED_USERS 不能为空，请配置允许访问的邮箱。")
    if len(SESSION_SECRET.encode("utf-8")) < 32:
        raise RuntimeError("FF_SESSION_SECRET 至少需要 32 字节。")
    if urlsplit(OIDC_ISSUER).scheme != "https" or urlsplit(OIDC_REDIRECT_URI).scheme != "https":
        raise RuntimeError("Authentik issuer 和应用回调地址必须使用 HTTPS。")
    if OIDC_INTERNAL_BASE_URL:
        internal_url = urlsplit(OIDC_INTERNAL_BASE_URL)
        if (
            internal_url.scheme != "http"
            or not internal_url.hostname
            or internal_url.username
            or internal_url.password
            or internal_url.path not in ("", "/")
            or internal_url.query
            or internal_url.fragment
        ):
            raise RuntimeError("FF_OIDC_INTERNAL_BASE_URL 必须是无路径的内部 HTTP base URL。")


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def create_session(user: dict) -> str:
    email = user["email"].lower()
    payload = _b64url(json.dumps({
        "sub": user["sub"],
        "email": email,
        "name": _display_name(user.get("name"), email),
        "exp": int(time.time()) + SESSION_MAX_AGE,
    }, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(SESSION_SECRET.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest()
    return f"{payload}.{_b64url(signature)}"


def _display_name(*values: object) -> str:
    for value in values:
        if isinstance(value, str):
            name = " ".join(value.split())
            if name:
                return name[:120]
    return ""


def _normalized_name(value: object) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _match_family_member(name: str) -> dict:
    normalized_name = _normalized_name(name)
    matches = [
        member for member in list_members(POLICY_DATABASE)
        if _normalized_name(member.get("name")) == normalized_name and normalized_name
    ]
    if len(matches) == 1:
        member = matches[0]
        return {
            "status": "matched",
            "member": {"id": member["id"], "name": member["name"]},
        }
    return {"status": "ambiguous" if matches else "unmatched", "member": None}


def _oidc_request_url(url: str) -> tuple[str, str]:
    if not OIDC_INTERNAL_BASE_URL:
        return url, "issuer"

    parsed = urlsplit(url)
    issuer_host = (urlsplit(OIDC_ISSUER).hostname or "").lower()
    endpoint_host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or issuer_host != OIDC_INTERNAL_ALLOWED_HOST
        or endpoint_host != OIDC_INTERNAL_ALLOWED_HOST
    ):
        return url, "issuer"

    internal = urlsplit(OIDC_INTERNAL_BASE_URL)
    path = f"{internal.path.rstrip('/')}{parsed.path}"
    return urlunsplit((internal.scheme, internal.netloc, path, parsed.query, parsed.fragment)), "internal"


def _oidc_http_request(
    url: str,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    method: str | None = None,
) -> tuple[Request, str]:
    request_url, route = _oidc_request_url(url)
    request_headers = dict(headers or {})
    if route == "internal":
        request_headers.update({
            "Host": OIDC_INTERNAL_ALLOWED_HOST,
            "X-Forwarded-Host": OIDC_INTERNAL_ALLOWED_HOST,
            "X-Forwarded-Proto": "https",
        })
    return Request(request_url, data=data, headers=request_headers, method=method), route


def _log_oidc_request(operation: str, route: str) -> None:
    event(logging.DEBUG, "auth.oidc.request", "OIDC request", operation=operation, route=route)


def _oidc_metadata() -> dict:
    discovery_url = f"{OIDC_ISSUER.rstrip('/')}/.well-known/openid-configuration"
    request, route = _oidc_http_request(discovery_url)
    _log_oidc_request("discovery", route)
    response = urlopen(request, timeout=10)
    with response:
        metadata = json.load(response)
    if metadata.get("issuer") != OIDC_ISSUER:
        raise ValueError("OIDC issuer 与配置不匹配。")
    issuer_host = urlsplit(OIDC_ISSUER).netloc
    endpoint_keys = (
        "authorization_endpoint", "token_endpoint", "jwks_uri",
        "userinfo_endpoint", "end_session_endpoint",
    )
    for key in endpoint_keys:
        if key not in metadata and key in ("userinfo_endpoint", "end_session_endpoint"):
            continue
        endpoint = urlsplit(metadata.get(key, ""))
        if endpoint.scheme != "https" or endpoint.netloc != issuer_host:
            raise ValueError("OIDC discovery 包含无效端点。")
    return metadata


def _verify_id_token(token: str, nonce: str, metadata: dict) -> dict:
    from authlib.jose import JsonWebKey, JsonWebToken

    request, route = _oidc_http_request(metadata["jwks_uri"])
    _log_oidc_request("jwks", route)
    response = urlopen(request, timeout=10)
    with response:
        key_set = JsonWebKey.import_key_set(json.load(response))
    claims = JsonWebToken(["RS256", "ES256"]).decode(
        token,
        key_set,
        claims_options={
            "iss": {"essential": True, "value": OIDC_ISSUER},
            "aud": {"essential": True, "value": OIDC_CLIENT_ID},
            "nonce": {"essential": True, "value": nonce},
        },
    )
    claims.validate(leeway=60)
    if str(claims.get("email_verified", "")).lower() != "true":
        raise OIDCValidationError("email_unverified", "Authentik 未提供已验证邮箱。")
    email = str(claims.get("email", "")).strip().lower()
    if not email or email not in ALLOWED_USERS:
        raise OIDCValidationError("email_not_allowed", "该邮箱未获准访问 FF。")
    subject = str(claims.get("sub", ""))
    if not subject:
        raise OIDCValidationError("id_token_subject_missing", "ID Token 缺少 subject。")
    return {
        "sub": subject,
        "email": email,
        "name": _display_name(claims.get("name"), claims.get("preferred_username"), email),
    }


def _fetch_userinfo(access_token: str, metadata: dict) -> dict | None:
    endpoint = metadata.get("userinfo_endpoint")
    if not endpoint:
        return None
    if not access_token:
        raise ValueError("OIDC Token 响应缺少 UserInfo 所需的 access token。")

    request, route = _oidc_http_request(
        endpoint,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
    )
    _log_oidc_request("userinfo", route)
    with urlopen(request, timeout=10) as response:
        userinfo = json.load(response)
    if not isinstance(userinfo, dict) or not userinfo.get("sub"):
        raise OIDCValidationError("userinfo_subject_missing", "Authentik UserInfo 响应缺少 subject。")
    return userinfo


def build_pdf_extractor(directory: str) -> list[str]:
    if sys.platform != "darwin":
        return [sys.executable, str(ROOT / "src" / "pdf_extract_linux.py")]

    executable = Path(directory) / "pdf_extract"
    subprocess.run(
        ["swiftc", str(ROOT / "pdf_extract.swift"), "-o", str(executable)],
        check=True,
    )
    return [str(executable)]


def extract_term_metadata(text: str, filename: str = "") -> dict[str, str]:
    labels = {
        "productName": ("保险产品名称", "产品名称", "险种名称", "Product Name"),
        "company": ("承保公司", "保险公司", "Insurance Company", "Insurer"),
        "filingNumber": ("条款编号", "条款备案号", "备案编号"),
    }
    all_labels = sorted(
        (label for candidates in labels.values() for label in candidates),
        key=len,
        reverse=True,
    )
    next_label = "|".join(re.escape(label) for label in all_labels)
    metadata = {}
    for field, candidates in labels.items():
        alternatives = "|".join(re.escape(label) for label in sorted(candidates, key=len, reverse=True))
        pattern = re.compile(
            rf"(?:^|[\r\n]|\s)(?:{alternatives})\s*[：:]\s*"
            rf"(.+?)(?=\s+(?:{next_label})\s*[：:]|\r?\n|$)",
            re.IGNORECASE,
        )
        match = pattern.search(text)
        metadata[field] = match.group(1).strip(" \t,，;；。")[:160] if match else ""
    metadata["productNameSource"] = "contract_text" if metadata["productName"] else ""
    if not metadata["productName"] and filename:
        metadata["productName"] = Path(filename).stem[:160]
        metadata["productNameSource"] = "filename"
    if not metadata["company"]:
        company_pattern = re.compile(
            r"([\u4e00-\u9fffA-Za-z0-9·（）()]{2,40}?"
            r"(?:人寿保险股份有限公司|人寿保险有限公司|保险股份有限公司|"
            r"保险有限公司|财产保险有限公司|保险公司))"
        )
        match = company_pattern.search(text[:12_000])
        if match:
            metadata["company"] = match.group(1).strip()
            metadata["companySource"] = "contract_text"
    else:
        metadata["companySource"] = "contract_text"
    metadata.setdefault("companySource", "")
    return metadata


def _related_member_candidates(principal, members, relationship):
    if principal.get("relationship") == "本人":
        return [
            member for member in members
            if member.get("id") != principal["id"]
            and member.get("relationship") == relationship
        ]
    if principal.get("relationship") == "配偶" and relationship == "配偶":
        return [
            member for member in members
            if member.get("id") != principal["id"]
            and (member.get("relationship") == "本人" or member.get("isPrimary"))
        ]
    return []


def _mentions_other_member(query, members, target_name):
    target_spans = [
        (match.start(), match.end())
        for match in re.finditer(re.escape(target_name), query)
    ]
    return any(
        not any(start <= match.start() and match.end() <= end
                for start, end in target_spans)
        for member in members if member["name"] != target_name
        for match in re.finditer(re.escape(member["name"]), query)
    )


def _mentioned_full_names(query, names):
    matches = sorted([
        (match.start(), match.end(), name)
        for name in set(names) if name
        for match in re.finditer(re.escape(name), query, re.IGNORECASE)
    ], key=lambda match: (match[0], -match[1]))
    mentioned = set()
    furthest_end = -1
    for _, end, name in matches:
        if end > furthest_end:
            mentioned.add(name.casefold())
            furthest_end = end
    return mentioned


def _has_negated_named_target(query, targets):
    negation = r"(?:不是|并非|不查|不看|不要查|不要看|别查|别看|排除|除了)"
    qualifier = r"\s*(?:被保险人(?:是|为)?\s*)?"
    return any(
        re.search(negation + qualifier + re.escape(target), query)
        for target in targets if target
    )


def _has_named_policy_identity_reference(query, policy_name, remaining, insured):
    relationship_or_self = re.search(
        r"我(?:的)?(?:老婆|妻子|老公|丈夫|配偶|爱人|先生|孩子|小孩|儿子|女儿|子女|父母|爸爸|父亲|妈妈|母亲|爸|妈)"
        r"|老婆|妻子|老公|丈夫|配偶|爱人|孩子|小孩|儿子|女儿|子女|父母|爸爸|父亲|妈妈|母亲"
        r"|我(?:本人|自己|和|与|有|有哪些|有什么|哪份|名下|"
        r"(?:的)?(?:保单|保险|年度保费|年保费|保费汇总|险种)|生病|需要护理|需要住院)"
        r"|(?:和|与)我(?:自己|本人|生病|需要)|本人|自己|for myself|my (?:polic|insurance)",
        remaining,
        re.IGNORECASE,
    )
    return bool(
        relationship_or_self
        or re.search(r"我的\s*(?:这份|那份)?\s*" + re.escape(policy_name), query)
        or (not insured and "我的" in remaining)
    )


class LocalAppHandler(BaseHTTPRequestHandler):
    extractor: list[str] | Path | str

    def handle_one_request(self) -> None:
        token = request_id.set(None)
        self._request_started = None
        self._response_status = None
        try:
            super().handle_one_request()
        except Exception as error:
            if isinstance(error, sqlite3.Error):
                event(logging.ERROR, "database.transaction.failed", "Database operation failed", exc_info=True)
            else:
                event(logging.ERROR, "http.request.failed", "Unexpected request exception", exc_info=True)
            raise
        finally:
            if self._request_started is not None:
                event(
                    logging.DEBUG if self._log_path == "/health" else logging.INFO,
                    "http.request.completed", "HTTP request completed",
                    method=self._log_method, path=self._log_path, status=self._response_status,
                    duration_ms=round((time.monotonic() - self._request_started) * 1000, 2),
                )
            request_id.reset(token)

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        supplied = self.headers.get("X-Request-ID", "")
        try:
            correlation = str(uuid.UUID(supplied))
        except (ValueError, AttributeError):
            correlation = str(uuid.uuid4())
        request_id.set(correlation)
        path = urlsplit(self.path).path
        # Dynamic path segments are untrusted and may contain private data.
        self._log_path = self._safe_request_path(path)
        self._log_method = self.command if self.command in {
            "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS",
        } else "OTHER"
        self._request_started = time.monotonic()
        event(
            logging.DEBUG if path == "/health" else logging.INFO,
            "http.request.started", "HTTP request started",
            method=self._log_method, path=self._log_path,
        )
        return True

    @staticmethod
    def _safe_request_path(path: str) -> str:
        fixed = {
            "/", "/index.html", "/app.js", "/styles.css", "/favicon.svg", "/README.md", "/health",
            "/auth/login", "/auth/callback", "/auth/logout", "/auth/status",
            "/api/policies", "/api/policies/import", "/api/members", "/api/chat",
            "/api/cash-value-timeline", "/api/policy-documents", "/api/members/age-summary",
            "/api/members/insurance-summary", "/api/payments/upcoming",
            "/extract-pdf", "/index-pdf", "/rag-search", "/rag-documents",
            "/api/internal/extract-pdf",
        }
        if path in fixed:
            return path
        for pattern, replacement in (
            (r"/api/policy-documents/[^/]+/(file|index|extract)", r"/api/policy-documents/{document_id}/\1"),
            (r"/api/policies/[^/]+/(cash-values/import|cash-values|documents)", r"/api/policies/{policy_id}/\1"),
            (r"/api/policies/[^/]+", "/api/policies/{policy_id}"),
            (r"/api/members/[^/]+", "/api/members/{member_id}"),
            (r"/api/cash-value-records/[^/]+", "/api/cash-value-records/{record_id}"),
            (r"/api/internal/tools/[^/]+", "/api/internal/tools/{tool}"),
        ):
            if re.fullmatch(pattern, path):
                return re.sub(pattern, replacement, path)
        return "/{unmatched}"

    def send_response(self, code, message=None):
        self._response_status = code
        super().send_response(code, message)
        if request_id.get():
            self.send_header("X-Request-ID", request_id.get())
        if urlsplit(self.path).path == "/api/chat":
            self.send_header(
                "X-FF-Development",
                str(ENVIRONMENT == "development").lower(),
            )

    def send_redirect(self, location: str, cookies: list[str] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def send_json(self, status: int, data: dict, headers: list[tuple[str, str]] | None = None) -> None:
        if (
            urlsplit(self.path).path == "/api/chat"
            and ENVIRONMENT == "development"
        ):
            data = {
                **data,
                "request_id": request_id.get(),
                "development": True,
            }
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def cookie_values(self) -> dict[str, str]:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return {}
        return {name: morsel.value for name, morsel in cookie.items()}

    def session_user(self) -> dict | None:
        token = self.cookie_values().get("ff_session", "")
        try:
            payload, supplied_signature = token.split(".", 1)
            expected_signature = _b64url(hmac.new(
                SESSION_SECRET.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
            ).digest())
            if not hmac.compare_digest(supplied_signature, expected_signature):
                return None
            encoded = payload + "=" * (-len(payload) % 4)
            session = json.loads(base64.urlsafe_b64decode(encoded).decode("utf-8"))
            if int(session["exp"]) <= int(time.time()):
                return None
            email = str(session["email"]).lower()
            if email not in ALLOWED_USERS:
                return None
            name = _display_name(session.get("name"), email)
            ensure_auth_user(POLICY_DATABASE, email, name, ALLOWED_USERS)
            identity = resolve_member_identity(
                POLICY_DATABASE, OIDC_ISSUER, str(session["sub"]), email, name, ALLOWED_USERS
            )
            return {
                "sub": str(session["sub"]),
                "email": email,
                "name": name,
                "role": identity["role"],
                "familyMatch": identity["status"],
                "familyMember": identity["member"],
            }
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None

    def require_user(self, method: str, path: str, *, admin: bool = False) -> bool:
        if not AUTH_ENABLED:
            return True
        user = self.session_user()
        if user is None:
            if path.startswith("/api/") or path in ("/extract-pdf", "/index-pdf", "/rag-search", "/rag-documents"):
                self.send_json(401, {"error": "登录状态已失效，请重新登录。"})
            else:
                self.send_redirect("/auth/login")
            return False
        if method not in ("GET", "HEAD"):
            expected = urlsplit(OIDC_REDIRECT_URI)
            origin = f"{expected.scheme}://{expected.netloc}"
            if self.headers.get("Origin") != origin:
                self.send_json(403, {"error": "请求来源校验失败。"})
                return False
        if admin and user.get("role") != "admin":
            self.send_json(403, {"error": "此操作需要管理员权限。"})
            return False
        return True

    def auth_flow_cookies(self, values: dict[str, str], max_age: int = 600) -> list[str]:
        return [
            f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; Secure; SameSite=Lax"
            for name, value in values.items()
        ]

    def clear_auth_flow_cookies(self) -> list[str]:
        return self.auth_flow_cookies({name: "" for name in AUTH_FLOW_COOKIE_NAMES}, max_age=0)

    def auth_login(self) -> None:
        if not AUTH_ENABLED:
            self.send_json(404, {"error": "Authentik 登录尚未启用。"})
            return
        if self.session_user():
            self.send_redirect("/")
            return
        event(logging.INFO, "auth.login.started", "OIDC login initiated")
        try:
            metadata = _oidc_metadata()
            state = secrets.token_urlsafe(32)
            nonce = secrets.token_urlsafe(32)
            verifier = secrets.token_urlsafe(48)
            challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
            parameters = urlencode({
                "client_id": OIDC_CLIENT_ID,
                "redirect_uri": OIDC_REDIRECT_URI,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            })
            separator = "&" if "?" in metadata["authorization_endpoint"] else "?"
            _log_oidc_request("authorization redirect", "issuer")
            self.send_redirect(
                metadata["authorization_endpoint"] + separator + parameters,
                self.auth_flow_cookies({
                    "ff_oidc_state": state,
                    "ff_oidc_nonce": nonce,
                    "ff_oidc_verifier": verifier,
                }),
            )
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError):
            event(logging.WARNING, "auth.failed", "OIDC login failed", exc_info=True, operation="login")
            self.send_json(502, {"error": "暂时无法连接 Authentik，请检查 OIDC 配置。"})

    def auth_callback(self) -> None:
        query = parse_qs(urlsplit(self.path).query)
        cookies = self.cookie_values()
        state = query.get("state", [""])[0]
        nonce = cookies.get("ff_oidc_nonce", "")
        verifier = cookies.get("ff_oidc_verifier", "")
        if query.get("error") or not state or not hmac.compare_digest(state, cookies.get("ff_oidc_state", "")) or not nonce or not verifier:
            event(logging.WARNING, "auth.failed", "OIDC callback validation failed", operation="callback")
            self.send_json(
                400,
                {"error": "Authentik 登录验证失败，请重新登录。"},
                [("Set-Cookie", value) for value in self.clear_auth_flow_cookies()],
            )
            return
        callback_stage = "discovery"
        try:
            metadata = _oidc_metadata()
            credentials = f"{quote(OIDC_CLIENT_ID, safe='')}:{quote(OIDC_CLIENT_SECRET, safe='')}".encode("utf-8")
            callback_stage = "token_exchange"
            token_request, route = _oidc_http_request(
                metadata["token_endpoint"],
                data=urlencode({
                    "grant_type": "authorization_code",
                    "code": query.get("code", [""])[0],
                    "redirect_uri": OIDC_REDIRECT_URI,
                    "code_verifier": verifier,
                }).encode("utf-8"),
                headers={
                    "Authorization": "Basic " + base64.b64encode(credentials).decode("ascii"),
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                method="POST",
            )
            _log_oidc_request("token exchange", route)
            with urlopen(token_request, timeout=15) as response:
                token_result = json.load(response)
            callback_stage = "id_token_validation"
            user = _verify_id_token(str(token_result["id_token"]), nonce, metadata)
            callback_stage = "userinfo"
            userinfo = _fetch_userinfo(str(token_result.get("access_token", "")), metadata)
            if userinfo and userinfo["sub"] != user["sub"]:
                raise OIDCValidationError("userinfo_subject_mismatch", "Authentik UserInfo subject 与 ID Token 不匹配。")
            user["name"] = _display_name(
                userinfo.get("name") if userinfo else None,
                userinfo.get("preferred_username") if userinfo else None,
                user.get("name"),
                userinfo.get("email") if userinfo else None,
                user["email"],
            )
            ensure_auth_user(POLICY_DATABASE, user["email"], user["name"], ALLOWED_USERS)
            session_cookie = (
                f"ff_session={create_session(user)}; Path=/; Max-Age={SESSION_MAX_AGE}; "
                "HttpOnly; Secure; SameSite=Lax"
            )
            event(logging.INFO, "auth.session.created", "Session created")
            event(logging.INFO, "auth.callback.succeeded", "OIDC callback succeeded")
            self.send_redirect("/", [session_cookie, *self.clear_auth_flow_cookies()])
        except Exception as error:
            fields = {"operation": callback_stage}
            if isinstance(error, OIDCValidationError) and error.reason in {
                "email_unverified", "email_not_allowed", "id_token_subject_missing",
                "userinfo_subject_missing", "userinfo_subject_mismatch",
            }:
                fields["reason"] = error.reason
            if isinstance(error, sqlite3.Error):
                event(logging.ERROR, "database.transaction.failed", "Authentication database operation failed",
                      exc_info=True, operation=callback_stage)
                event(logging.WARNING, "auth.failed", "OIDC callback failed", **fields)
            else:
                event(logging.WARNING, "auth.failed", "OIDC callback failed", exc_info=True, **fields)
            self.send_json(
                401,
                {"error": "Authentik 登录未通过，请确认账号已获授权后重试。"},
                [("Set-Cookie", value) for value in self.clear_auth_flow_cookies()],
            )

    def auth_logout(self) -> None:
        event(logging.INFO, "auth.logout", "Logout initiated")
        clear_session = [(
            "Set-Cookie", "ff_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"
        )]
        if not AUTH_ENABLED:
            self.send_redirect("/", [value for _, value in clear_session])
            return
        try:
            metadata = _oidc_metadata()
            endpoint = metadata.get("end_session_endpoint")
            if not endpoint:
                raise ValueError("OIDC discovery 缺少 end_session_endpoint。")
            callback = urlsplit(OIDC_REDIRECT_URI)
            post_logout_uri = urlunsplit((callback.scheme, callback.netloc, "/", "", ""))
            parameters = urlencode({
                "client_id": OIDC_CLIENT_ID,
                "post_logout_redirect_uri": post_logout_uri,
            })
            separator = "&" if "?" in endpoint else "?"
            self.send_redirect(endpoint + separator + parameters, [value for _, value in clear_session])
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError):
            event(logging.WARNING, "auth.failed", "OIDC logout failed", exc_info=True, operation="logout")
            self.send_json(502, {"error": "无法连接 Authentik 完成退出。"}, clear_session)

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

    def extract_pdf_data(self, pdf_data: bytes) -> dict:
        with tempfile.NamedTemporaryFile(prefix="ff-contract-", suffix=".pdf") as pdf_file:
            pdf_file.write(pdf_data)
            pdf_file.flush()
            result = subprocess.run(
                [*(self.extractor if isinstance(self.extractor, list) else [str(self.extractor)]), pdf_file.name],
                check=True,
                capture_output=True,
                text=True,
                timeout=180,
            )
        extracted = json.loads(result.stdout)
        text = str(extracted.get("text", ""))
        return {
            "pageCount": extracted.get("pageCount", 0),
            "text": text[:2_000_000],
            "pages": extracted.get("pages", []),
        }

    def send_document_to_agent(self, document: dict, pages: list[str]) -> dict:
        started = time.monotonic()
        fields = {"document_id": document["id"], "operation": "sync"}
        policy_ids = document.get("policyIds", [])
        if len(policy_ids) == 1 and safe_policy_id(policy_ids[0]):
            fields["policy_id"] = policy_ids[0]
        event(logging.INFO, "agent.sync.started", "Agent synchronization started", **fields)
        try:
            result = self._send_document_to_agent(document, pages)
        except RuntimeError as error:
            status = error.__cause__.code if isinstance(error.__cause__, HTTPError) else "failed"
            event(logging.ERROR, "agent.sync.failed", "Agent synchronization failed", exc_info=True,
                  duration_ms=round((time.monotonic() - started) * 1000, 2), status=status, **fields)
            raise
        event(logging.INFO, "agent.sync.completed", "Agent synchronization completed",
              duration_ms=round((time.monotonic() - started) * 1000, 2), status="completed", **fields)
        return result

    def _send_document_to_agent(self, document: dict, pages: list[str]) -> dict:
        if not FF_AGENT_TOKEN:
            raise RuntimeError("未配置 FF_AGENT_TOKEN，无法将提取文本发送给 Agent。")
        payload = json.dumps({
            "filename": document["filename"],
            "pages": pages,
            "metadata": document["metadata"],
            "source_service": "baoview",
            "source_hash": document["contentHash"],
        }, ensure_ascii=False).encode("utf-8")
        request = Request(
            f"{AGENT_BASE_URL}/internal/documents/{quote(document['id'], safe='')}",
            data=payload,
            headers={
                "Authorization": f"Bearer {FF_AGENT_TOKEN}",
                "Content-Type": "application/json",
            },
            method="PUT",
        )
        try:
            with urlopen(request, timeout=300) as response:
                return json.load(response)
        except HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:500]
            try:
                message = json.loads(detail).get("detail", detail)
            except json.JSONDecodeError:
                message = detail
            raise RuntimeError(f"Agent 索引失败（HTTP {error.code}）：{message}") from error
        except (URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"无法连接 Agent 服务或读取其响应：{error}") from error

    def index_policy_document(self, document_id: str) -> None:
        try:
            document = get_document(POLICY_DATABASE, document_id, include_pages=True)
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        if document is None:
            self.send_json(404, {"error": "条款文档不存在。"})
            return
        if document["extractionStatus"] != "complete":
            self.send_json(409, {"error": "条款文字尚未成功提取，不能建立 Agent 索引。", "document": document})
            return
        set_index_status(POLICY_DATABASE, document_id, "pending")
        try:
            result = self.send_document_to_agent(document, document["pages"])
            updated = set_index_status(
                POLICY_DATABASE,
                document_id,
                "indexed",
                collection_name=str(result.get("collection", "")),
            )
            self.send_json(200, {"document": updated, "indexing": result})
        except RuntimeError as error:
            updated = set_index_status(POLICY_DATABASE, document_id, "failed", str(error))
            self.send_json(502, {"error": str(error), "document": updated})

    def extract_policy_document(self, document_id: str) -> None:
        try:
            document = get_document(POLICY_DATABASE, document_id)
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        if document is None:
            self.send_json(404, {"error": "条款文档不存在。"})
            return
        try:
            pdf_data = document_path(DOCUMENT_DIRECTORY, document_id).read_bytes()
        except OSError:
            event(logging.ERROR, "document.storage.failed", "Document storage read failed",
                  exc_info=True, document_id=document_id, operation="read")
            self.send_json(404, {"error": "NAS 上找不到已归档的原始 PDF。"})
            return
        if not pdf_data.startswith(b"%PDF-") or len(pdf_data) > MAX_PDF_BYTES:
            self.send_json(422, {"error": "归档 PDF 无效或超过 20 MB。"})
            return

        extraction_error = ""
        extracted = {"pageCount": 0, "text": "", "pages": []}
        try:
            extracted = self.extract_pdf_data(pdf_data)
            if not any(str(page).strip() for page in extracted["pages"]):
                extraction_error = "PDF 中没有提取到可检索的文字。"
        except subprocess.TimeoutExpired:
            extraction_error = "PDF 解析或 OCR 超时。"
        except subprocess.CalledProcessError as error:
            message = error.stderr.strip() if isinstance(error.stderr, str) else ""
            extraction_error = message or "本机 PDF 解析失败。"
        except (json.JSONDecodeError, OSError, ValueError) as error:
            extraction_error = f"本机 PDF 解析失败：{error}"

        try:
            updated = set_extraction_result(
                POLICY_DATABASE,
                document_id,
                page_count=extracted["pageCount"],
                extracted_text=extracted["text"],
                pages=extracted["pages"],
                metadata=extract_term_metadata(extracted["text"], document["filename"]),
                error=extraction_error,
            )
        except (OSError, sqlite3.Error, ValueError) as error:
            event(logging.ERROR, "document.storage.failed", "Document extraction result could not be saved",
                  exc_info=True, document_id=document_id, operation="save")
            self.send_json(500, {"error": f"无法保存 PDF 提取结果：{error}"})
            return
        if updated is None:
            self.send_json(404, {"error": "条款文档不存在。"})
            return
        if extraction_error:
            self.send_json(422, {"error": extraction_error, "document": updated})
            return

        try:
            result = self.send_document_to_agent(updated, extracted["pages"])
            updated = set_index_status(
                POLICY_DATABASE,
                document_id,
                "indexed",
                collection_name=str(result.get("collection", "")),
            ) or updated
            self.send_json(200, {
                "document": updated,
                "indexing": result,
                "message": "PDF 已重新提取并完成 Agent 索引。",
            })
        except RuntimeError as error:
            updated = set_index_status(POLICY_DATABASE, document_id, "failed", str(error)) or updated
            self.send_json(200, {
                "document": updated,
                "message": f"PDF 已重新提取并归档；Agent 索引失败，可稍后重试：{error}",
            })

    def upload_policy_document(self) -> None:
        started = time.monotonic()
        self._upload_completed = False
        event(logging.INFO, "document.upload.started", "Document upload started", operation="upload")
        try:
            self._upload_policy_document(started)
        except Exception:
            if not self._upload_completed:
                event(logging.ERROR, "document.upload.failed", "Document upload failed",
                      operation="upload",
                      duration_ms=round((time.monotonic() - started) * 1000, 2))
                self._upload_completed = True
            raise
        finally:
            if not self._upload_completed:
                event(logging.WARNING, "document.upload.failed", "Document upload rejected or failed",
                      operation="upload", duration_ms=round((time.monotonic() - started) * 1000, 2))

    def _upload_policy_document(self, started: float) -> None:
        policy_ids = parse_qs(urlsplit(getattr(self, "path", "")).query).get("policyId", [])
        if len(policy_ids) > 1:
            self.send_json(400, {"error": "只能指定一份关联保单。"})
            return
        policy_id = policy_ids[0].strip() if policy_ids else ""
        if policy_id and get_policy(POLICY_DATABASE, policy_id) is None:
            self.send_json(404, {"error": "关联的保单不存在。"})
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
        if len(pdf_data) != length or not pdf_data.startswith(b"%PDF-"):
            self.send_json(415, {"error": "文件内容不是有效的 PDF。"})
            return
        filename = unquote(self.headers.get("X-Contract-Filename", "")).strip()
        if (
            not filename
            or Path(filename).name != filename
            or "\\" in filename
            or filename in {".", ".."}
            or len(filename) > 255
        ):
            self.send_json(400, {"error": "条款文件名无效。"})
            return

        extraction_error = ""
        extracted = {"pageCount": 0, "text": "", "pages": []}
        try:
            extracted = self.extract_pdf_data(pdf_data)
            if not any(str(page).strip() for page in extracted["pages"]):
                extraction_error = "PDF 中没有提取到可检索的文字。"
        except subprocess.TimeoutExpired:
            extraction_error = "PDF 解析或 OCR 超时。"
        except subprocess.CalledProcessError as error:
            message = error.stderr.strip() if isinstance(error.stderr, str) else ""
            extraction_error = message or "本机 PDF 解析失败。"
        except (json.JSONDecodeError, OSError) as error:
            extraction_error = f"本机 PDF 解析失败：{error}"

        try:
            document = create_document(
                POLICY_DATABASE,
                DOCUMENT_DIRECTORY,
                filename,
                pdf_data,
                page_count=extracted["pageCount"],
                extracted_text=extracted["text"],
                pages=extracted["pages"],
                metadata=extract_term_metadata(extracted["text"], filename),
                extraction_error=extraction_error,
                policy_id=policy_id,
            )
        except (OSError, sqlite3.Error, ValueError) as error:
            fields = {"operation": "upload", "file_size": len(pdf_data),
                      "duration_ms": round((time.monotonic() - started) * 1000, 2)}
            if safe_policy_id(policy_id):
                fields["policy_id"] = policy_id
            event(logging.ERROR, "document.upload.failed", "Document archive failed", exc_info=True,
                  **fields)
            self._upload_completed = True
            self.send_json(500, {"error": f"无法将 PDF 归档到 NAS：{error}"})
            return

        fields = {"document_id": document["id"], "operation": "upload", "file_size": len(pdf_data),
                  "duration_ms": round((time.monotonic() - started) * 1000, 2)}
        if safe_policy_id(policy_id):
            fields["policy_id"] = policy_id
        event(logging.INFO, "document.upload.completed", "Document archived", **fields)
        self._upload_completed = True
        if extraction_error:
            self.send_json(201, {
                "document": document,
                "message": f"原始 PDF 已归档，但文字提取失败：{extraction_error}",
            })
            return
        try:
            result = self.send_document_to_agent(document, extracted["pages"])
            document = set_index_status(
                POLICY_DATABASE,
                document["id"],
                "indexed",
                collection_name=str(result.get("collection", "")),
            ) or document
            self.send_json(201, {
                "document": document,
                "indexing": result,
                "message": "原始 PDF、提取文本和 Agent 向量索引均已保存。",
            })
        except RuntimeError as error:
            document = set_index_status(POLICY_DATABASE, document["id"], "failed", str(error)) or document
            self.send_json(201, {
                "document": document,
                "message": f"原始 PDF 和提取文本已归档；Agent 索引失败，可稍后重试：{error}",
            })

    def do_GET(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if path == "/auth/login":
            self.auth_login()
            return
        if path == "/auth/callback":
            self.auth_callback()
            return
        if path == "/auth/logout":
            self.auth_logout()
            return
        if path == "/auth/status":
            user = self.session_user() if AUTH_ENABLED else None
            result = {
                "enabled": AUTH_ENABLED,
                "email": user["email"] if user else "",
                "name": user["name"] if user else "",
                "role": user["role"] if user else "",
                "familyMatch": user.get("familyMatch", "unmatched") if user else "unmatched",
                "familyMember": user.get("familyMember") if user else None,
            }
            self.send_json(200, result)
            return
        if path not in ("/health", "/favicon.svg") and not self.require_user("GET", path):
            return
        if path in ("/", "/index.html"):
            name = "index.html"
        elif path == "/health":
            self.send_json(200, {"ok": True, "pdfKit": True, "rag": True, "policies": True, "agent": bool(AGENT_BASE_URL)})
            return
        elif path == "/api/policies":
            query = parse_qs(urlsplit(self.path).query)
            self.send_json(200, {"policies": list_policies(POLICY_DATABASE, query=query.get("query", [""])[0])})
            return
        elif path == "/api/cash-value-timeline":
            self.send_json(200, get_cash_value_timeline(POLICY_DATABASE))
            return
        elif path.startswith("/api/policies/") and path.endswith("/cash-values"):
            policy_id = path.removeprefix("/api/policies/").removesuffix("/cash-values").strip("/")
            try:
                self.send_json(200, {
                    "records": list_cash_value_records(POLICY_DATABASE, policy_id),
                })
            except CashValueNotFoundError:
                self.send_json(404, {"error": "保单不存在。"})
            return
        elif path == "/api/policy-documents":
            self.send_json(200, {"documents": list_policy_documents(POLICY_DATABASE)})
            return
        elif path.startswith("/api/policy-documents/") and path.endswith("/file"):
            started = time.monotonic()
            document_id = path.removeprefix("/api/policy-documents/").removesuffix("/file").strip("/")
            try:
                document = get_document(POLICY_DATABASE, document_id)
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
                return
            if document is None:
                self.send_json(404, {"error": "条款文档不存在。"})
                return
            try:
                body = document_path(DOCUMENT_DIRECTORY, document_id).read_bytes()
            except OSError:
                event(logging.ERROR, "document.storage.failed", "Document storage read failed",
                      exc_info=True, document_id=document_id, operation="download")
                self.send_json(404, {"error": "NAS 上找不到已归档的原始 PDF。"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header(
                "Content-Disposition",
                "attachment; filename*=UTF-8''" + quote(document["filename"], safe=""),
            )
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            fields = {"document_id": document_id, "operation": "download", "file_size": len(body),
                      "duration_ms": round((time.monotonic() - started) * 1000, 2)}
            policy_ids = document.get("policyIds", [])
            if len(policy_ids) == 1 and safe_policy_id(policy_ids[0]):
                fields["policy_id"] = policy_ids[0]
            event(logging.INFO, "document.download.completed", "Document download completed", **fields)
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
            ".svg": "image/svg+xml",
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
        if path == "/auth/logout":
            if not self.require_user("POST", path):
                return
            self.auth_logout()
            return
        if path.startswith("/api/internal/tools/"):
            self.internal_tool(path.removeprefix("/api/internal/tools/"))
            return
        if path == "/api/internal/extract-pdf":
            if not self.require_agent_token():
                return
        else:
            admin_write = path in (
                "/api/policies", "/api/policies/import", "/api/members",
                "/index-pdf", "/api/policy-documents",
            ) or path.startswith("/api/policy-documents/"            ) or (
                path.startswith("/api/policies/")
                and (
                    path.endswith("/cash-values")
                    or path.endswith("/cash-values/import")
                )
            )
            if not self.require_user("POST", path, admin=admin_write):
                return
        if path == "/rag-search":
            self.search_contracts()
            return
        if path == "/api/policies":
            self.policy_action("create")
            return
        if path.startswith("/api/policies/") and path.endswith("/cash-values/import"):
            policy_id = path.removeprefix("/api/policies/").removesuffix("/cash-values/import").strip("/")
            self.cash_value_record_action("import", policy_id=policy_id)
            return
        if path.startswith("/api/policies/") and path.endswith("/cash-values"):
            policy_id = path.removeprefix("/api/policies/").removesuffix("/cash-values").strip("/")
            self.cash_value_record_action("create", policy_id=policy_id)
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
        if path == "/api/policy-documents":
            self.upload_policy_document()
            return
        if path.startswith("/api/policy-documents/") and path.endswith("/index"):
            document_id = path.removeprefix("/api/policy-documents/").removesuffix("/index").strip("/")
            self.index_policy_document(document_id)
            return
        if path.startswith("/api/policy-documents/") and path.endswith("/extract"):
            document_id = path.removeprefix("/api/policy-documents/").removesuffix("/extract").strip("/")
            self.extract_policy_document(document_id)
            return
        if path not in ("/extract-pdf", "/index-pdf", "/api/internal/extract-pdf"):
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

        try:
            extracted = self.extract_pdf_data(pdf_data)
            if path == "/index-pdf":
                filename = self.headers.get("X-Contract-Filename", "").strip()
                filename = unquote(filename)
                if (
                    not filename
                    or Path(filename).name != filename
                    or "\\" in filename
                    or filename in (".", "..")
                ):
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
            self.send_json(200, {
                "pageCount": extracted["pageCount"],
                "text": extracted["text"],
                "pages": extracted["pages"],
            })
        except subprocess.TimeoutExpired:
            self.send_json(504, {"error": "PDF 解析或本机 OCR 超时，请尝试较小或较短的文件。"})
        except subprocess.CalledProcessError as error:
            message = error.stderr.decode("utf-8", errors="replace").strip() if isinstance(error.stderr, bytes) else (error.stderr or "").strip()
            self.send_json(422, {"error": message or "无法读取这个 PDF。"})
        except (json.JSONDecodeError, OSError):
            self.send_json(500, {"error": "本机 PDF 解析失败，请重试。"})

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
        pass

    def do_PUT(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if not self.require_user("PUT", path, admin=True):
            return
        if path.startswith("/api/members/"):
            self.member_action("update", path.removeprefix("/api/members/"))
            return
        prefix = "/api/policies/"
        if path.startswith(prefix) and path.endswith("/documents"):
            policy_id = path.removeprefix(prefix).removesuffix("/documents").strip("/")
            self.policy_documents_action(policy_id)
            return
        if not path.startswith(prefix):
            self.send_error(404)
            return
        self.policy_action("update", path.removeprefix(prefix))

    def do_DELETE(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if not self.require_user("DELETE", path, admin=True):
            return
        if path.startswith("/api/members/"):
            member_id = path.removeprefix("/api/members/")
            try:
                if delete_member(POLICY_DATABASE, member_id):
                    self.send_json(200, {"deleted": True, "id": member_id})
                else:
                    self.send_json(404, {"error": "家庭成员不存在。"})
            except LastAdminMemberError as error:
                self.send_json(409, {"error": str(error)})
            return
        prefix = "/api/policies/"
        if not path.startswith(prefix):
            self.send_error(404)
            return
        policy_id = path.removeprefix(prefix)
        if delete_policy(POLICY_DATABASE, policy_id):
            fields = {"operation": "delete"}
            if safe_policy_id(policy_id):
                fields["policy_id"] = policy_id
            event(logging.INFO, "policy.deleted", "Policy deleted", **fields)
            self.send_json(200, {"deleted": True, "id": policy_id})
        else:
            self.send_json(404, {"error": "保单不存在。"})

    def do_PATCH(self) -> None:
        path = unquote(urlsplit(self.path).path)
        if not self.require_user("PATCH", path, admin=True):
            return
        if path.startswith("/api/cash-value-records/"):
            record_id = path.removeprefix("/api/cash-value-records/").strip("/")
            self.cash_value_record_action("update", record_id=record_id)
            return
        self.send_error(404)

    def cash_value_record_action(
        self,
        action: str,
        *,
        policy_id: str = "",
        record_id: str = "",
    ) -> None:
        try:
            if action == "create":
                body = self.read_json()
                record = create_cash_value_record(
                    POLICY_DATABASE,
                    policy_id,
                    body.get("record", body),
                    created_by=(self.session_user() or {}).get("email") if AUTH_ENABLED else None,
                )
                self.send_json(201, {"record": record})
            elif action == "update":
                body = self.read_json()
                self.send_json(200, {
                    "record": update_cash_value_record(
                        POLICY_DATABASE, record_id, body.get("record", body)
                    ),
                })
            elif action == "import":
                body = self.read_json()
                self.send_json(200, import_cash_value_records(
                    POLICY_DATABASE,
                    policy_id,
                    body.get("currency"),
                    body.get("records"),
                    created_by=(self.session_user() or {}).get("email") if AUTH_ENABLED else None,
                ))
        except CashValueNotFoundError as error:
            message = "保单不存在。" if action in ("create", "import") else "现金价值记录不存在。"
            self.send_json(404, {"error": message})
        except PolicyValidationError as error:
            self.send_json(400, {"error": str(error)})
        except CashValueValidationError as error:
            self.send_json(400, {"error": str(error)})
        except sqlite3.IntegrityError:
            event(logging.WARNING, "database.transaction.failed", "Database transaction failed",
                  exc_info=True, operation="cash_value")
            self.send_json(400, {"error": "现金价值记录违反数据约束。"})

    def policy_action(self, action: str, policy_id: str | None = None) -> None:
        try:
            body = self.read_json()
            if action == "create":
                policy = create_policy(POLICY_DATABASE, body.get("policy", body))
                fields = {"operation": "create"}
                if safe_policy_id(policy["id"]):
                    fields["policy_id"] = policy["id"]
                event(logging.INFO, "policy.created", "Policy created", **fields)
                self.send_json(201, {"policy": policy})
            elif action == "update":
                policy = update_policy(POLICY_DATABASE, policy_id or "", body.get("policy", body))
                fields = {"operation": "update"}
                if safe_policy_id(policy["id"]):
                    fields["policy_id"] = policy["id"]
                event(logging.INFO, "policy.updated", "Policy updated", **fields)
                self.send_json(200, {"policy": policy})
            elif action == "import":
                policies = replace_policies(POLICY_DATABASE, body.get("policies"))
                self.send_json(200, {"policies": policies, "count": len(policies)})
        except PolicyNotFoundError:
            self.send_json(404, {"error": "保单不存在。"})
        except PolicyValidationError as error:
            self.send_json(400, {"error": str(error)})

    def policy_documents_action(self, policy_id: str) -> None:
        if get_policy(POLICY_DATABASE, policy_id) is None:
            self.send_json(404, {"error": "保单不存在。"})
            return
        body = self.read_json()
        if not isinstance(body, dict) or not isinstance(body.get("documentIds"), list):
            self.send_json(400, {"error": "条款文档关联必须包含 documentIds 数组。"})
            return
        try:
            document_ids = set_policy_documents(
                POLICY_DATABASE,
                policy_id,
                body["documentIds"],
            )
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, {"policyId": policy_id, "documentIds": document_ids})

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
        except LastAdminMemberError as error:
            self.send_json(409, {"error": str(error)})

    def internal_tool(self, tool_name: str) -> None:
        if not self.require_agent_token():
            return
        delegation = self.headers.get("X-Baoview-Delegation", "")
        request_identifier = self.headers.get("X-Request-ID", "")
        if not delegation or not request_identifier:
            self.send_json(401, {"error": "Agent delegated request is invalid."})
            return
        try:
            claims = verify_delegation(delegation, request_identifier)
        except RuntimeError:
            self.send_json(503, {"error": "Agent delegation is not configured."})
            return
        except ValueError:
            self.send_json(401, {"error": "Agent delegated request is invalid."})
            return
        event(
            logging.INFO,
            "agent.tool.principal.validated",
            "Delegated Baoview read principal validated",
            principal_ref=principal_reference(claims["sub"]),
            role=claims["attributes"]["role"],
            family_match=claims["attributes"]["family_match"],
        )
        try:
            started = time.monotonic()
            body = self.read_json()
            policy_resolution_reason = None
            event(
                logging.INFO,
                "agent.tool.requested",
                "Structured policy tool requested",
                tool=tool_name,
                argument_names=sorted(body) if isinstance(body, dict) else [],
                argument_count=len(body) if isinstance(body, dict) else None,
            )

            def log_tool_result(status, result, error_type=None):
                member_match = result.get("memberMatch") if isinstance(result, dict) else None
                policy_match = result.get("policyMatch") if isinstance(result, dict) else None
                reason_by_match = {
                    "matched": "normalized_member_name_match",
                    "policy_name_only": "policy_name_only_match",
                    "ambiguous": "multiple_normalized_name_matches",
                    "not_found": "no_normalized_member_or_policy_name_match",
                    "linked": "authenticated_member_linked",
                    "unmatched": "authenticated_member_unmatched",
                }
                resolver_tool = tool_name in {
                    "query_member_policies",
                    "query_self_policies",
                    "query_related_member_policies",
                    "get_target_member_insurance_summary",
                }
                policies = result.get("policies") if isinstance(result, dict) else None
                resolution_reason = reason_by_match.get(
                    member_match, "resolver_outcome_unavailable"
                )
                if tool_name == "query_self_policies" and member_match == "matched":
                    resolution_reason = "authenticated_identity_member_match"
                elif tool_name == "query_self_policies":
                    resolution_reason = {
                        "ambiguous": "authenticated_identity_ambiguous",
                        "linked": "authenticated_member_linked",
                        "not_found": "authenticated_member_record_not_found",
                        "unmatched": "authenticated_identity_unmatched",
                    }.get(member_match, resolution_reason)
                elif tool_name == "query_related_member_policies":
                    resolution_reason = {
                        "matched": "authenticated_relationship_member_match",
                        "ambiguous": "multiple_relationship_targets",
                        "not_found": "relationship_target_not_found",
                        "linked": "authenticated_member_linked",
                        "unmatched": "authenticated_identity_unmatched",
                    }.get(member_match, resolution_reason)
                elif tool_name == "query_named_policy":
                    resolution_reason = policy_resolution_reason or {
                        "matched": "unique_policy_name_match",
                        "ambiguous": "policy_target_ambiguous",
                        "not_found": "policy_name_not_found",
                    }.get(policy_match, "resolver_outcome_unavailable")
                policy_ids = [
                    safe_policy_id(policy.get("id"))
                    for policy in policies if isinstance(policy, dict)
                ] if isinstance(policies, list) else []
                event(
                    logging.INFO if status == 200 else logging.WARNING,
                    "agent.tool.completed" if status == 200 else "agent.tool.failed",
                    "Structured policy tool completed" if status == 200
                    else "Structured policy tool failed",
                    tool=tool_name,
                    status="completed" if status == 200 else "failed",
                    http_status=status,
                    error_type=error_type or "unavailable",
                    member_match=member_match or "unavailable",
                    policy_match=policy_match or "unavailable",
                    resolution_source=(
                        "baoview_policy_name_resolver" if tool_name == "query_named_policy"
                        else "baoview_member_policy_resolver" if resolver_tool
                        else "structured_policy_store"
                    ),
                    resolution_reason=(
                        resolution_reason if resolver_tool or tool_name == "query_named_policy"
                        else "not_applicable"
                    ),
                    resolved_relationship=(
                        result.get("resolvedRelationship", "unavailable")
                        if isinstance(result, dict) else "unavailable"
                    ),
                    result_count=len(policies) if isinstance(policies, list) else None,
                    policy_ids=[policy_id for policy_id in policy_ids if policy_id],
                    policy_id_count=len([policy_id for policy_id in policy_ids if policy_id]),
                    duration_ms=round((time.monotonic() - started) * 1000, 2),
                    **content_fields("result", result),
                )

            def attach_policy_documents(policy_result):
                policy_by_id = {
                    str(policy.get("id") or ""): policy
                    for policy in policy_result.get("policies", [])
                    if policy.get("id")
                }
                policy_result["policyDocuments"] = [
                    {
                        "documentId": document["id"],
                        "policyId": policy_id,
                        "policyName": policy_by_id[policy_id].get("name", ""),
                        "company": policy_by_id[policy_id].get("company", ""),
                    }
                    for document in list_policy_documents(POLICY_DATABASE)
                    if document.get("indexStatus") == "indexed"
                    and document.get("indexCollection")
                    for policy_id in document.get("policyIds", [])
                    if policy_id in policy_by_id
                ]
                return policy_result

            if tool_name == "query_policies":
                result = {"policies": list_policies(POLICY_DATABASE, query=str(body.get("query", "")), limit=int(body.get("limit", 50)))}
            elif tool_name == "query_named_policy":
                if not isinstance(body, dict) or set(body) not in (
                    {"policyName", "targetQuery"},
                    {"policyName", "insuredName", "targetQuery"},
                ):
                    raise ValueError("保单查询参数无效。")
                query = body["targetQuery"]
                name = body["policyName"]
                insured = body.get("insuredName", "")
                if not isinstance(query, str) or not query.strip() or len(query) > 4000:
                    raise ValueError("保单查询问题无效。")
                if (
                    not isinstance(name, str) or not name.strip()
                    or name != name.strip() or len(name) > 200 or name not in query
                    or not isinstance(insured, str) or len(insured) > 60
                    or ("insuredName" in body and (
                        not insured or insured != insured.strip()
                        or insured not in query
                    ))
                ):
                    raise ValueError("保单名称和被保险人必须来自用户问题。")
                remaining_query = query.replace(name, "")
                member_names = list_member_names(POLICY_DATABASE)
                mentioned_members = _mentioned_full_names(
                    remaining_query, member_names + list_policy_insured_names(POLICY_DATABASE),
                )
                candidates = find_named_policies(POLICY_DATABASE, name, insured)
                if insured and insured not in remaining_query:
                    policy_resolution_reason = "insured_name_only_in_policy_name"
                elif _has_named_policy_identity_reference(query, name, remaining_query, insured):
                    policy_resolution_reason = "named_policy_identity_reference"
                elif mentioned_members and mentioned_members != {insured.casefold()}:
                    policy_resolution_reason = "conflicting_insured_names"
                elif insured and sum(
                    member_name.casefold() == insured.casefold() for member_name in member_names
                ) > 1:
                    policy_resolution_reason = "duplicate_member_name"
                elif _has_negated_named_target(query, (name, insured)):
                    policy_resolution_reason = "negated_policy_target"
                elif mentions_policy_name(POLICY_DATABASE, remaining_query):
                    policy_resolution_reason = "multiple_policy_mentions"
                elif len(candidates) > 1:
                    policy_resolution_reason = "multiple_policy_matches"
                if policy_resolution_reason:
                    result = {"policyMatch": "ambiguous", "policies": [], "policyDocuments": []}
                elif not candidates:
                    result = {"policyMatch": "not_found", "policies": [], "policyDocuments": []}
                else:
                    policy = candidates[0]
                    fields = (
                        "id", "name", "company", "insured", "type", "coverage",
                        "premium", "frequency", "startDate", "coverageEnd",
                    )
                    result = attach_policy_documents({
                        "policyMatch": "matched",
                        "policies": [{key: policy[key] for key in fields}],
                    })
            elif tool_name == "get_policy":
                policy = get_policy(POLICY_DATABASE, str(body.get("policyId", "")))
                if policy is None:
                    log_tool_result(404, {"error": "保单不存在。"}, "PolicyNotFound")
                    self.send_json(404, {"error": "保单不存在。"})
                    return
                result = {"policy": policy}
            elif tool_name == "get_payment_schedule":
                policy = get_policy(POLICY_DATABASE, str(body.get("policyId", "")))
                if policy is None:
                    log_tool_result(404, {"error": "保单不存在。"}, "PolicyNotFound")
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
                    log_tool_result(404, {"error": "家庭成员不存在。"}, "MemberNotFound")
                    self.send_json(404, {"error": "家庭成员不存在。"})
                    return
                result = {"member": member}
            elif tool_name == "get_target_member_insurance_summary":
                target_type = body.get("targetType")
                fields = {
                    "self": {"targetType", "targetQuery"},
                    "relationship": {"targetType", "relationship", "targetQuery"},
                    "name": {"targetType", "memberName", "targetQuery"},
                }
                if not isinstance(target_type, str) or set(body) != fields.get(target_type):
                    raise ValueError("成员汇总目标无效。")
                query = body["targetQuery"]
                if not isinstance(query, str) or not query.strip() or len(query) > 4000:
                    raise ValueError("成员汇总问题无效。")
                members = list_members(POLICY_DATABASE, limit=200)
                target = None
                member_match = "not_found"
                if target_type == "name":
                    name = body["memberName"]
                    if (
                        not isinstance(name, str) or not name
                        or name.strip() != name or len(name) > 60 or name not in query
                    ):
                        raise ValueError("成员姓名必须来自用户问题。")
                    matches = [
                        member for member in members
                        if "".join(member["name"].split()).casefold()
                        == "".join(name.split()).casefold()
                    ]
                    if len(matches) > 1:
                        member_match = "ambiguous"
                    elif matches:
                        target = matches[0]
                else:
                    attributes = claims["attributes"]
                    family_match = attributes.get("family_match", "unmatched")
                    member_id = attributes.get("member_id")
                    if target_type == "relationship" and body["relationship"] not in {
                        "配偶", "子女", "父母",
                    }:
                        raise ValueError("家庭关系筛选无效。")
                    if family_match not in {"matched", "linked"} or not member_id:
                        member_match = family_match if family_match in {
                            "unmatched", "ambiguous", "linked",
                        } else "unmatched"
                    else:
                        principal = get_member(POLICY_DATABASE, member_id)
                        if principal is not None and target_type == "self":
                            target = principal
                        elif principal is not None:
                            candidates = _related_member_candidates(
                                principal, members, body["relationship"]
                            )
                            if len(candidates) > 1:
                                member_match = "ambiguous"
                            elif candidates:
                                target = candidates[0]
                if target is not None:
                    normalized_name = "".join(target["name"].split()).casefold()
                    same_name_count = sum(
                        "".join(member["name"].split()).casefold() == normalized_name
                        for member in members
                    )
                    if same_name_count != 1 or _mentions_other_member(query, members, target["name"]):
                        member_match = "ambiguous"
                        target = None
                if target is not None:
                    summary = next(
                        (item for item in member_insurance_summaries(POLICY_DATABASE)
                         if item["id"] == target["id"]),
                        None,
                    )
                    if summary is None:
                        raise ValueError("无法核实目标成员保险汇总。")
                    result = {"memberMatch": "matched", "member": summary}
                else:
                    result = {"memberMatch": member_match, "member": None}
            elif tool_name == "query_member_policies":
                result = query_member_policies(
                    POLICY_DATABASE,
                    body.get("memberName"),
                    policy_type=body.get("policyType", ""),
                    limit=body.get("limit", 50),
                )
                attach_policy_documents(result)
            elif tool_name == "query_self_policies":
                attributes = claims.get("attributes", {})
                family_match = attributes.get("family_match", "unmatched")
                member_id = attributes.get("member_id")
                if family_match not in {"matched", "linked"} or not member_id:
                    member_match = family_match if family_match in {
                        "unmatched", "ambiguous", "linked",
                    } else "unmatched"
                    result = {
                        "memberMatch": member_match,
                        "member": None,
                        "candidates": [],
                        "policies": [],
                        "policyDocuments": [],
                        "totalCount": 0,
                        "truncated": False,
                    }
                else:
                    member = get_member(POLICY_DATABASE, member_id)
                    if member is None:
                        result = {
                            "memberMatch": "not_found",
                            "member": None,
                            "candidates": [],
                            "policies": [],
                            "policyDocuments": [],
                            "totalCount": 0,
                            "truncated": False,
                        }
                    else:
                        result = query_member_policies(
                            POLICY_DATABASE,
                            member["name"],
                            member_id=member_id,
                            limit=50,
                        )
                        attach_policy_documents(result)
            elif tool_name == "query_related_member_policies":
                relationship = body.get("relationship")
                if relationship not in {"配偶", "子女", "父母"}:
                    raise ValueError("家庭关系筛选无效。")
                attributes = claims.get("attributes", {})
                family_match = attributes.get("family_match", "unmatched")
                member_id = attributes.get("member_id")
                if family_match not in {"matched", "linked"} or not member_id:
                    member_match = family_match if family_match in {
                        "unmatched", "ambiguous", "linked",
                    } else "unmatched"
                    result = {
                        "memberMatch": member_match,
                        "member": None,
                        "candidates": [],
                        "policies": [],
                        "policyDocuments": [],
                        "totalCount": 0,
                        "truncated": False,
                    }
                else:
                    principal = get_member(POLICY_DATABASE, member_id)
                    if principal is None:
                        result = {
                            "memberMatch": "not_found",
                            "member": None,
                            "candidates": [],
                            "policies": [],
                            "policyDocuments": [],
                            "totalCount": 0,
                            "truncated": False,
                        }
                    else:
                        household_members = list_members(
                            POLICY_DATABASE,
                            limit=200,
                        )
                        candidates = _related_member_candidates(
                            principal, household_members, relationship
                        )

                        if len(candidates) > 1:
                            result = {
                                "memberMatch": "ambiguous",
                                "member": None,
                                "candidates": [
                                    {
                                        "id": candidate["id"],
                                        "name": candidate["name"],
                                        "relationship": candidate["relationship"],
                                    }
                                    for candidate in candidates
                                ],
                                "policies": [],
                                "policyDocuments": [],
                                "totalCount": 0,
                                "truncated": False,
                            }
                        elif not candidates:
                            result = {
                                "memberMatch": "not_found",
                                "member": None,
                                "candidates": [],
                                "policies": [],
                                "policyDocuments": [],
                                "totalCount": 0,
                                "truncated": False,
                            }
                        else:
                            target = candidates[0]
                            result = query_member_policies(
                                POLICY_DATABASE,
                                target["name"],
                                member_id=target["id"],
                                limit=50,
                            )
                            result["resolvedRelationship"] = relationship
                            attach_policy_documents(result)
            else:
                log_tool_result(404, {"error": "未知的工具。"}, "UnknownTool")
                self.send_json(404, {"error": "未知的工具。"})
                return
            log_tool_result(200, result)
            self.send_json(200, {"sourceType": "structured_policy", **result})
        except (KeyError, ValueError, TypeError, PolicyValidationError) as error:
            if "log_tool_result" in locals():
                log_tool_result(400, {"error": str(error)}, type(error).__name__)
            self.send_json(400, {"error": str(error)})

    def chat(self) -> None:
        started = time.monotonic()
        principal = None
        principal_ref = None
        delegation = None
        try:
            body = self.read_json()
            message = str(body.get("message", "")).strip()
            session_id = str(body.get("sessionId", "default")).strip() or "default"
            if not message or len(message) > 4000:
                self.send_json(400, {"error": "消息必须为 1 到 4000 字。"})
                return
            secure_path = AUTH_ENABLED
            if secure_path:
                principal = self.session_user()
                if principal is None:
                    self.send_json(401, {"error": "登录状态已失效，请重新登录。"})
                    return
                try:
                    delegation = issue_delegation(principal, request_id.get() or "")
                except RuntimeError:
                    event(
                        logging.ERROR,
                        "agent.query.failed",
                        "Agent query delegation is not configured",
                        operation="baoview.query",
                        failure_reason="delegation_not_configured",
                        duration_ms=round((time.monotonic() - started) * 1000, 2),
                    )
                    self.send_json(503, {"error": "Agent 查询尚未正确配置。"})
                    return
                except ValueError:
                    event(
                        logging.ERROR,
                        "agent.query.failed",
                        "Agent query principal is invalid",
                        operation="baoview.query",
                        failure_reason="invalid_authenticated_principal",
                        duration_ms=round((time.monotonic() - started) * 1000, 2),
                    )
                    self.send_json(401, {"error": "登录状态已失效，请重新登录。"})
                    return
                principal_ref = principal_reference(principal["sub"])
            operation = "baoview.query" if secure_path else "query"
            event(
                logging.INFO,
                "agent.query.started",
                "Agent query started",
                operation=operation,
                **(
                    {
                        "principal_ref": principal_ref,
                        "role": principal["role"],
                        "family_match": principal["familyMatch"],
                    }
                    if secure_path
                    else {}
                ),
            )
            payload = json.dumps(
                {"prompt": message, "session_id": session_id},
                ensure_ascii=False,
            ).encode("utf-8")
            headers = {
                "Content-Type": "application/json",
                **({"X-Request-ID": request_id.get()} if request_id.get() else {}),
            }
            if secure_path:
                if (
                    len(FF_AGENT_SERVICE_TOKEN.encode("utf-8")) < 32
                    or not FF_AGENT_TOKEN
                    or hmac.compare_digest(FF_AGENT_SERVICE_TOKEN, FF_AGENT_TOKEN)
                ):
                    event(
                        logging.ERROR,
                        "agent.query.failed",
                        "Agent query service credentials are not configured",
                        operation=operation,
                        principal_ref=principal_ref,
                        failure_reason="service_credentials_not_configured",
                        duration_ms=round((time.monotonic() - started) * 1000, 2),
                    )
                    self.send_json(503, {"error": "Agent 查询尚未正确配置。"})
                    return
                headers["Authorization"] = f"Bearer {FF_AGENT_SERVICE_TOKEN}"
                headers["X-Baoview-Delegation"] = delegation
            request = Request(
                f"{AGENT_BASE_URL}{'/integrations/baoview/query' if secure_path else '/query'}",
                data=payload,
                headers=headers,
                method="POST",
            )
            with urlopen(request, timeout=90) as response:
                result = json.load(response)
            event(
                logging.INFO,
                "agent.query.completed",
                "Agent query completed",
                operation=operation,
                status="completed",
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                **({"principal_ref": principal_ref} if secure_path else {}),
            )
            self.send_json(200, {"message": result.get("response", ""), "sessionId": result.get("session_id", session_id), "usage": result.get("usage", {})})
        except PolicyValidationError as error:
            self.send_json(400, {"error": str(error)})
        except HTTPError as error:
            event(
                logging.ERROR,
                "agent.query.failed",
                "Agent query failed",
                operation="baoview.query" if AUTH_ENABLED else "query",
                status=error.code,
                failure_reason="upstream_http_error",
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                **({"principal_ref": principal_ref} if principal_ref else {}),
            )
            self.send_json(502, {"error": "Agent 请求失败。", "status": error.code})
        except (URLError, TimeoutError, OSError, json.JSONDecodeError):
            event(
                logging.ERROR,
                "agent.query.failed",
                "Agent query failed",
                operation="baoview.query" if AUTH_ENABLED else "query",
                status="failed",
                failure_reason="upstream_connection_or_response_error",
                duration_ms=round((time.monotonic() - started) * 1000, 2),
                **({"principal_ref": principal_ref} if principal_ref else {}),
            )
            self.send_json(502, {"error": "暂时无法连接 Agent 服务。"})

class AppServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Request exceptions have already been logged by the handler.
        pass


def main() -> None:
    configure_logging()
    validate_auth_config()
    initialize_cash_value_store(POLICY_DATABASE)
    if AUTH_ENABLED:
        initialize_member_roles(POLICY_DATABASE, ALLOWED_USERS)
    with tempfile.TemporaryDirectory(prefix="ff-pdfkit-") as temp_dir:
        LocalAppHandler.extractor = build_pdf_extractor(temp_dir)
        server = AppServer((HOST, PORT), LocalAppHandler)
        event(logging.INFO, "application.started", "Application started")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            event(logging.INFO, "application.stopped", "Application stopped")
        finally:
            server.server_close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        name = "database.connection.failed" if isinstance(error, sqlite3.Error) else "application.failed"
        event(logging.CRITICAL, name, "Application failed", exc_info=True)
        sys.exit(1)