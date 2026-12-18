"""Short-lived, request-scoped identity delegation for the Bookview Agent."""

import base64
import hashlib
import hmac
import json
import os
import time
import uuid


AGENT_READ_SCOPES = (
    "catalog:search",
    "collections:read",
    "reading-history:read",
    "recommendations:read",
)
_TOKEN_AUDIENCE = "bookview-agent-read"
_TOKEN_ISSUER = "bookview"
_TOKEN_TTL_SECONDS = 60


class DelegationError(ValueError):
    """Raised when a delegated principal capability is invalid."""


def _secret() -> bytes:
    value = os.getenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "")
    secret = value.encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError(
            "BOOKVIEW_AGENT_DELEGATION_SECRET must be at least 32 bytes."
        )
    for credential_name in (
        "BOOKVIEW_AGENT_TOKEN",
        "BOOKVIEW_AGENT_SERVICE_TOKEN",
        "BOOKVIEW_SESSION_SECRET",
    ):
        credential = os.getenv(credential_name, "").encode("utf-8")
        if credential and hmac.compare_digest(secret, credential):
            raise RuntimeError(
                "BOOKVIEW_AGENT_DELEGATION_SECRET must be a dedicated key."
            )
    return secret


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if _encode(decoded) != value:
        raise ValueError("Invalid capability encoding.")
    return decoded


def issue_principal_capability(
    member_id: str,
    is_guest: bool,
    request_id: str,
) -> str:
    """Sign the authenticated session principal for one Agent request."""
    if not isinstance(member_id, str) or not member_id or len(member_id) > 256:
        raise ValueError("Invalid Bookview principal.")
    if is_guest and member_id != "guest":
        raise ValueError("Invalid Bookview guest principal.")
    if not request_id or len(request_id) > 128:
        raise ValueError("Invalid request ID.")

    issued_at = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    claims = {
        "iss": _TOKEN_ISSUER,
        "aud": _TOKEN_AUDIENCE,
        "sub": member_id,
        "guest": is_guest,
        "rid": request_id,
        "iat": issued_at,
        "exp": issued_at + _TOKEN_TTL_SECONDS,
        "jti": uuid.uuid4().hex,
        "scope": list(AGENT_READ_SCOPES),
    }
    signing_input = (
        f"{_encode(json.dumps(header, separators=(',', ':')).encode())}."
        f"{_encode(json.dumps(claims, separators=(',', ':')).encode())}"
    )
    signature = hmac.new(
        _secret(), signing_input.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{signing_input}.{_encode(signature)}"


def verify_principal_capability(
    token: str,
    request_id: str,
    required_scope: str | None,
) -> dict:
    """Validate signature, audience, expiry, request binding, and read scope."""
    try:
        header_part, claims_part, signature_part = token.split(".")
        signing_input = f"{header_part}.{claims_part}"
        signature = _decode(signature_part)
        expected = hmac.new(
            _secret(), signing_input.encode("ascii"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(signature, expected):
            raise DelegationError("Invalid delegated principal.")

        header = json.loads(_decode(header_part))
        claims = json.loads(_decode(claims_part))
    except RuntimeError:
        raise
    except DelegationError:
        raise
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DelegationError("Invalid delegated principal.") from exc

    now = int(time.time())
    scopes = claims.get("scope")
    member_id = claims.get("sub")
    guest = claims.get("guest")
    issued_at = claims.get("iat")
    expires_at = claims.get("exp")
    if (
        header != {"alg": "HS256", "typ": "JWT"}
        or claims.get("iss") != _TOKEN_ISSUER
        or claims.get("aud") != _TOKEN_AUDIENCE
        or claims.get("rid") != request_id
        or not isinstance(member_id, str)
        or not member_id
        or len(member_id) > 256
        or not isinstance(guest, bool)
        or (guest and member_id != "guest")
        or not isinstance(issued_at, int)
        or not isinstance(expires_at, int)
        or issued_at > now + 5
        or expires_at <= now
        or expires_at - issued_at > _TOKEN_TTL_SECONDS
        or not isinstance(scopes, list)
        or any(scope not in AGENT_READ_SCOPES for scope in scopes)
        or (required_scope is not None and required_scope not in scopes)
    ):
        raise DelegationError("Invalid or insufficient delegated principal.")
    return {"member_id": member_id, "is_guest": guest, "scope": scopes}
