"""Configured service identities and request-bound delegation validation."""

import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid


_MAX_TOKEN_AGE_SECONDS = 300
_SERVICE_ID = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_READ_SCOPE = re.compile(r"^[a-z][a-z0-9.-]*\.read$")

_DEFAULT_SERVICES = {
    "baoview": {
        "service_token_env": "FF_AGENT_SERVICE_TOKEN",
        "delegation_secret_env": "FF_AGENT_DELEGATION_SECRET",
        "downstream_token_env": "FF_AGENT_TOKEN",
        "audience": "agent-starter",
        "scopes": ["baoview.read"],
        "query_scope": "baoview.read",
        "delegation_header": "X-Baoview-Delegation",
        "delegation_mode": "signed",
        "handler": "agent",
        "tool_context": "baoview",
    },
    "bookview": {
        "service_token_env": "BOOKVIEW_AGENT_SERVICE_TOKEN",
        "downstream_token_env": "BOOKVIEW_AGENT_TOKEN",
        "audience": "agent-starter",
        "scopes": ["bookview.read"],
        "query_scope": "bookview.read",
        "delegation_header": "X-Bookview-Delegation",
        "delegation_mode": "downstream",
        "handler": "bookview",
        "tool_context": "bookview",
    },
}


def trusted_services() -> dict:
    """Load operator-registered service policies, or the built-in integrations."""
    raw = os.getenv("AGENT_TRUSTED_SERVICES", "").strip()
    if not raw:
        return {key: dict(value) for key, value in _DEFAULT_SERVICES.items()}
    try:
        services = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("AGENT_TRUSTED_SERVICES is invalid JSON.") from exc
    if not isinstance(services, dict):
        raise RuntimeError("AGENT_TRUSTED_SERVICES must be an object.")
    registered = {key: dict(value) for key, value in _DEFAULT_SERVICES.items()}
    registered.update(services)
    for service_id, config in registered.items():
        if (
            not isinstance(service_id, str)
            or not _SERVICE_ID.fullmatch(service_id)
            or not isinstance(config, dict)
            or config.get("delegation_mode") not in {"signed", "downstream"}
            or config.get("handler") not in {"agent", "bookview"}
            or config.get("tool_context") not in {"generic", "baoview", "bookview"}
            or not isinstance(config.get("audience"), str)
            or not config["audience"]
            or not isinstance(config.get("scopes"), list)
            or not config["scopes"]
            or any(
                not isinstance(scope, str) or not _READ_SCOPE.fullmatch(scope)
                for scope in config["scopes"]
            )
            or config.get("query_scope") not in config.get("scopes", [])
            or not isinstance(config.get("delegation_header"), str)
            or not config["delegation_header"]
            or not isinstance(config.get("service_token_env"), str)
            or (
                config.get("tool_context") != "generic"
                and not isinstance(config.get("downstream_token_env"), str)
            )
            or (
                "downstream_token_env" in config
                and not isinstance(config["downstream_token_env"], str)
            )
            or (
                config["delegation_mode"] == "signed"
                and not isinstance(config.get("delegation_secret_env"), str)
            )
        ):
            raise RuntimeError(f"AGENT_TRUSTED_SERVICES has invalid policy for {service_id!r}.")
    return registered


def service_policy(service_id: str) -> dict:
    return trusted_services().get(service_id)


def authenticate_service(
    service_id: str,
    authorization: str,
    delegation: str,
    request_id: str,
    required_scope: str,
) -> tuple[dict, dict]:
    """Authenticate the registered caller and its request-bound principal."""
    policy = service_policy(service_id)
    if policy is None:
        raise ValueError("unregistered_service")
    service_token = os.getenv(policy["service_token_env"], "")
    downstream_token = os.getenv(policy.get("downstream_token_env", ""), "")
    signing_secret = os.getenv(policy.get("delegation_secret_env", ""), "")
    credentials = [service_token]
    if policy["tool_context"] != "generic":
        credentials.append(downstream_token)
    elif downstream_token:
        credentials.append(downstream_token)
    if policy["delegation_mode"] == "signed":
        credentials.append(signing_secret)
    if (
        any(len(value.encode("utf-8")) < 32 for value in credentials)
        or len(set(credentials)) != len(credentials)
    ):
        raise RuntimeError("service_credentials_not_configured")
    if not hmac.compare_digest(authorization, f"Bearer {service_token}"):
        raise ValueError("invalid_service_credential")
    if not isinstance(request_id, str):
        raise ValueError("invalid_request_id")
    if not _REQUEST_ID.fullmatch(request_id):
        raise ValueError("invalid_request_id")
    if policy["delegation_mode"] == "signed":
        try:
            if str(uuid.UUID(request_id)) != request_id:
                raise ValueError("invalid_request_id")
        except (ValueError, AttributeError) as exc:
            raise ValueError("invalid_request_id") from exc
    if not isinstance(delegation, str) or not delegation or len(delegation) > 4096:
        raise ValueError("invalid_delegation")

    if policy["delegation_mode"] == "downstream":
        return policy, {"sub": service_id, "scope": [required_scope]}

    claims = _verify_signed_delegation(
        delegation,
        request_id,
        service_id,
        policy,
        signing_secret,
        required_scope,
    )
    return policy, claims


def _verify_signed_delegation(token, request_id, service_id, policy, secret, required_scope):
    try:
        encoded, supplied_signature = token.split(".", 1)
        expected_signature = _b64url(
            hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(supplied_signature, expected_signature):
            raise ValueError("invalid_signature")
        payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_delegation") from exc

    required = {"iss", "aud", "scope", "request_id", "iat", "exp", "sub", "attributes"}
    now = int(time.time())
    scopes = payload.get("scope") if isinstance(payload, dict) else None
    if (
        not isinstance(payload, dict)
        or set(payload) != required
        or payload["iss"] != service_id
        or payload["aud"] != policy["audience"]
        or not isinstance(scopes, list)
        or not scopes
        or any(not isinstance(scope, str) for scope in scopes)
        or not set(scopes).issubset(set(policy["scopes"]))
        or required_scope not in scopes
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
        or not isinstance(payload["attributes"], dict)
    ):
        raise ValueError("invalid_delegation_claims")
    return payload


def principal_reference(subject: str) -> str:
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()[:16]


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


__all__ = ["authenticate_service", "principal_reference", "service_policy", "trusted_services"]
