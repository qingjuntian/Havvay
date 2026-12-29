"""Bookview catalog API and Authentik OIDC integration."""

import hmac
import json
import logging
import os
import re
import secrets
import time
import unicodedata
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Callable, Literal, Optional
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

import httpx
from authlib.integrations.base_client import OAuthError
from authlib.integrations.httpx_client import AsyncOAuth2Client
from authlib.integrations.starlette_client import OAuth
from authlib.integrations.starlette_client.apps import StarletteOAuth2App
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from pydantic import BaseModel, Field, root_validator, validator
from starlette.middleware.sessions import SessionMiddleware

from . import store
from .agent_security import (
    DelegationError,
    issue_principal_capability,
    verify_principal_capability,
)
from .logging_config import configure_logging, log_event, request_id_context


def _api_docs_settings() -> dict[str, str | None]:
    enabled = os.getenv("BOOKVIEW_ENABLE_API_DOCS", "true").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    if enabled:
        return {
            "docs_url": "/docs",
            "redoc_url": "/redoc",
            "openapi_url": "/openapi.json",
        }
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


configure_logging()

app = FastAPI(title="书无忧", version="0.2.0", **_api_docs_settings())
logger = logging.getLogger("bookview")
MAX_COVER_IMAGE_BYTES = 5 * 1024 * 1024


@app.middleware("http")
async def request_logging_middleware(
    request: Request,
    call_next: Callable[[Request], Any],
) -> Response:
    incoming_request_id = request.headers.get("X-Request-ID", "")
    request_id = (
        incoming_request_id
        if re.fullmatch(r"[A-Za-z0-9._-]{1,128}", incoming_request_id)
        else uuid.uuid4().hex
    )
    request.state.request_id = request_id
    token = request_id_context.set(request_id)
    started_at = time.perf_counter()
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path)
    if request.url.path != "/health":
        log_event(
            logger,
            logging.INFO,
            "http.request.started",
            method=request.method,
            path=request.url.path,
            route=route_path,
        )
    try:
        try:
            response = await call_next(request)
        except Exception as exc:
            route = request.scope.get("route")
            log_event(
                logger,
                logging.ERROR,
                "http.request.exception",
                method=request.method,
                path=request.url.path,
                route=route_path,
                status_code=500,
                outcome="error",
                exception_type=type(exc).__name__,
                request_id=request_id,
                exc_info=(type(exc), exc, exc.__traceback__),
            )
            return PlainTextResponse(
                "Internal Server Error",
                status_code=500,
                headers={"X-Request-ID": request_id},
            )
        response.headers["X-Request-ID"] = request_id
        if request.url.path == "/api/agent/query" or request.url.path.startswith(
            "/api/internal/agent/"
        ) or request.url.path == "/api/internal/catalog/search":
            response.headers["Cache-Control"] = "no-store"
        if request.url.path != "/health":
            status_code = response.status_code
            level = (
                logging.ERROR
                if status_code >= 500
                else logging.WARNING
                if status_code in (401, 403, 429)
                else logging.INFO
            )
            log_event(
                logger,
                level,
                "http.request.completed",
                method=request.method,
                path=request.url.path,
                route=route_path,
                status_code=status_code,
                duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
                outcome="error" if status_code >= 400 else "success",
            )
        return response
    finally:
        request_id_context.reset(token)


app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("BOOKVIEW_SESSION_SECRET") or secrets.token_urlsafe(32),
    max_age=12 * 60 * 60,
    same_site="lax",
    https_only=True,
)


class StrictModel(BaseModel):
    class Config:
        extra = "forbid"


class AgentQueryRequest(StrictModel):
    prompt: str = Field(..., min_length=1, max_length=1000)

    @validator("prompt")
    def normalize_prompt(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("prompt must not be blank")
        return value


class CategoryCreate(StrictModel):
    name: str = Field(..., min_length=1, max_length=60)

    @validator("name")
    def normalize_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


class CategoryDelete(StrictModel):
    name: str = Field(..., min_length=1, max_length=60)
    replacement: str = Field(..., min_length=1, max_length=60)

    @validator("name", "replacement")
    def normalize_category_names(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("category names must not be blank")
        return value


def _validated_tanshu_cover_image_url(value: str) -> str:
        try:
            parts = urlsplit(value.strip())
            port = parts.port
        except ValueError as exc:
            raise ValueError("Invalid ISBN cover image URL.") from exc
        if (
            parts.scheme.lower() not in {"http", "https"}
            or parts.username
            or parts.password
            or port not in (None, 80, 443)
        ):
            raise ValueError("ISBN cover URL is outside the trusted image host.")
        hostname = parts.hostname or ""
        if hostname == TANSHU_IMAGE_HOST:
            if not parts.path.startswith("/isbn/"):
                raise ValueError("ISBN cover URL is outside the trusted image host.")
        elif hostname == TANSHU_PROXY_IMAGE_HOST:
            if not parts.path.startswith("/app2/isbn/"):
                raise ValueError("ISBN cover URL is outside the trusted image host.")
        else:
            raise ValueError("ISBN cover URL is outside the trusted image host.")
        return urlunsplit(
            ("https", hostname, parts.path, parts.query, "")
        )


class BookCreate(StrictModel):
    title: str = Field(..., min_length=1, max_length=250)
    authors: list[str] = Field(default_factory=list, max_items=20)
    categories: list[str] = Field(default_factory=list, max_items=20)
    description: str = Field("", max_length=199)
    douban_url: str = Field("", max_length=1000)
    cover_image_url: str = Field("", max_length=2000)
    sharing_level: Literal["family", "guest"] = "guest"

    @validator("title")
    def title_is_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("title must not be blank")
        return value

    @validator("authors")
    def normalize_authors(cls, values: list[str]) -> list[str]:
        authors = [value.strip() for value in values]
        if any(not name or len(name) > 200 for name in authors):
            raise ValueError("authors must be non-empty names of at most 200 characters")
        return list(dict.fromkeys(authors))

    @validator("categories")
    def normalize_categories(cls, values: list[str]) -> list[str]:
        categories = [value.strip() for value in values]
        if any(not value or len(value) > 60 for value in categories):
            raise ValueError("categories must be non-empty strings of at most 60 characters")
        return list(dict.fromkeys(categories))

    @validator("description")
    def clean_book_description(cls, value: str) -> str:
        return store.clean_description(value)

    @validator("douban_url")
    def trim_douban_url(cls, value: str) -> str:
        return value.strip()

    @validator("cover_image_url")
    def validate_cover_image_url(cls, value: str) -> str:
        return _validated_cover_image_url(value)

    @validator("douban_url")
    def validate_douban_url(cls, value: str) -> str:
        return _validated_douban_url(value)


class BookUpdate(StrictModel):
    title: Optional[str] = Field(None, min_length=1, max_length=250)
    authors: Optional[list[str]] = Field(None, max_items=20)
    categories: Optional[list[str]] = Field(None, max_items=20)
    description: Optional[str] = Field(None, max_length=199)
    douban_url: Optional[str] = Field(None, max_length=1000)
    sharing_level: Optional[Literal["family", "guest"]] = None

    @validator("title")
    def normalize_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("title must not be blank")
        return value

    @validator("authors")
    def normalize_authors(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        authors = [value.strip() for value in values]
        if any(not name or len(name) > 200 for name in authors):
            raise ValueError("authors must be non-empty names of at most 200 characters")
        return list(dict.fromkeys(authors))

    @validator("categories")
    def normalize_categories(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        categories = [value.strip() for value in values]
        if any(not value or len(value) > 60 for value in categories):
            raise ValueError("categories must be non-empty strings of at most 60 characters")
        return list(dict.fromkeys(categories))

    @validator("description")
    def clean_optional_book_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return store.clean_description(value)

    @validator("douban_url")
    def trim_optional_douban_url(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None

    @validator("douban_url")
    def validate_douban_url(cls, value: str | None) -> str | None:
        return _validated_douban_url(value) if value is not None else None


DOUBAN_BOOK_HOST = "book.douban.com"
COVER_IMAGE_HOST_PATTERN = re.compile(r"^img\d+\.doubanio\.com$", re.IGNORECASE)
TANSHU_API_URL = "https://api.tanshuapi.com/api/isbn_base/v1/index"
TANSHU_IMAGE_HOST = "static.tanshuapi.com"
TANSHU_PROXY_IMAGE_HOST = "static1.showapi.com"
TANSHU_IMAGE_REFERER = "https://www.tanshuapi.com/"


def _validated_douban_url(value: str) -> str:
    value = value.strip()
    if value:
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or parts.hostname != DOUBAN_BOOK_HOST
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
            or not parts.path.startswith("/subject/")
        ):
            raise ValueError("douban_url must be a Douban Books subject URL.")
    return value


def _validated_cover_image_url(value: str) -> str:
    value = value.strip()
    if value:
        value = value.strip()
        parts = urlsplit(value)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or not COVER_IMAGE_HOST_PATTERN.fullmatch(parts.hostname)
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            raise ValueError(
                "cover_image_url must use an HTTPS Douban image CDN URL."
            )
    return value


class BatchImportRecord(StrictModel):
    book_payload: BookCreate
    isbn: Optional[str] = Field(None, max_length=32)

    @root_validator(pre=True)
    def normalize_record(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        values = dict(values)
        if "book_payload" not in values:
            record = dict(values)
            isbn = record.pop("isbn", None)
            return {"book_payload": record, "isbn": isbn}
        book_payload = values.get("book_payload")
        if isinstance(book_payload, dict) and "isbn" in book_payload:
            book_payload = dict(book_payload)
            nested_isbn = book_payload.pop("isbn")
            values["book_payload"] = book_payload
            if not values.get("isbn"):
                values["isbn"] = nested_isbn
        return values

    @validator("isbn", pre=True)
    def normalize_isbn(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("isbn must be a string")
        value = value.strip()
        return value or None


class BatchImportRequest(StrictModel):
    books: list[BatchImportRecord] = Field(..., min_items=1, max_items=50)

    @root_validator(pre=True)
    def normalize_document(cls, values: Any) -> Any:
        if isinstance(values, list):
            return {"books": values}
        if not isinstance(values, dict):
            return values
        values = dict(values)
        if "books" in values:
            return values
        if "book_payload" in values or "title" in values:
            return {"books": [values]}
        return values


class ReadingFootprintCreate(StrictModel):
    event_type: Literal["purchase", "started", "finished", "reflection"]
    occurred_on: date
    purchase_story: str = Field("", max_length=2000)
    reflection: str = Field("", max_length=2000)
    sharing_level: Literal["self", "family", "guest"] = "self"

    @validator("purchase_story", "reflection")
    def trim_footprint_text(cls, value: str) -> str:
        return value.strip()

    @root_validator
    def validate_footprint_content(cls, values: dict) -> dict:
        event_type = values.get("event_type")
        if event_type == "reflection" and not values.get("reflection"):
            raise ValueError("A reflection footprint needs a reflection.")
        if event_type != "purchase" and values.get("purchase_story"):
            raise ValueError("Purchase stories can only be used for a purchase footprint.")
        if event_type != "reflection" and values.get("reflection"):
            raise ValueError("Reflection text can only be used for a reflection footprint.")
        return values


class ReadingStorySharingUpdate(StrictModel):
    sharing_level: Literal["self", "family", "guest"]


class ReadingCommentCreate(StrictModel):
    body: str = Field(..., min_length=1, max_length=2000)
    parent_comment_id: Optional[str] = Field(None, max_length=100)

    @validator("body")
    def trim_comment_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("A comment cannot be blank.")
        return value


class MessageClear(StrictModel):
    notification_ids: list[str] = Field(default_factory=list, max_items=500)


def _database_path() -> Path:
    configured = os.getenv("BOOKVIEW_DATABASE_PATH")
    return Path(configured) if configured else Path(__file__).resolve().parents[1] / "data" / "bookview-v2.sqlite3"


def _allowed_users() -> set[str]:
    return {
        email.strip().lower()
        for email in os.getenv("BOOKVIEW_OIDC_ALLOWED_USERS", "").split(",")
        if email.strip()
    }


OIDC_INTERNAL_ALLOWED_HOST = "auth.havvay.net"
OIDC_ENDPOINT_KEYS = (
    "authorization_endpoint",
    "token_endpoint",
    "jwks_uri",
    "userinfo_endpoint",
    "end_session_endpoint",
)


def _route_oidc_request(
    url: str,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str] | None]:
    internal_base_url = os.getenv("BOOKVIEW_OIDC_INTERNAL_BASE_URL", "").strip().rstrip("/")
    if not internal_base_url:
        return url, headers

    issuer = urlsplit(os.getenv("BOOKVIEW_OIDC_ISSUER", "").strip())
    endpoint = urlsplit(str(url))
    if (
        endpoint.scheme != "https"
        or (issuer.hostname or "").lower() != OIDC_INTERNAL_ALLOWED_HOST
        or (endpoint.hostname or "").lower() != OIDC_INTERNAL_ALLOWED_HOST
    ):
        return url, headers

    internal = urlsplit(internal_base_url)
    routed_url = urlunsplit((
        internal.scheme,
        internal.netloc,
        endpoint.path,
        endpoint.query,
        endpoint.fragment,
    ))

    routed_headers = dict(headers or {})
    routed_headers.update({
        "Host": OIDC_INTERNAL_ALLOWED_HOST,
        "X-Forwarded-Host": OIDC_INTERNAL_ALLOWED_HOST,
        "X-Forwarded-Proto": "https",
    })
    return routed_url, routed_headers


def _validate_oidc_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    issuer = os.getenv("BOOKVIEW_OIDC_ISSUER", "").strip()
    if metadata.get("issuer") != issuer:
        raise ValueError("OIDC issuer does not match the configured issuer.")

    issuer_netloc = urlsplit(issuer).netloc
    for key in OIDC_ENDPOINT_KEYS:
        endpoint_url = metadata.get(key)
        if endpoint_url is None and key in ("userinfo_endpoint", "end_session_endpoint"):
            continue
        if not isinstance(endpoint_url, str):
            raise ValueError("OIDC discovery contains an invalid endpoint.")
        endpoint = urlsplit(endpoint_url)
        if endpoint.scheme != "https" or endpoint.netloc != issuer_netloc:
            raise ValueError("OIDC discovery contains an invalid endpoint.")
    return metadata


class _BookviewOAuth2Client(AsyncOAuth2Client):
    async def request(self, method, url, **kwargs):
        routed_url, routed_headers = _route_oidc_request(
            str(url),
            kwargs.get("headers"),
        )
        if routed_headers is not None:
            kwargs["headers"] = routed_headers
        return await super().request(method, routed_url, **kwargs)


class _BookviewOIDCApp(StarletteOAuth2App):
    client_cls = _BookviewOAuth2Client

    async def load_server_metadata(self):
        metadata = await super().load_server_metadata()
        return _validate_oidc_metadata(metadata)


def _oidc_client():
    issuer = os.getenv("BOOKVIEW_OIDC_ISSUER", "").strip()
    client_id = os.getenv("BOOKVIEW_OIDC_CLIENT_ID", "").strip()
    client_secret = os.getenv("BOOKVIEW_OIDC_CLIENT_SECRET", "")
    redirect_uri = os.getenv("BOOKVIEW_OIDC_REDIRECT_URI", "").strip()
    session_secret = os.getenv("BOOKVIEW_SESSION_SECRET", "")
    internal_base_url = os.getenv("BOOKVIEW_OIDC_INTERNAL_BASE_URL", "").strip()
    if not all((issuer, client_id, client_secret, redirect_uri, session_secret)):
        raise HTTPException(
            status_code=503,
            detail="Authentik OIDC is not configured for Bookview.",
        )
    if (
        urlsplit(issuer).scheme != "https"
        or urlsplit(redirect_uri).scheme != "https"
        or not urlsplit(issuer).netloc
        or not urlsplit(redirect_uri).netloc
    ):
        raise HTTPException(
            status_code=503,
            detail="Bookview OIDC issuer and callback must use HTTPS URLs.",
        )
    if len(session_secret.encode("utf-8")) < 32:
        raise HTTPException(
            status_code=503,
            detail="BOOKVIEW_SESSION_SECRET must be at least 32 bytes.",
        )
    if internal_base_url:
        internal = urlsplit(internal_base_url)
        if (
            internal.scheme != "http"
            or not internal.hostname
            or internal.username
            or internal.password
            or internal.path not in ("", "/")
            or internal.query
            or internal.fragment
        ):
            raise HTTPException(
                status_code=503,
                detail=(
                    "BOOKVIEW_OIDC_INTERNAL_BASE_URL must be an internal HTTP "
                    "base URL without a path."
                ),
            )
    if not _allowed_users():
        raise HTTPException(
            status_code=503,
            detail="BOOKVIEW_OIDC_ALLOWED_USERS must contain at least one email.",
        )

    oauth = OAuth()
    oauth.register(
        name="authentik",
        client_cls=_BookviewOIDCApp,
        client_id=client_id,
        client_secret=client_secret,
        server_metadata_url=f"{issuer.rstrip('/')}/.well-known/openid-configuration",
        client_kwargs={
            "scope": "openid email profile",
            "code_challenge_method": "S256",
        },
    )
    return oauth.authentik


def _session_authenticated_user(request: Request, register_member: bool = True) -> dict:
    user = request.session.get("user")
    if not isinstance(user, dict) or not user.get("email"):
        log_event(
            logger,
            logging.WARNING,
            "auth.access.denied",
            reason="login_required",
        )
        raise HTTPException(status_code=401, detail="Authentik login is required.")
    email = str(user["email"]).strip().lower()
    if email not in _allowed_users():
        request.session.clear()
        log_event(
            logger,
            logging.WARNING,
            "auth.access.denied",
            reason="user_not_allowlisted",
        )
        raise HTTPException(status_code=403, detail="This account is not allowed to use Bookview.")
    member_id = str(user.get("sub") or email)
    if register_member:
        store.register_member(
            _database_path(),
            member_id,
            email,
            str(user.get("name") or email),
        )
    return user


def require_user(request: Request) -> dict:
    if request.session.get("guest_mode") is True:
        log_event(
            logger,
            logging.WARNING,
            "auth.access.denied",
            reason="guest_read_only",
        )
        raise HTTPException(status_code=403, detail="Guest access is read-only.")
    return _session_authenticated_user(request)


def require_reader(request: Request) -> dict:
    if request.session.get("guest_mode") is True:
        return {
            "sub": "guest",
            "name": "访客",
            "email": "",
            "guest": True,
        }
    user = require_user(request)
    return {**user, "guest": False}


def require_agent_query_reader(request: Request) -> dict:
    if request.session.get("guest_mode") is True:
        return {
            "sub": "guest",
            "name": "访客",
            "email": "",
            "guest": True,
        }
    return {**_session_authenticated_user(request, register_member=False), "guest": False}


def require_agent_token(authorization: str | None = Header(default=None)) -> None:
    expected = os.getenv("BOOKVIEW_AGENT_TOKEN", "")
    service_token = os.getenv("BOOKVIEW_AGENT_SERVICE_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Bookview Agent access is not configured.")
    if len(expected.encode("utf-8")) < 32:
        raise HTTPException(
            status_code=503,
            detail="BOOKVIEW_AGENT_TOKEN must be at least 32 bytes.",
        )
    if service_token and hmac.compare_digest(expected, service_token):
        raise HTTPException(
            status_code=503,
            detail="Bookview Agent service credentials must be distinct.",
        )
    if not authorization or not hmac.compare_digest(authorization, f"Bearer {expected}"):
        raise HTTPException(
            status_code=401,
            detail="Invalid service token.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_agent_principal(
    request: Request,
    delegation: str | None = Header(default=None, alias="X-Bookview-Delegation"),
    _: None = Depends(require_agent_token),
) -> dict:
    if not delegation:
        raise HTTPException(status_code=401, detail="Delegated principal is required.")
    try:
        return verify_principal_capability(
            delegation,
            request.state.request_id,
            required_scope=None,
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503, detail="Bookview Agent delegation is not configured."
        ) from exc
    except DelegationError as exc:
        raise HTTPException(status_code=401, detail="Invalid delegated principal.") from exc


def _require_agent_scope(principal: dict, scope: str) -> None:
    if scope not in principal["scope"]:
        raise HTTPException(status_code=403, detail="Delegated capability is insufficient.")


def _agent_service_url() -> str:
    value = os.getenv("BOOKVIEW_AGENT_SERVICE_URL", "").strip().rstrip("/")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise RuntimeError("BOOKVIEW_AGENT_SERVICE_URL is invalid.") from exc
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise RuntimeError("BOOKVIEW_AGENT_SERVICE_URL must be an HTTP(S) service root.")
    token = os.getenv("BOOKVIEW_AGENT_SERVICE_TOKEN", "")
    if len(token.encode("utf-8")) < 32:
        raise RuntimeError("BOOKVIEW_AGENT_SERVICE_TOKEN must be at least 32 bytes.")
    read_token = os.getenv("BOOKVIEW_AGENT_TOKEN", "")
    if (
        len(read_token.encode("utf-8")) < 32
        or hmac.compare_digest(token, read_token)
    ):
        raise RuntimeError("Bookview Agent service credentials must be distinct.")
    return value


async def _call_agent_service(prompt: str, request_id: str, delegation: str) -> dict:
    try:
        url = f"{_agent_service_url()}/bookview/query"
        token = os.environ["BOOKVIEW_AGENT_SERVICE_TOKEN"]
    except RuntimeError as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            error_type=type(exc).__name__,
            status="not_configured",
        )
        raise HTTPException(
            status_code=503, detail="Bookview Agent is not configured."
        ) from exc
    timeout = httpx.Timeout(connect=3.0, read=65.0, write=3.0, pool=3.0)
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = await client.post(
                url,
                json={"prompt": prompt},
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-Bookview-Delegation": delegation,
                    "X-Request-ID": request_id,
                },
            )
        response.raise_for_status()
        result = response.json()
    except httpx.TimeoutException as exc:
        log_event(
            logger,
            logging.WARNING,
            "agent.query.failed",
            error_type=type(exc).__name__,
            error_code="AGENT_TIMEOUT",
            stage="agent_service",
            status="timeout",
        )
        raise HTTPException(status_code=504, detail="Bookview Agent request timed out.") from exc
    except httpx.HTTPStatusError as exc:
        code = exc.response.headers.get("X-Bookview-Agent-Error-Code", "")
        stage = exc.response.headers.get("X-Bookview-Agent-Stage", "")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,47}", code):
            code = "AGENT_UPSTREAM_HTTP_ERROR"
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,47}", stage):
            stage = "agent_service"
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            error_type=type(exc).__name__,
            error_code=code,
            stage=stage,
            upstream_status=exc.response.status_code,
            status="upstream_error",
        )
        raise HTTPException(status_code=502, detail="Bookview Agent is unavailable.") from exc
    except (httpx.RequestError, ValueError) as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            error_type=type(exc).__name__,
            error_code="AGENT_UNAVAILABLE",
            stage="agent_service",
            status="upstream_error",
        )
        raise HTTPException(status_code=502, detail="Bookview Agent is unavailable.") from exc
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("response"), str)
        or len(result["response"]) > 10000
        or not isinstance(result.get("book_ids"), list)
    ):
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            error_type="InvalidAgentResponse",
            error_code="INVALID_AGENT_RESPONSE",
            stage="response_validation",
            status="upstream_error",
        )
        raise HTTPException(status_code=502, detail="Bookview Agent returned an invalid response.")
    return result


def _authorized_agent_sources(book_ids: list, is_guest: bool) -> list[dict]:
    sources = []
    for book_id in book_ids[:20]:
        if not isinstance(book_id, str) or not book_id.startswith("book-"):
            continue
        try:
            book = store.get_book(_database_path(), book_id, is_guest=is_guest)
        except store.BookNotFoundError:
            continue
        sources.append(
            {
                "id": book["id"],
                "title": book["title"],
                "authors": book["authors"],
            }
        )
    return sources


@app.on_event("startup")
def initialize_database() -> None:
    store.initialize_store(_database_path())
    log_event(
        logger,
        logging.INFO,
        "service.started",
        version=app.version,
        environment=os.getenv(
            "BOOKVIEW_ENVIRONMENT", os.getenv("ENV", "development")
        ),
    )


@app.on_event("shutdown")
def log_service_shutdown() -> None:
    log_event(logger, logging.INFO, "service.stopped")


@app.get("/", response_class=HTMLResponse)
def library_ui(request: Request) -> FileResponse:
    if request.query_params.get("guest") == "true":
        request.session.clear()
        request.session["guest_mode"] = True
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/favicon.svg", include_in_schema=False)
def favicon() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "favicon.svg", media_type="image/svg+xml")


@app.get("/demo", include_in_schema=False)
def legacy_demo_redirect() -> RedirectResponse:
    return RedirectResponse("/", status_code=308)


@app.get("/book-import-prompt", response_class=PlainTextResponse)
def book_import_prompt(_: dict = Depends(require_user)) -> str:
    prompt_path = Path(__file__).resolve().parents[1] / "BOOK_IMPORT_PROMPT.md"
    prompt = prompt_path.read_text(encoding="utf-8")
    categories = json.dumps(
        store.list_categories(_database_path()),
        ensure_ascii=False,
    )
    return prompt.replace("{{AVAILABLE_CATEGORIES_JSON}}", categories)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/auth/login")
async def login(request: Request):
    log_event(logger, logging.INFO, "auth.login.initiated")
    request.session.clear()
    client = _oidc_client()
    return await client.authorize_redirect(
        request,
        os.environ["BOOKVIEW_OIDC_REDIRECT_URI"],
    )


@app.get("/auth/callback")
async def callback(request: Request):
    client = _oidc_client()
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as exc:
        log_event(
            logger,
            logging.WARNING,
            "auth.login.failed",
            reason="provider_error",
        )
        raise HTTPException(status_code=400, detail="Authentik sign-in failed.") from exc

    userinfo = token.get("userinfo")
    if not isinstance(userinfo, dict):
        log_event(
            logger,
            logging.WARNING,
            "auth.login.failed",
            reason="missing_userinfo",
        )
        raise HTTPException(status_code=401, detail="Authentik did not return verified user information.")
    email = str(userinfo.get("email") or "").strip().lower()
    if (
        not email
        or userinfo.get("email_verified") is not True
        or email not in _allowed_users()
        or not userinfo.get("sub")
    ):
        log_event(
            logger,
            logging.WARNING,
            "auth.login.failed",
            reason="unverified_or_not_allowed",
        )
        raise HTTPException(status_code=403, detail="Authentik account is not verified or allowed.")

    request.session.clear()
    request.session["user"] = {
        "sub": str(userinfo["sub"]),
        "email": email,
        "name": str(userinfo.get("name") or email)[:120],
    }
    log_event(
        logger,
        logging.INFO,
        "auth.session.created",
        actor_id=str(userinfo["sub"]),
    )
    log_event(
        logger,
        logging.INFO,
        "auth.login.succeeded",
        actor_id=str(userinfo["sub"]),
    )
    return RedirectResponse("/", status_code=303)


@app.get("/auth/logout")
async def logout(request: Request):
    request.session.clear()
    log_event(logger, logging.INFO, "auth.logout")
    try:
        client = _oidc_client()
    except HTTPException as exc:
        if exc.status_code != 503:
            raise
        return RedirectResponse("/", status_code=303)

    metadata = await client.load_server_metadata()
    end_session_endpoint = metadata.get("end_session_endpoint")
    if not end_session_endpoint:
        return RedirectResponse("/", status_code=303)
    params = urlencode({
        "client_id": os.environ["BOOKVIEW_OIDC_CLIENT_ID"],
        "post_logout_redirect_uri": os.environ["BOOKVIEW_OIDC_REDIRECT_URI"].rsplit(
            "/auth/callback", 1
        )[0] + "/",
    })
    return RedirectResponse(f"{end_session_endpoint}?{params}", status_code=303)


def _date_fields(values: dict) -> dict:
    for field in ("occurred_on",):
        if values.get(field) is not None:
            values[field] = values[field].isoformat()
    return values


def _cover_image_suffix(content: bytes) -> str | None:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return None


class CoverDownloadError(ValueError):
    pass


def _download_validated_cover_image(
    url: str,
    validate_url: Callable[[str], str],
    source_name: str,
    referer: Optional[str] = None,
) -> tuple[bytes, str]:
    try:
        current_url = validate_url(url)
    except ValueError as exc:
        logger.warning("cover_download_rejected source=%s reason=invalid_url", source_name)
        raise CoverDownloadError(f"封面图片地址不属于允许的{source_name}。") from exc
    logger.info("cover_download_start source=%s", source_name)
    headers = {"User-Agent": "Bookview/1.0 cover downloader"}
    if referer:
        headers["Referer"] = referer
    try:
        with httpx.Client(
            timeout=httpx.Timeout(8.0, connect=3.0),
            follow_redirects=False,
            trust_env=False,
            headers=headers,
        ) as client:
            for redirect_count in range(4):
                with client.stream("GET", current_url) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get("location")
                        if not location or redirect_count == 3:
                            logger.warning(
                                "cover_download_rejected source=%s reason=invalid_redirect",
                                source_name,
                            )
                            raise CoverDownloadError("封面图片跳转无效或次数过多。")
                        try:
                            current_url = validate_url(urljoin(current_url, location))
                        except ValueError as exc:
                            logger.warning(
                                "cover_download_rejected source=%s reason=redirect_outside_allowlist",
                                source_name,
                            )
                            raise CoverDownloadError(
                                "封面图片跳转到了不允许的地址。"
                            ) from exc
                        continue

                    logger.info(
                        "cover_download_response source=%s status=%d",
                        source_name,
                        response.status_code,
                    )
                    response.raise_for_status()
                    content_type = response.headers.get(
                        "content-type", ""
                    ).split(";", 1)[0].strip().lower()
                    content_length = response.headers.get("content-length")
                    if content_length:
                        try:
                            if int(content_length) > MAX_COVER_IMAGE_BYTES:
                                logger.warning(
                                    "cover_download_rejected source=%s reason=declared_size_exceeded",
                                    source_name,
                                )
                                raise CoverDownloadError("封面图片超过 5 MiB。")
                        except ValueError as exc:
                            if isinstance(exc, CoverDownloadError):
                                raise

                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if len(content) + len(chunk) > MAX_COVER_IMAGE_BYTES:
                            logger.warning(
                                "cover_download_rejected source=%s reason=stream_size_exceeded",
                                source_name,
                            )
                            raise CoverDownloadError("封面图片超过 5 MiB。")
                        content.extend(chunk)
                suffix = _cover_image_suffix(bytes(content))
                if not suffix:
                    logger.warning(
                        "cover_download_rejected source=%s reason=invalid_image content_type=%s",
                        source_name,
                        content_type or "missing",
                    )
                    raise CoverDownloadError("封面图片格式不受支持。")
                detected_content_type = store.COVER_MEDIA_TYPES[suffix]
                if content_type != detected_content_type:
                    logger.warning(
                        "cover_download_content_type_mismatch source=%s declared=%s detected=%s",
                        source_name,
                        content_type or "missing",
                        detected_content_type,
                    )
                logger.info(
                    "cover_download_success source=%s format=%s bytes=%d",
                    source_name,
                    suffix,
                    len(content),
                )
                return bytes(content), suffix
    except CoverDownloadError:
        raise
    except httpx.TimeoutException as exc:
        logger.warning("cover_download_failed source=%s reason=timeout", source_name)
        raise CoverDownloadError("封面图片下载超时。") from exc
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "cover_download_failed source=%s reason=http_status status=%d",
            source_name,
            exc.response.status_code,
        )
        raise CoverDownloadError(f"无法从{source_name}下载封面。") from exc
    except httpx.HTTPError as exc:
        logger.warning(
            "cover_download_failed source=%s reason=request_error error_type=%s",
            source_name,
            type(exc).__name__,
        )
        raise CoverDownloadError(f"无法从{source_name}下载封面。") from exc
    raise CoverDownloadError("封面图片跳转无效或次数过多。")


def _download_cover_image(url: str) -> tuple[bytes, str]:
    return _download_validated_cover_image(
        url, _validated_cover_image_url, "豆瓣图片 CDN"
    )


def _download_tanshu_cover_image(url: str) -> tuple[bytes, str]:
    try:
        image_host = urlsplit(url.strip()).hostname
    except ValueError:
        image_host = None
    return _download_validated_cover_image(
        url,
        _validated_tanshu_cover_image_url,
        "探数图片服务",
        referer=TANSHU_IMAGE_REFERER if image_host == TANSHU_IMAGE_HOST else None,
    )


def _normalize_isbn13(value: str) -> str:
    compact = re.sub(r"[\s-]", "", value).upper()
    if len(compact) == 13 and compact.isdigit():
        check_digit = (
            10
            - sum(
                int(digit) * (1 if index % 2 == 0 else 3)
                for index, digit in enumerate(compact[:12])
            )
            % 10
        ) % 10
        return compact if check_digit == int(compact[-1]) else ""
    if (
        len(compact) == 10
        and compact[:9].isdigit()
        and (compact[-1].isdigit() or compact[-1] == "X")
    ):
        checksum = sum(
            (10 - index) * (10 if digit == "X" else int(digit))
            for index, digit in enumerate(compact)
        )
        if checksum % 11 != 0:
            return ""
        isbn13_base = f"978{compact[:9]}"
        check_digit = (
            10
            - sum(
                int(digit) * (1 if index % 2 == 0 else 3)
                for index, digit in enumerate(isbn13_base)
            )
            % 10
        ) % 10
        return f"{isbn13_base}{check_digit}"
    return ""


def _normalize_book_title_for_match(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(
        character
        for character in normalized
        if not character.isspace() and not unicodedata.category(character).startswith("P")
    )


def _lookup_tanshu_cover(isbn: str, book_title: str) -> tuple[bytes, str]:
    normalized_isbn = _normalize_isbn13(isbn)
    if not normalized_isbn:
        logger.warning("tanshu_cover_lookup_skipped reason=invalid_isbn")
        raise CoverDownloadError("ISBN 格式无效，未能查询封面。")
    api_key = os.getenv("BOOKVIEW_TANSHU_API_KEY", "").strip()
    if not api_key:
        logger.warning("tanshu_cover_lookup_skipped reason=api_key_missing")
        raise CoverDownloadError("未配置探数 ISBN API 密钥。")

    logger.info("tanshu_cover_lookup_start")
    try:
        with httpx.Client(
            timeout=httpx.Timeout(8.0, connect=3.0),
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": "Bookview/1.0 ISBN cover lookup"},
        ) as client:
            response = client.get(
                TANSHU_API_URL,
                params={"key": api_key, "isbn": normalized_isbn},
            )
            logger.info("tanshu_api_response status=%d", response.status_code)
            response.raise_for_status()
            payload = response.json()
    except httpx.TimeoutException as exc:
        logger.warning("tanshu_api_failed reason=timeout")
        raise CoverDownloadError("ISBN 封面查询超时。") from exc
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "tanshu_api_failed reason=http_status status=%d",
            exc.response.status_code,
        )
        raise CoverDownloadError("ISBN 封面查询失败。") from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning(
            "tanshu_api_failed reason=request_or_json_error error_type=%s",
            type(exc).__name__,
        )
        raise CoverDownloadError("ISBN 封面查询失败。") from exc

    if (
        not isinstance(payload, dict)
        or payload.get("code") != 1
        or not isinstance(payload.get("data"), dict)
    ):
        response_code = payload.get("code") if isinstance(payload, dict) else None
        logger.warning(
            "tanshu_api_failed reason=unexpected_response code=%r",
            response_code,
        )
        raise CoverDownloadError("ISBN 服务未能查询到这本书。")

    data = payload["data"]
    returned_isbn = data.get("isbn")
    if isinstance(returned_isbn, str) and returned_isbn.strip():
        if _normalize_isbn13(returned_isbn) != normalized_isbn:
            logger.warning("tanshu_api_failed reason=isbn_mismatch")
            raise CoverDownloadError("ISBN 服务返回了不同版本的书目。")
    returned_title = data.get("title")
    if (
        not isinstance(returned_title, str)
        or not _normalize_book_title_for_match(returned_title)
    ):
        logger.warning("tanshu_api_result reason=title_missing")
        raise CoverDownloadError("探数未返回可核对的书名，已跳过封面。")
    if _normalize_book_title_for_match(returned_title) != _normalize_book_title_for_match(
        book_title
    ):
        logger.warning("tanshu_api_result reason=title_mismatch")
        raise CoverDownloadError("探数返回的书名与导入书名不一致，已跳过封面。")
    logger.info("tanshu_api_result title_match=true")
    image_url = data.get("img")
    if not isinstance(image_url, str) or not image_url.strip():
        logger.warning("tanshu_api_result cover_url_present=false")
        raise CoverDownloadError("ISBN 服务没有返回封面图片。")
    logger.info("tanshu_api_result cover_url_present=true")
    return _download_tanshu_cover_image(image_url)


@app.post("/api/books", status_code=201)
def post_book(payload: BookCreate, user: dict = Depends(require_user)) -> dict:
    values = payload.dict()
    cover_url = values.pop("cover_image_url")
    try:
        database_path = _database_path()
        book = store.create_book(database_path, values)
    except store.DuplicateBookError as exc:
        raise HTTPException(
            status_code=409,
            detail="A book with this title and author already exists.",
        ) from exc
    if cover_url:
        try:
            content, suffix = _download_cover_image(cover_url)
            book = store.save_book_cover(database_path, book["id"], content, suffix)
        except CoverDownloadError as exc:
            book["cover_warning"] = str(exc)
    log_event(
        logger,
        logging.INFO,
        "book.created",
        actor_id=str(user.get("sub") or ""),
        resource_id=str(book["id"]),
        sharing_level=values["sharing_level"],
        cover_requested=bool(cover_url),
    )
    return book


@app.post("/api/books/import")
def import_books(
    payload: BatchImportRequest,
    user: dict = Depends(require_user),
) -> dict:
    results = []
    seen = set()
    database_path = _database_path()
    for index, item in enumerate(payload.books, start=1):
        book_payload = item.book_payload.dict()
        duplicate_key = store.book_dedupe_key(
            book_payload["title"], book_payload["authors"]
        )
        existing = store.find_duplicate_book(
            database_path, book_payload["title"], book_payload["authors"]
        )
        if duplicate_key in seen or existing is not None:
            logger.info("book_import_cover_skipped item=%d reason=duplicate", index)
            results.append({
                "index": index,
                "status": "skipped",
                "title": book_payload["title"],
                "book_id": existing["id"] if existing else None,
                "message": "书名和作者已存在，未重复导入。",
            })
            continue
        seen.add(duplicate_key)
        cover_url = book_payload.pop("cover_image_url")
        isbn = item.isbn or ""
        try:
            book = store.create_book(database_path, book_payload)
        except store.DuplicateBookError:
            existing = store.find_duplicate_book(
                database_path, book_payload["title"], book_payload["authors"]
            )
            results.append({
                "index": index,
                "status": "skipped",
                "title": book_payload["title"],
                "book_id": existing["id"] if existing else None,
                "message": "书名和作者已存在，未重复导入。",
            })
            continue

        cover_warning = ""
        cover_saved = False
        if cover_url:
            logger.info("book_import_cover_attempt item=%d source=douban", index)
            try:
                content, suffix = _download_cover_image(cover_url)
                book = store.save_book_cover(database_path, book["id"], content, suffix)
                cover_saved = True
            except CoverDownloadError as exc:
                logger.warning(
                    "book_import_cover_failed item=%d source=douban reason=%s",
                    index,
                    exc,
                )
                cover_warning = str(exc)
        if isbn and not cover_saved:
            logger.info("book_import_cover_attempt item=%d source=tanshu", index)
            try:
                content, suffix = _lookup_tanshu_cover(isbn, book["title"])
                book = store.save_book_cover(database_path, book["id"], content, suffix)
                cover_saved = True
                cover_warning = ""
            except CoverDownloadError as exc:
                logger.warning(
                    "book_import_cover_failed item=%d source=tanshu reason=%s",
                    index,
                    exc,
                )
                cover_warning = str(exc)
        if cover_saved:
            logger.info("book_import_cover_saved item=%d", index)
        elif not cover_warning:
            logger.info("book_import_cover_missing item=%d reason=no_source", index)
        results.append({
            "index": index,
            "status": "imported",
            "title": book["title"],
            "book_id": book["id"],
            "cover_warning": cover_warning,
            "message": f"已导入。{cover_warning}" if cover_warning else "已导入。",
        })
    result = {
        "total": len(results),
        "imported": sum(result["status"] == "imported" for result in results),
        "skipped": sum(result["status"] == "skipped" for result in results),
        "results": results,
    }
    log_event(
        logger,
        logging.INFO,
        "book.import.completed",
        actor_id=str(user.get("sub") or ""),
        total=result["total"],
        imported=result["imported"],
        skipped=result["skipped"],
    )
    return result


@app.post("/api/books/import/preview")
def preview_book_import(
    payload: BatchImportRequest,
    _: dict = Depends(require_user),
) -> dict:
    seen = set()
    results = []
    database_path = _database_path()
    for index, item in enumerate(payload.books, start=1):
        book = item.book_payload
        duplicate_key = store.book_dedupe_key(book.title, book.authors)
        existing = store.find_duplicate_book(database_path, book.title, book.authors)
        duplicate_in_file = duplicate_key in seen
        seen.add(duplicate_key)
        results.append({
            "index": index,
            "title": book.title,
            "authors": book.authors,
            "categories": book.categories,
            "has_cover": bool(book.cover_image_url),
            "cover_lookup_pending": bool(item.isbn and not book.cover_image_url),
            "already_exists": existing is not None,
            "duplicate_in_file": duplicate_in_file,
        })
    return {"total": len(results), "results": results}


@app.get("/api/books")
def get_books(
    query: str = Query("", max_length=250),
    category: Optional[str] = Query(None, max_length=60),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_reader),
) -> list[dict]:
    return store.list_books(
        _database_path(),
        query,
        category,
        limit,
        offset,
        include_readers=True,
        is_guest=user["guest"],
        member_id=user["sub"],
    )


@app.get("/api/books/{book_id}")
def get_book(book_id: str, user: dict = Depends(require_reader)) -> dict:
    try:
        return store.get_book(_database_path(), book_id, is_guest=user["guest"])
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc


@app.delete("/api/books/{book_id}")
def delete_book(book_id: str, user: dict = Depends(require_user)) -> dict:
    try:
        store.delete_book(_database_path(), book_id)
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    log_event(
        logger,
        logging.INFO,
        "book.deleted",
        actor_id=str(user.get("sub") or ""),
        resource_id=book_id,
    )
    return {"id": book_id, "deleted": True}


@app.get("/api/me")
def get_current_user(user: dict = Depends(require_reader)) -> dict:
    return {
        "sub": str(user.get("sub") or user["email"]),
        "name": str(user.get("name") or user["email"] or "访客"),
        "email": str(user.get("email") or ""),
        "guest": user["guest"],
    }


@app.post("/api/agent/query")
async def query_bookview_agent(
    payload: AgentQueryRequest,
    request: Request,
    response: Response,
    user: dict = Depends(require_agent_query_reader),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    started_at = time.perf_counter()
    request_id = request.state.request_id
    log_event(
        logger,
        logging.INFO,
        "agent.query.started",
        query=payload.prompt,
    )
    try:
        delegation = issue_principal_capability(
            str(user.get("sub") or user.get("email") or ""),
            bool(user["guest"]),
            request_id,
        )
    except RuntimeError as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            error_type=type(exc).__name__,
            status="not_configured",
        )
        raise HTTPException(
            status_code=503, detail="Bookview Agent delegation is not configured."
        ) from exc
    result = await _call_agent_service(payload.prompt, request_id, delegation)
    agent_book_id_count = len(result["book_ids"])
    sources = _authorized_agent_sources(result["book_ids"], user["guest"])
    source_resolved_count = len(sources)
    completion_fields = {
        "duration_ms": round((time.perf_counter() - started_at) * 1000, 2),
        "result_count": source_resolved_count,
        "agent_book_id_count": agent_book_id_count,
        "source_resolved_count": source_resolved_count,
        "source_filtered_count": agent_book_id_count - source_resolved_count,
        "response_chars": len(result["response"]),
        "status": "success",
    }
    environment = os.getenv(
        "BOOKVIEW_ENVIRONMENT", os.getenv("ENV", "development")
    ).strip().lower()
    if environment == "development":
        completion_fields["response_preview"] = result["response"][:160]
    log_event(
        logger,
        logging.INFO,
        "agent.query.completed",
        **completion_fields,
    )
    return {
        "response": result["response"],
        "sources": sources,
        "request_id": request_id,
    }


@app.get("/api/statistics/annual")
def get_annual_statistics(
    year: Optional[int] = Query(default=None, ge=1900),
    user: dict = Depends(require_user),
) -> dict:
    current_year = date.today().year
    requested_year = current_year if year is None else year
    if requested_year > current_year:
        raise HTTPException(status_code=422, detail="Year cannot be in the future.")
    member_id = str(user.get("sub") or user["email"])
    return store.annual_statistics(_database_path(), requested_year, member_id)


@app.get("/api/statistics/categories")
def get_category_distribution(user: dict = Depends(require_reader)) -> dict:
    return store.category_distribution(
        _database_path(),
        is_guest=user["guest"],
        member_id=str(user.get("sub") or user.get("email") or ""),
    )


@app.post("/api/books/{book_id}/cover")
async def upload_book_cover(
    book_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(require_user),
) -> dict:
    started_at = time.perf_counter()
    log_event(
        logger,
        logging.INFO,
        "book.cover.upload.started",
        actor_id=str(user.get("sub") or ""),
        resource_id=book_id,
    )
    try:
        try:
            content = await file.read(MAX_COVER_IMAGE_BYTES + 1)
        finally:
            await file.close()
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "book.cover.upload.failed",
            actor_id=str(user.get("sub") or ""),
            resource_id=book_id,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type=type(exc).__name__,
        )
        raise
    if len(content) > MAX_COVER_IMAGE_BYTES:
        log_event(
            logger,
            logging.WARNING,
            "book.cover.upload.failed",
            actor_id=str(user.get("sub") or ""),
            resource_id=book_id,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type="CoverTooLarge",
        )
        raise HTTPException(status_code=413, detail="Cover image must be at most 5 MiB.")
    suffix = _cover_image_suffix(content)
    if suffix is None:
        log_event(
            logger,
            logging.WARNING,
            "book.cover.upload.failed",
            actor_id=str(user.get("sub") or ""),
            resource_id=book_id,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type="UnsupportedImageFormat",
        )
        raise HTTPException(
            status_code=415,
            detail="Cover must be a PNG, JPEG, GIF, or WebP image.",
        )
    try:
        book = store.save_book_cover(_database_path(), book_id, content, suffix)
    except store.BookNotFoundError as exc:
        log_event(
            logger,
            logging.WARNING,
            "book.cover.upload.failed",
            actor_id=str(user.get("sub") or ""),
            resource_id=book_id,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "book.cover.upload.failed",
            actor_id=str(user.get("sub") or ""),
            resource_id=book_id,
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type=type(exc).__name__,
        )
        raise
    log_event(
        logger,
        logging.INFO,
        "book.cover.upload.completed",
        actor_id=str(user.get("sub") or ""),
        resource_id=book_id,
        image_format=suffix.lstrip("."),
        byte_count=len(content),
        duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
    )
    return book


@app.get("/api/books/{book_id}/cover/image")
def get_book_cover(book_id: str, user: dict = Depends(require_reader)):
    try:
        path, media_type = store.get_book_cover(
            _database_path(), book_id, is_guest=user["guest"]
        )
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book cover not found.") from exc
    return FileResponse(
        path,
        media_type=media_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.delete("/api/books/{book_id}/cover")
def delete_book_cover(book_id: str, user: dict = Depends(require_user)) -> dict:
    try:
        result = store.remove_book_cover(_database_path(), book_id)
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    log_event(
        logger,
        logging.INFO,
        "book.cover.deleted",
        actor_id=str(user.get("sub") or ""),
        resource_id=book_id,
    )
    return result


@app.get("/api/books/{book_id}/reading-footprints")
def get_reading_footprints(
    book_id: str, user: dict = Depends(require_reader)
) -> list[dict]:
    try:
        return store.list_reading_footprints(
            _database_path(),
            book_id,
            is_guest=user["guest"],
            member_id=user["sub"],
        )
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc


@app.get("/api/reading-stories")
def get_reading_stories(
    query: str = Query("", max_length=250),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_reader),
) -> dict:
    return store.list_reading_stories(
        _database_path(),
        query,
        limit,
        offset,
        is_guest=user["guest"],
        member_id=user["sub"],
    )


@app.get("/api/reading-stories/{story_id}/comments")
def get_story_comments(
    story_id: str, user: dict = Depends(require_reader)
) -> list[dict]:
    try:
        return store.list_story_comments(
            _database_path(),
            story_id,
            str(user.get("sub") or user.get("email") or "guest"),
            is_guest=user["guest"],
        )
    except store.ReadingStoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reading story not found.") from exc


@app.post("/api/reading-stories/{story_id}/comments", status_code=201)
def post_story_comment(
    story_id: str,
    payload: ReadingCommentCreate,
    user: dict = Depends(require_user),
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        comment = store.create_story_comment(
            _database_path(),
            story_id,
            member_id,
            member_name,
            payload.body,
            payload.parent_comment_id,
        )
    except store.ReadingStoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reading story not found.") from exc
    except store.ReadingCommentNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Parent comment not found.") from exc
    log_event(
        logger,
        logging.INFO,
        "story.comment.created",
        actor_id=str(user.get("sub") or ""),
        story_id=story_id,
        comment_id=str(comment["id"]),
        is_reply=payload.parent_comment_id is not None,
    )
    return comment


@app.put("/api/reading-stories/{story_id}/like")
def like_reading_story(
    story_id: str, user: dict = Depends(require_user)
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        store.set_story_like(
            _database_path(), story_id, member_id, member_name, True
        )
        log_event(
            logger,
            logging.INFO,
            "story.like.set",
            actor_id=str(user.get("sub") or ""),
            story_id=story_id,
            liked=True,
        )
        return {"liked": True}
    except store.ReadingStoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reading story not found.") from exc


@app.delete("/api/reading-stories/{story_id}/like")
def unlike_reading_story(
    story_id: str, user: dict = Depends(require_user)
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        store.set_story_like(
            _database_path(), story_id, member_id, member_name, False
        )
        log_event(
            logger,
            logging.INFO,
            "story.like.set",
            actor_id=str(user.get("sub") or ""),
            story_id=story_id,
            liked=False,
        )
        return {"liked": False}
    except store.ReadingStoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reading story not found.") from exc


@app.put("/api/reading-comments/{comment_id}/like")
def like_reading_comment(
    comment_id: str, user: dict = Depends(require_user)
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        store.set_comment_like(
            _database_path(), comment_id, member_id, member_name, True
        )
        log_event(
            logger,
            logging.INFO,
            "comment.like.set",
            actor_id=str(user.get("sub") or ""),
            comment_id=comment_id,
            liked=True,
        )
        return {"liked": True}
    except store.ReadingCommentNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Comment not found.") from exc


@app.delete("/api/reading-comments/{comment_id}/like")
def unlike_reading_comment(
    comment_id: str, user: dict = Depends(require_user)
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        store.set_comment_like(
            _database_path(), comment_id, member_id, member_name, False
        )
        log_event(
            logger,
            logging.INFO,
            "comment.like.set",
            actor_id=str(user.get("sub") or ""),
            comment_id=comment_id,
            liked=False,
        )
        return {"liked": False}
    except store.ReadingCommentNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Comment not found.") from exc


@app.get("/api/messages/count")
def get_unread_message_count(user: dict = Depends(require_user)) -> dict:
    recipient_id = str(user["email"]).strip().lower()
    return {"count": store.count_notifications(_database_path(), recipient_id)}


@app.get("/api/messages")
def get_messages(user: dict = Depends(require_user)) -> list[dict]:
    recipient_id = str(user["email"]).strip().lower()
    return store.list_notifications(_database_path(), recipient_id)


@app.post("/api/messages/clear")
def clear_messages(
    payload: MessageClear, user: dict = Depends(require_user)
) -> dict:
    recipient_id = str(user["email"]).strip().lower()
    deleted = store.clear_notifications(
        _database_path(), recipient_id, payload.notification_ids
    )
    return {"deleted": deleted}


@app.post("/api/books/{book_id}/reading-footprints", status_code=201)
def post_reading_footprint(
    book_id: str,
    payload: ReadingFootprintCreate,
    user: dict = Depends(require_user),
) -> dict:
    email = str(user["email"]).strip().lower()
    member_id = str(user.get("sub") or email)
    member_name = str(user.get("name") or email).strip()[:120] or email
    try:
        values = _date_fields(payload.dict())
        footprint = store.create_reading_footprint(
            _database_path(),
            book_id,
            member_id,
            member_name,
            values,
            _allowed_users(),
        )
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    log_event(
        logger,
        logging.INFO,
        "reading_story.created",
        actor_id=str(user.get("sub") or ""),
        book_id=book_id,
        story_id=str(footprint["id"]),
        sharing_level=footprint["sharing_level"],
    )
    return footprint


@app.patch("/api/books/{book_id}/reading-footprints/{footprint_id}")
def patch_reading_story_sharing(
    book_id: str,
    footprint_id: str,
    payload: ReadingStorySharingUpdate,
    user: dict = Depends(require_user),
) -> dict:
    try:
        updated = store.update_reading_footprint_sharing_level(
            _database_path(),
            book_id,
            footprint_id,
            payload.sharing_level,
            str(user.get("sub") or user.get("email") or ""),
            str(user.get("name") or user.get("email") or "")[:120],
            _allowed_users(),
        )
        log_event(
            logger,
            logging.INFO,
            "reading_story.sharing_updated",
            actor_id=str(user.get("sub") or ""),
            book_id=book_id,
            story_id=str(updated["id"]),
            sharing_level=str(updated["sharing_level"]),
        )
        return {"id": updated["id"], "sharing_level": updated["sharing_level"]}
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Reading story not found.") from exc


@app.patch("/api/books/{book_id}")
def patch_book(
    book_id: str,
    payload: BookUpdate,
    user: dict = Depends(require_user),
) -> dict:
    try:
        book = store.update_book(
            _database_path(),
            book_id,
            payload.dict(exclude_unset=True),
        )
    except store.BookNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Book not found.") from exc
    except store.DuplicateBookError as exc:
        raise HTTPException(
            status_code=409,
            detail="A book with this title and author already exists.",
        ) from exc
    log_event(
        logger,
        logging.INFO,
        "book.updated",
        actor_id=str(user.get("sub") or ""),
        resource_id=book_id,
        updated_fields=sorted(payload.dict(exclude_unset=True).keys()),
    )
    return book


@app.get("/api/categories")
def get_categories(user: dict = Depends(require_reader)) -> list[str]:
    return store.list_categories(_database_path(), is_guest=user["guest"])


@app.post("/api/categories", status_code=201)
def create_category(
    payload: CategoryCreate,
    _: dict = Depends(require_user),
) -> list[str]:
    try:
        return store.add_category(_database_path(), payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.delete("/api/categories")
def remove_category(
    payload: CategoryDelete,
    _: dict = Depends(require_user),
) -> list[str]:
    try:
        return store.delete_category(
            _database_path(),
            payload.name,
            payload.replacement,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/catalog/search")
def search_catalog(
    query: str = Query("", max_length=250),
    limit: int = Query(50, ge=1, le=100),
    user: dict = Depends(require_reader),
) -> list[dict]:
    return store.list_books(
        _database_path(),
        query,
        None,
        limit,
        is_guest=user["guest"],
        member_id=user["sub"],
    )


@app.get("/api/internal/catalog/search")
def search_catalog_for_agent(
    query: str = Query("", max_length=250),
    category: Optional[str] = Query(None, max_length=60),
    limit: int = Query(20, ge=1, le=50),
    principal: dict = Depends(require_agent_principal),
) -> list[dict]:
    _require_agent_scope(principal, "catalog:search")
    started_at = time.perf_counter()
    log_event(logger, logging.INFO, "agent.query.started")
    try:
        books = store.list_books(
            _database_path(),
            query,
            category,
            limit,
            is_guest=principal["is_guest"],
            member_id=principal["member_id"],
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.query.failed",
            duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
            error_type=type(exc).__name__,
        )
        raise HTTPException(
            status_code=502, detail="Bookview catalog search failed."
        ) from exc
    log_event(
        logger,
        logging.INFO,
        "agent.query.completed",
        duration_ms=round((time.perf_counter() - started_at) * 1000, 2),
        result_count=len(books),
        status="success",
    )
    return [
        {
            "id": book["id"],
            "title": book["title"],
            "authors": book["authors"],
            "categories": book["categories"],
            "description": book["description"],
        }
        for book in books
    ]


@app.get("/api/internal/agent/collections")
def read_agent_collections(
    include_activity: bool = Query(default=False),
    principal: dict = Depends(require_agent_principal),
) -> dict:
    _require_agent_scope(principal, "collections:read")
    try:
        return store.category_distribution(
            _database_path(),
            is_guest=principal["is_guest"],
            member_id=principal["member_id"],
            include_activity=include_activity,
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.read.failed",
            capability="collections",
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="Bookview collection analysis failed.") from exc


@app.get("/api/internal/agent/categories")
def read_agent_categories(
    principal: dict = Depends(require_agent_principal),
) -> list[str]:
    _require_agent_scope(principal, "collections:read")
    try:
        return store.list_categories(
            _database_path(),
            is_guest=principal["is_guest"],
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.read.failed",
            capability="categories",
            error_type=type(exc).__name__,
        )
        raise HTTPException(
            status_code=502, detail="Bookview categories are unavailable."
        ) from exc


@app.get("/api/internal/agent/reading-history")
def read_agent_history(
    limit: int = Query(20, ge=1, le=20),
    principal: dict = Depends(require_agent_principal),
) -> dict:
    _require_agent_scope(principal, "reading-history:read")
    try:
        return store.list_member_reading_history(
            _database_path(),
            None if principal["is_guest"] else principal["member_id"],
            limit,
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.read.failed",
            capability="reading_history",
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="Bookview reading history is unavailable.") from exc


@app.get("/api/internal/agent/recommendations")
def read_agent_recommendations(
    limit: int = Query(20, ge=1, le=20),
    principal: dict = Depends(require_agent_principal),
) -> dict:
    _require_agent_scope(principal, "recommendations:read")
    try:
        return store.recommendation_candidates(
            _database_path(),
            limit,
            is_guest=principal["is_guest"],
            member_id=principal["member_id"],
        )
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "agent.read.failed",
            capability="recommendations",
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=502, detail="Bookview recommendations are unavailable.") from exc
