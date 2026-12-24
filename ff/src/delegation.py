"""Short-lived request-bound delegation between FF and Agent."""

import base64
import hashlib
import hmac
import json
import os
import time
import uuid


_AUDIENCE = "agent-starter"
_ISSUER = "baoview"
_SCOPE = ["baoview.read"]
_MAX_TOKEN_AGE_SECONDS = 300


def issue_delegation(user: dict, request_id: str) -> str:
    if not isinstance(request_id, str) or str(uuid.UUID(request_id)) != request_id:
        raise ValueError("invalid_request_id")
    secret = os.getenv("FF_AGENT_DELEGATION_SECRET", "")
    service_token = os.getenv("FF_AGENT_SERVICE_TOKEN", "")
    tool_token = os.getenv("FF_AGENT_TOKEN", "")
    if (
        len(secret.encode("utf-8")) < 32
        or len(service_token.encode("utf-8")) < 32
        or len(tool_token.encode("utf-8")) < 32
        or hmac.compare_digest(service_token, tool_token)
        or secret in {service_token, tool_token}
    ):
        raise RuntimeError("delegation_not_configured")
    subject = user.get("sub")
    role = user.get("role")
    family_match = user.get("familyMatch")
    family_member = user.get("familyMember")
    member_id = family_member.get("id") if isinstance(family_member, dict) else None
    if (
        not isinstance(subject, str)
        or not subject
        or len(subject) > 256
        or role not in {"admin", "readonly"}
        or family_match not in {"matched", "unmatched", "ambiguous", "linked"}
        or (
            member_id is not None
            and (not isinstance(member_id, str) or not member_id or len(member_id) > 120)
        )
    ):
        raise ValueError("invalid_authenticated_principal")

    issued_at = int(time.time())
    payload = {
        "iss": _ISSUER,
        "aud": _AUDIENCE,
        "scope": _SCOPE,
        "request_id": request_id,
        "iat": issued_at,
        "exp": issued_at + _MAX_TOKEN_AGE_SECONDS,
        "sub": subject,
        "attributes": {
            "role": role,
            "family_match": family_match,
            "member_id": member_id,
        },
    }
    encoded = _b64url(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256
    ).digest()
    return f"{encoded}.{_b64url(signature)}"


def verify_delegation(token: str, request_id: str) -> dict:
    if not isinstance(token, str) or len(token) > 4096:
        raise ValueError("invalid_token")
    if not isinstance(request_id, str):
        raise ValueError("invalid_request_id")
    try:
        if str(uuid.UUID(request_id)) != request_id:
            raise ValueError("invalid_request_id")
    except (ValueError, AttributeError) as exc:
        raise ValueError("invalid_request_id") from exc

    secret = os.getenv("FF_AGENT_DELEGATION_SECRET", "")
    service_token = os.getenv("FF_AGENT_SERVICE_TOKEN", "")
    tool_token = os.getenv("FF_AGENT_TOKEN", "")
    if (
        len(secret.encode("utf-8")) < 32
        or len(service_token.encode("utf-8")) < 32
        or len(tool_token.encode("utf-8")) < 32
        or hmac.compare_digest(service_token, tool_token)
        or secret in {service_token, tool_token}
    ):
        raise RuntimeError("delegation_not_configured")
    try:
        encoded, supplied_signature = token.split(".", 1)
        expected_signature = _b64url(
            hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            raise ValueError("invalid_signature")
        payload = json.loads(
            base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        )
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_token") from exc

    required = {
        "iss", "aud", "scope", "request_id", "iat", "exp",
        "sub", "attributes",
    }
    now = int(time.time())
    if (
        not isinstance(payload, dict)
        or set(payload) != required
        or payload["iss"] != _ISSUER
        or payload["aud"] != _AUDIENCE
        or payload["scope"] != _SCOPE
        or payload["request_id"] != request_id
        or isinstance(payload["iat"], bool)
        or not isinstance(payload["iat"], int)
        or isinstance(payload["exp"], bool)
        or not isinstance(payload["exp"], int)
        or payload["iat"] > now + 30
        or payload["exp"] <= now
        or payload["exp"] <= payload["iat"]
        or payload["exp"] - payload["iat"] > _MAX_TOKEN_AGE_SECONDS
        or not isinstance(payload["sub"], str)
        or not payload["sub"]
        or len(payload["sub"]) > 256
        or (
            not isinstance(payload["attributes"], dict)
            or payload["attributes"].get("role") not in {"admin", "readonly"}
            or payload["attributes"].get("family_match") not in {
                "matched", "unmatched", "ambiguous", "linked",
            }
            or (
                payload["attributes"].get("member_id") is not None
                and (
                    not isinstance(payload["attributes"].get("member_id"), str)
                    or not payload["attributes"].get("member_id")
                    or len(payload["attributes"].get("member_id")) > 120
                )
            )
        )
    ):
        raise ValueError("invalid_claims")
    return payload


def principal_reference(subject: str) -> str:
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:16]


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


__all__ = ["issue_delegation", "principal_reference", "verify_delegation"]
