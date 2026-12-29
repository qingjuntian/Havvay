import base64
import hashlib
import hmac
import io
import json
from pathlib import Path
import pytest
from auth_store import ensure_auth_user, initialize_member_roles
from member_store import create_member, get_member, update_member
from policy_store import create_policy

import sys
import time
from types import SimpleNamespace
from urllib.error import HTTPError
import uuid

import server
from document_store import (
    create_document,
    document_path,
    get_document,
    set_index_status,
    set_policy_documents,
)


class FakeHandler(server.LocalAppHandler):
    def __init__(self, body, headers=None):
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.headers = {"Content-Length": str(len(encoded)), **(headers or {})}
        self.rfile = io.BytesIO(encoded)
        self.responses = []
        self.redirects = []

    def send_json(self, status, data, headers=None):
        self.responses.append((status, data))
        self.response_headers = headers or []

    def send_redirect(self, location, cookies=None):
        self.redirects.append((location, cookies or []))


def _delegated_tool_headers(
    monkeypatch, request_id, *, family_match="unmatched", member_id=None,
):
    service_token = "service-" + "s" * 40
    tool_token = "tool-" + "t" * 40
    delegation_secret = "delegation-" + "d" * 40
    monkeypatch.setattr(server, "FF_AGENT_SERVICE_TOKEN", service_token)
    monkeypatch.setattr(server, "FF_AGENT_TOKEN", tool_token)
    monkeypatch.setattr(server, "FF_AGENT_DELEGATION_SECRET", delegation_secret)
    monkeypatch.setenv("FF_AGENT_SERVICE_TOKEN", service_token)
    monkeypatch.setenv("FF_AGENT_TOKEN", tool_token)
    monkeypatch.setenv("FF_AGENT_DELEGATION_SECRET", delegation_secret)
    delegation = server.issue_delegation(
        {
            "sub": "test-subject",
            "role": "readonly",
            "familyMatch": family_match,
            "familyMember": {"id": member_id, "name": "林先生"} if member_id else None,
        },
        request_id,
    )
    return {
        "Authorization": f"Bearer {tool_token}",
        "X-Baoview-Delegation": delegation,
        "X-Request-ID": request_id,
    }


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_admin_can_change_member_role_through_member_record(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: {
        "sub": "alice", "email": "alice@example.com", "name": "Alice", "role": "admin",
    })
    create_member(database, {
        "id": "bob", "name": "Bob", "email": "bob@example.com",
        "birthDate": "1990-01-01",
    })

    update_handler = FakeHandler({"member": {"role": "admin"}}, headers={"Origin": "https://ff.example"})
    update_handler.path = "/api/members/bob"
    update_handler.do_PUT()

    assert update_handler.responses[0][0] == 200
    assert update_handler.responses[0][1]["member"]["role"] == "admin"
    assert get_member(database, "bob")["role"] == "admin"


def test_chat_forwards_message_and_session_to_agent(monkeypatch):
    calls = []
    request_id = "f31ea13d-8832-46bd-9be4-7f01ad529531"

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return FakeResponse(json.dumps({
            "response": "根据合同条款，等待期为 90 天。",
            "session_id": "agent-session",
            "usage": {"total_tokens": 30},
        }).encode("utf-8"))

    monkeypatch.setattr(server, "AGENT_BASE_URL", "http://agent.test")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)
    handler = FakeHandler({"message": "等待期多久？", "sessionId": "ff-session"})
    token = server.request_id.set(request_id)
    try:
        handler.chat()
    finally:
        server.request_id.reset(token)

    request, timeout = calls[0]
    assert request.full_url == "http://agent.test/query"
    assert request.get_method() == "POST"
    assert request.get_header("X-request-id") == request_id
    assert json.loads(request.data) == {
        "prompt": "等待期多久？",
        "session_id": "ff-session",
    }
    assert timeout == 90
    assert handler.responses == [(200, {
        "message": "根据合同条款，等待期为 90 天。",
        "sessionId": "agent-session",
        "usage": {"total_tokens": 30},
    })]


def test_authenticated_chat_delegates_server_session_not_browser_identity(
    monkeypatch,
):
    identifier = "9065bf4a-a56b-4ae1-b55f-79fb65b67121"
    captured = []
    user = {
        "sub": "oidc-subject-opaque",
        "email": "private@example.test",
        "name": "Private Name",
        "role": "readonly",
        "familyMatch": "matched",
        "familyMember": {"id": "member-7", "name": "Private Name"},
    }

    def fake_urlopen(request, timeout):
        captured.append((request, timeout))
        return FakeResponse(json.dumps({
            "response": "Answer",
            "session_id": "ff-session",
            "usage": {"total_tokens": 10},
        }).encode())

    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "AGENT_BASE_URL", "http://agent.test")
    monkeypatch.setattr(server, "FF_AGENT_SERVICE_TOKEN", "service-" + "s" * 40)
    monkeypatch.setattr(server, "FF_AGENT_TOKEN", "tool-" + "t" * 40)
    monkeypatch.setattr(server, "FF_AGENT_DELEGATION_SECRET", "delegation-" + "d" * 40)
    monkeypatch.setenv("FF_AGENT_SERVICE_TOKEN", server.FF_AGENT_SERVICE_TOKEN)
    monkeypatch.setenv("FF_AGENT_TOKEN", server.FF_AGENT_TOKEN)
    monkeypatch.setenv("FF_AGENT_DELEGATION_SECRET", server.FF_AGENT_DELEGATION_SECRET)
    monkeypatch.setattr(server, "urlopen", fake_urlopen)
    token = server.request_id.set(identifier)
    try:
        handler = FakeHandler({
            "message": "Summarize my policy",
            "sessionId": "browser-session",
            "sub": "browser-forged-subject",
            "role": "admin",
            "memberId": "browser-forged-member",
        })
        monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: user)
        handler.chat()
    finally:
        server.request_id.reset(token)

    request, timeout = captured[0]
    assert request.full_url == "http://agent.test/integrations/baoview/query"
    assert request.get_header("Authorization") == (
        f"Bearer {server.FF_AGENT_SERVICE_TOKEN}"
    )
    assert request.get_header("X-request-id") == identifier
    delegated = request.get_header("X-baoview-delegation")
    claims = server.verify_delegation(delegated, identifier)
    assert claims["sub"] == "oidc-subject-opaque"
    assert claims["iss"] == "baoview"
    assert claims["aud"] == "agent-starter"
    assert claims["scope"] == ["baoview.read"]
    assert claims["attributes"]["role"] == "readonly"
    assert claims["attributes"]["member_id"] == "member-7"
    body = json.loads(request.data)
    assert body == {"prompt": "Summarize my policy", "session_id": "browser-session"}
    assert timeout == 90
    assert handler.responses == [(200, {
        "message": "Answer",
        "sessionId": "ff-session",
        "usage": {"total_tokens": 10},
    })]


def test_authenticated_chat_rejects_missing_server_session(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: None)
    monkeypatch.setattr(
        server,
        "urlopen",
        lambda *_args, **_kwargs: pytest.fail("must not call Agent without a session"),
    )
    handler = FakeHandler({"message": "Summarize my policy", "sub": "spoofed"})

    handler.chat()

    assert handler.responses == [(401, {"error": "登录状态已失效，请重新登录。"})]


def test_chat_maps_agent_http_errors_to_gateway_error(monkeypatch):
    def fail_urlopen(*_args, **_kwargs):
        raise HTTPError("http://agent.test/query", 503, "Unavailable", None, None)

    monkeypatch.setattr(server, "urlopen", fail_urlopen)
    handler = FakeHandler({"message": "查一下保障责任"})

    handler.chat()

    assert handler.responses == [(502, {"error": "Agent 请求失败。", "status": 503})]


def test_internal_policy_tools_require_agent_token_and_delegation(monkeypatch):
    monkeypatch.setattr(server, "list_policies", lambda *_args, **_kwargs: [{"name": "家庭重疾险"}])
    unauthorized = FakeHandler({"query": "重疾险"})

    unauthorized.internal_tool("query_policies")

    assert unauthorized.responses == [(401, {"error": "Agent 服务令牌无效。"})]

    request_id = str(uuid.uuid4())
    valid_headers = _delegated_tool_headers(monkeypatch, request_id)
    token_only = FakeHandler(
        {"query": "重疾险", "limit": 10},
        headers={"Authorization": valid_headers["Authorization"]},
    )
    token_only.internal_tool("query_policies")

    assert token_only.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]

    authorized = FakeHandler(
        {"query": "重疾险", "limit": 10},
        headers=valid_headers,
    )
    authorized.internal_tool("query_policies")

    assert authorized.responses == [(200, {
        "sourceType": "structured_policy",
        "policies": [{"name": "家庭重疾险"}],
    })]


def test_internal_policy_tool_validates_request_bound_delegation(
    monkeypatch, tmp_path
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "FF_AGENT_SERVICE_TOKEN", "service-" + "s" * 40)
    monkeypatch.setattr(server, "FF_AGENT_TOKEN", "tool-" + "t" * 40)
    monkeypatch.setattr(server, "FF_AGENT_DELEGATION_SECRET", "delegation-" + "d" * 40)
    monkeypatch.setenv("FF_AGENT_SERVICE_TOKEN", server.FF_AGENT_SERVICE_TOKEN)
    monkeypatch.setenv("FF_AGENT_TOKEN", server.FF_AGENT_TOKEN)
    monkeypatch.setenv("FF_AGENT_DELEGATION_SECRET", server.FF_AGENT_DELEGATION_SECRET)
    monkeypatch.setattr(
        server, "list_policies", lambda *_args, **_kwargs: [{"id": "policy-a"}]
    )
    identifier = "481b9f4b-672e-473f-8611-dc83ba8c864d"
    user = {
        "sub": "stable-subject",
        "role": "readonly",
        "familyMatch": "unmatched",
        "familyMember": None,
    }
    token = server.issue_delegation(user, identifier)
    encoded_claims, _signature = token.split(".", 1)
    claims_payload = json.loads(
        base64.urlsafe_b64decode(
            encoded_claims + "=" * (-len(encoded_claims) % 4)
        )
    )
    claims_payload["iat"] = int(time.time()) - 600
    claims_payload["exp"] = int(time.time()) - 300
    expired_payload = server._b64url(
        json.dumps(
            claims_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode()
    )
    expired_signature = server._b64url(
        hmac.new(
            server.FF_AGENT_DELEGATION_SECRET.encode(),
            expired_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
    )
    expired_token = f"{expired_payload}.{expired_signature}"
    auth = {"Authorization": f"Bearer {server.FF_AGENT_TOKEN}"}

    missing = FakeHandler(
        {"query": "policy"}, {**auth, "X-Request-ID": identifier}
    )
    missing.internal_tool("query_policies")
    missing_request = FakeHandler(
        {"query": "policy"}, {**auth, "X-Baoview-Delegation": token}
    )
    missing_request.internal_tool("query_policies")
    wrong_request = FakeHandler(
        {"query": "policy"},
        {
            **auth,
            "X-Request-ID": "4c3b9f4b-672e-473f-8611-dc83ba8c864d",
            "X-Baoview-Delegation": token,
        },
    )
    wrong_request.internal_tool("query_policies")
    expired = FakeHandler(
        {"query": "policy"},
        {
            **auth,
            "X-Request-ID": identifier,
            "X-Baoview-Delegation": expired_token,
        },
    )
    expired.internal_tool("query_policies")
    valid = FakeHandler(
        {"query": "policy"},
        {
            **auth,
            "X-Request-ID": identifier,
            "X-Baoview-Delegation": token,
        },
    )
    valid.internal_tool("query_policies")
    token_only = FakeHandler({"query": "policy"}, auth)
    token_only.internal_tool("query_policies")

    assert missing.responses == [(401, {"error": "Agent delegated request is invalid."})]
    assert missing_request.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]
    assert token_only.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]
    assert wrong_request.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]
    assert expired.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]
    assert valid.responses == [(200, {
        "sourceType": "structured_policy",
        "policies": [{"id": "policy-a"}],
    })]


def test_internal_member_policy_tool_returns_structured_policy_details(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "member-1",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1990-05-20",
        "isPrimary": True,
    })
    create_policy(database, {
        "id": "policy-critical",
        "name": "安心重大疾病保险",
        "company": "甲保险",
        "insured": "林先生",
        "insuredMemberId": "member-1",
        "type": "重疾险",
        "coverage": "重大疾病保障",
        "startDate": "2021-01-01",
    })
    document = create_document(
        database,
        tmp_path / "documents",
        "重大疾病险条款.pdf",
        b"%PDF-1.7 critical illness terms",
        page_count=1,
        extracted_text="重大疾病险条款",
        pages=["重大疾病险条款"],
        metadata={},
        policy_id="policy-critical",
    )
    set_index_status(
        database,
        document["id"],
        "indexed",
        collection_name="insurance_contracts",
    )
    handler = FakeHandler(
        {
            "memberName": "林先生",
            "memberId": "member-other",
            "policyType": "重疾险",
        },
        headers=_delegated_tool_headers(monkeypatch, str(uuid.uuid4())),
    )

    handler.internal_tool("query_member_policies")

    assert handler.responses == [(200, {
        "sourceType": "structured_policy",
        "memberMatch": "matched",
        "member": {
            "id": "member-1",
            "name": "林先生",
            "relationship": "本人",
        },
        "candidates": [],
        "policies": [{
            "id": "policy-critical",
            "name": "安心重大疾病保险",
            "company": "甲保险",
            "type": "重疾险",
            "coverage": "重大疾病保障",
            "startDate": "2021-01-01",
        }],
        "policyDocuments": [{
            "documentId": document["id"],
            "policyId": "policy-critical",
            "policyName": "安心重大疾病保险",
            "company": "甲保险",
        }],
        "totalCount": 1,
        "truncated": False,
    })]


def test_internal_member_summary_resolves_targets_and_calculates_totals(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    for member_id, name, relationship in (
        ("self", "林先生", "本人"),
        ("spouse", "王女士", "配偶"),
    ):
        create_member(database, {
            "id": member_id, "name": name, "relationship": relationship,
            "birthDate": "1990-01-01", "isPrimary": member_id == "self",
        })
    create_policy(database, {
        "id": "spouse-policy", "name": "医疗险", "insured": "王女士",
        "insuredMemberId": "spouse", "type": "医疗险",
        "premium": 100, "frequency": "monthly", "startDate": "2021-01-01",
    })
    headers = _delegated_tool_headers(
        monkeypatch, str(uuid.uuid4()), family_match="matched", member_id="self"
    )
    for body, expected_id, count, premium in (
        ({"targetType": "self", "targetQuery": "我本人保险汇总"}, "self", 0, 0),
        ({"targetType": "relationship", "relationship": "配偶",
          "targetQuery": "我老婆的保险汇总"}, "spouse", 1, 1200),
        ({"targetType": "name", "memberName": "王女士",
          "targetQuery": "王女士的保险汇总"}, "spouse", 1, 1200),
    ):
        handler = FakeHandler(body, headers=headers)
        handler.internal_tool("get_target_member_insurance_summary")
        status, result = handler.responses[0]
        assert status == 200
        assert result["memberMatch"] == "matched"
        assert result["member"]["id"] == expected_id
        assert result["member"]["policyCount"] == count
        assert result["member"]["annualPremium"] == premium


def test_internal_member_summary_rejects_ambiguous_names_and_unverified_identity(
    monkeypatch, tmp_path
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    for member_id, name, relationship in (
        ("self", "林先生", "本人"),
        ("spouse-a", "王女士", "配偶"),
        ("spouse-b", "王女士", "配偶"),
    ):
        create_member(database, {
            "id": member_id, "name": name, "relationship": relationship,
            "birthDate": "1990-01-01",
        })
    matched = _delegated_tool_headers(
        monkeypatch, str(uuid.uuid4()), family_match="matched", member_id="self"
    )
    for body in (
        {"targetType": "name", "memberName": "王女士", "targetQuery": "王女士的保险汇总"},
        {"targetType": "name", "memberName": "林先生", "targetQuery": "林先生的保险和王女士的保险汇总"},
        {"targetType": "self", "targetQuery": "我和王女士的保险汇总"},
        {"targetType": "relationship", "relationship": "配偶", "targetQuery": "我老婆的保险汇总"},
    ):
        handler = FakeHandler(body, headers=matched)
        handler.internal_tool("get_target_member_insurance_summary")
        assert handler.responses == [(200, {
            "sourceType": "structured_policy", "memberMatch": "ambiguous", "member": None,
        })]

    unmatched = _delegated_tool_headers(monkeypatch, str(uuid.uuid4()))
    handler = FakeHandler(
        {"targetType": "self", "targetQuery": "我本人保险汇总"}, headers=unmatched
    )
    handler.internal_tool("get_target_member_insurance_summary")
    assert handler.responses[0][1]["memberMatch"] == "unmatched"
    assert handler.responses[0][1]["member"] is None

    duplicate_self = _delegated_tool_headers(
        monkeypatch, str(uuid.uuid4()), family_match="matched", member_id="spouse-a"
    )
    handler = FakeHandler(
        {"targetType": "self", "targetQuery": "我本人保险汇总"}, headers=duplicate_self
    )
    handler.internal_tool("get_target_member_insurance_summary")
    assert handler.responses[0][1]["memberMatch"] == "ambiguous"
    assert handler.responses[0][1]["member"] is None

    forged = FakeHandler(
        {"targetType": "self", "targetQuery": "我本人保险汇总", "memberId": "spouse-a"},
        headers=matched,
    )
    forged.internal_tool("get_target_member_insurance_summary")
    assert forged.responses[0][0] == 400
    missing = FakeHandler({"targetType": "self", "targetQuery": "我本人保险汇总"})
    missing.internal_tool("get_target_member_insurance_summary")
    assert missing.responses[0][0] == 401


def test_member_summary_planner_to_baoview_tool(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "agent-starter"))
    from src.baoview_planner import BaoviewPlannerExecutor
    from src.safety import SafetyLayer
    from src.tools import Tools
    import src.tools as agent_tools

    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "member-1", "name": "林先生", "relationship": "本人",
        "birthDate": "1990-01-01",
    })
    create_policy(database, {
        "id": "policy-1", "name": "医疗险", "insured": "林先生",
        "insuredMemberId": "member-1", "type": "医疗险",
        "premium": 100, "frequency": "monthly", "startDate": "2021-01-01",
    })
    request_id = str(uuid.uuid4())
    headers = _delegated_tool_headers(
        monkeypatch, request_id, family_match="matched", member_id="member-1"
    )
    requests = []

    def call_baoview(request, timeout):
        requests.append(json.loads(request.data))
        handler = FakeHandler(requests[-1], headers={
            "Authorization": request.get_header("Authorization"),
            "X-Baoview-Delegation": request.get_header("X-baoview-delegation"),
            "X-Request-ID": request.get_header("X-request-id"),
        })
        handler.internal_tool("get_target_member_insurance_summary")
        status, result = handler.responses[0]
        assert status == 200
        return FakeResponse(json.dumps(result, ensure_ascii=False).encode())

    monkeypatch.setattr(agent_tools, "urlopen", call_baoview)

    class Agent:
        safety = SafetyLayer()
        tools = Tools(
            ff_delegation=headers["X-Baoview-Delegation"], request_id=request_id
        )

        def model_call(self, _prompt):
            return json.dumps({"steps": [{
                "action": "tool", "tool": "get_target_member_insurance_summary",
                "arguments": {"targetType": "name", "memberName": "林先生"},
                "input": "林先生的保险汇总",
            }]}, ensure_ascii=False)

        def run(self, prompt, **kwargs):
            raise AssertionError("Summary must not use a model to infer coverage.")

    result = BaoviewPlannerExecutor(Agent()).run("林先生的保险汇总")
    assert requests == [{
        "targetType": "name", "memberName": "林先生", "targetQuery": "林先生的保险汇总",
    }]
    assert "保单数量：1" in result.response
    assert "年度保费：1200" in result.response


def test_named_policy_planner_to_baoview_tool(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "agent-starter"))
    from src.baoview_planner import BaoviewPlannerExecutor
    from src.safety import SafetyLayer
    from src.tools import Tools
    import src.tools as agent_tools

    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    for member_id, name in (("member-1", "林先生"), ("member-2", "王女士")):
        create_member(database, {
            "id": member_id, "name": name, "birthDate": "1990-01-01",
        })
        create_policy(database, {
            "id": "policy-" + member_id, "name": "平安福2025", "insured": name,
            "insuredMemberId": member_id, "startDate": "2021-01-01",
        })
    docs = []
    for member_id in ("member-1", "member-2"):
        document = create_document(
            database, tmp_path / "docs", member_id + ".pdf", b"%PDF-1.7 " + member_id.encode(),
            page_count=1, extracted_text="保险责任", pages=["保险责任"], metadata={},
            policy_id="policy-" + member_id,
        )
        set_index_status(database, document["id"], "indexed", collection_name="insurance_contracts")
        docs.append(document["id"])
    request_id = str(uuid.uuid4())
    headers = _delegated_tool_headers(
        monkeypatch, request_id, family_match="matched", member_id="member-1",
    )
    requests = []

    def call_baoview(request, timeout):
        requests.append(json.loads(request.data))
        handler = FakeHandler(requests[-1], headers={
            "Authorization": request.get_header("Authorization"),
            "X-Baoview-Delegation": request.get_header("X-baoview-delegation"),
            "X-Request-ID": request.get_header("X-request-id"),
        })
        handler.internal_tool("query_named_policy")
        status, result = handler.responses[0]
        assert status == 200
        return FakeResponse(json.dumps(result, ensure_ascii=False).encode())

    monkeypatch.setattr(agent_tools, "urlopen", call_baoview)
    question = "林先生的平安福等待期多久？"

    class Agent:
        safety = SafetyLayer()
        tools = Tools(ff_delegation=headers["X-Baoview-Delegation"], request_id=request_id)
        run_options = None

        def model_call(self, _prompt):
            return json.dumps({"steps": [{
                "action": "tool", "tool": "query_named_policy",
                "arguments": {"policyName": "平安福", "insuredName": "林先生"},
                "input": question,
            }]}, ensure_ascii=False)

        def run(self, prompt, **kwargs):
            self.run_options = kwargs
            return "只依据已关联条款回答。"

    for question in (
        "林先生的平安福等待期多久？",
        "平安福-林先生能保障什么？",
        "我的问题是平安福（林先生）能保障什么？",
        "想了解平安福给林先生提供什么保障？",
    ):
        requests.clear()
        agent = Agent()
        result = BaoviewPlannerExecutor(agent).run(question)
        assert requests == [{
            "policyName": "平安福", "insuredName": "林先生", "targetQuery": question,
        }]
        assert agent.run_options["retrieval_document_ids"] == [docs[0]]
        assert agent.run_options["use_session_memory"] is False
        assert result.response == "只依据已关联条款回答。"

    question = "林先生的平安福等待期多久？"

    ambiguous = FakeHandler(
        {"policyName": "平安福", "targetQuery": "平安福的等待期"},
        headers=headers,
    )
    ambiguous.internal_tool("query_named_policy")
    assert ambiguous.responses[0][1]["policyMatch"] == "ambiguous"
    assert ambiguous.responses[0][1]["policies"] == []

    omitted_insured = FakeHandler(
        {"policyName": "平安福", "targetQuery": question}, headers=headers,
    )
    omitted_insured.internal_tool("query_named_policy")
    assert omitted_insured.responses[0][1]["policyMatch"] == "ambiguous"

    invalid = FakeHandler(
        {"policyName": "平安福", "insuredName": "王女士", "targetQuery": question},
        headers=headers,
    )
    invalid.internal_tool("query_named_policy")
    assert invalid.responses[0][0] == 400
    truncated = FakeHandler(
        {"policyName": "平安福", "insuredName": "林", "targetQuery": question},
        headers=headers,
    )
    truncated.internal_tool("query_named_policy")
    assert truncated.responses[0][1]["policyMatch"] == "ambiguous"
    no_delegation = FakeHandler(
        {"policyName": "平安福", "targetQuery": question},
        headers={"Authorization": headers["Authorization"]},
    )
    no_delegation.internal_tool("query_named_policy")
    assert no_delegation.responses[0][0] == 401

    create_policy(database, {
        "id": "policy-other", "name": "康宁", "insured": "林先生",
        "startDate": "2021-01-01",
    })
    multi = FakeHandler({
        "policyName": "平安福", "insuredName": "林先生",
        "targetQuery": "林先生的平安福和康宁有什么区别？",
    }, headers=headers)
    multi.internal_tool("query_named_policy")
    assert multi.responses[0][1]["policyMatch"] == "ambiguous"

    omitted_unique = FakeHandler({
        "policyName": "康宁", "targetQuery": "王女士的康宁等待期多久？",
    }, headers=headers)
    omitted_unique.internal_tool("query_named_policy")
    assert omitted_unique.responses[0][1]["policyMatch"] == "ambiguous"

    set_policy_documents(database, "policy-member-1", [])
    after_unlink = Agent()
    result = BaoviewPlannerExecutor(after_unlink).run(question)
    assert "没有关联已索引的条款" in result.response
    assert after_unlink.run_options is None
    assert get_document(database, docs[0])["indexStatus"] == "indexed"
    assert get_document(database, docs[1])["policyIds"] == ["policy-member-2"]

    create_policy(database, {
        "id": "policy-short-name", "name": "平安福2025", "insured": "林",
        "startDate": "2021-01-01",
    })
    create_policy(database, {
        "id": "policy-no-member", "name": "平安福2025", "insured": "赵小华",
        "startDate": "2021-01-01",
    })
    full_name = FakeHandler({
        "policyName": "平安福", "insuredName": "林先生", "targetQuery": question,
    }, headers=headers)
    full_name.internal_tool("query_named_policy")
    assert full_name.responses[0][1]["policyMatch"] == "matched"

    omitted_policy_only_insured = FakeHandler({
        "policyName": "平安福", "targetQuery": "平安福-赵小华的保障是什么？",
    }, headers=headers)
    omitted_policy_only_insured.internal_tool("query_named_policy")
    assert omitted_policy_only_insured.responses[0][1]["policyMatch"] == "ambiguous"

    name_in_policy_only = FakeHandler({
        "policyName": "平安福-林先生", "insuredName": "林先生",
        "targetQuery": "平安福-林先生的保障是什么？",
    }, headers=headers)
    name_in_policy_only.internal_tool("query_named_policy")
    assert name_in_policy_only.responses[0][1]["policyMatch"] == "ambiguous"

    for target_query, insured in (
        ("林先生的平安福等待期多久？", "林"),
        ("不是林先生的平安福，能保障什么？", "林先生"),
        ("我老婆林先生的平安福能保障什么？", "林先生"),
        ("平安福-林先生和赵小华能保障什么？", "林先生"),
        ("平安福-赵小华和王女士能保障什么？", "赵小华"),
    ):
        handler = FakeHandler({
            "policyName": "平安福", "insuredName": insured, "targetQuery": target_query,
        }, headers=headers)
        handler.internal_tool("query_named_policy")
        assert handler.responses[0][1]["policyMatch"] == "ambiguous"
        assert handler.responses[0][1]["policies"] == []

    create_member(database, {
        "id": "member-duplicate", "name": "林先生", "birthDate": "1990-01-01",
    })
    events = []
    monkeypatch.setattr(server, "event", lambda _level, name, _message, **fields: events.append((name, fields)))
    duplicate = FakeHandler({
        "policyName": "平安福", "insuredName": "林先生", "targetQuery": question,
    }, headers=headers)
    duplicate.internal_tool("query_named_policy")
    assert duplicate.responses[0][1]["policyMatch"] == "ambiguous"
    completion = next(fields for name, fields in events if name == "agent.tool.completed")
    assert completion["resolution_reason"] == "duplicate_member_name"
    assert "林先生" not in str(completion)


def test_named_policy_rejects_case_insensitive_duplicate_member_names(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    for member_id, name in (("one", "Alice"), ("two", "ALICE")):
        create_member(database, {
            "id": member_id, "name": name, "birthDate": "1990-01-01",
        })
    create_policy(database, {
        "id": "policy", "name": "平安福", "insured": "Alice",
        "startDate": "2021-01-01",
    })
    headers = _delegated_tool_headers(monkeypatch, str(uuid.uuid4()))
    handler = FakeHandler({
        "policyName": "平安福", "insuredName": "Alice",
        "targetQuery": "平安福-Alice保障什么？",
    }, headers=headers)
    handler.internal_tool("query_named_policy")
    assert handler.responses[0][1]["policyMatch"] == "ambiguous"


def test_named_policy_checks_conflicting_names_beyond_member_list_limit(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "conflict", "name": "赵小华", "birthDate": "1990-01-01",
    })
    for index in range(201):
        create_member(database, {
            "id": f"member-{index}", "name": f"Member{index:03}",
            "birthDate": "1990-01-01",
        })
    create_policy(database, {
        "id": "policy", "name": "平安福", "insured": "林先生",
        "startDate": "2021-01-01",
    })
    headers = _delegated_tool_headers(monkeypatch, str(uuid.uuid4()))
    handler = FakeHandler({
        "policyName": "平安福", "insuredName": "林先生",
        "targetQuery": "林先生和赵小华的平安福保障什么？",
    }, headers=headers)
    handler.internal_tool("query_named_policy")
    assert handler.responses[0][1]["policyMatch"] == "ambiguous"


def test_internal_related_member_tool_resolves_unique_spouse_and_linked_terms(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    documents = tmp_path / "policy-documents"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "principal",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1988-01-01",
        "isPrimary": True,
    })
    create_member(database, {
        "id": "spouse",
        "name": "王女士",
        "relationship": "配偶",
        "birthDate": "1990-01-01",
    })
    create_policy(database, {
        "id": "spouse-policy",
        "name": "配偶护理险",
        "insured": "王女士",
        "insuredMemberId": "spouse",
        "type": "护理险",
        "startDate": "2022-01-01",
    })
    document = create_document(
        database,
        documents,
        "配偶护理险条款.pdf",
        b"%PDF-1.7 spouse terms",
        page_count=1,
        extracted_text="配偶护理险条款",
        pages=["配偶护理险条款"],
        metadata={},
        policy_id="spouse-policy",
    )
    set_index_status(
        database,
        document["id"],
        "indexed",
        collection_name="insurance_contracts",
    )
    handler = FakeHandler(
        {"relationship": "配偶", "memberId": "member-other"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match="matched",
            member_id="principal",
        ),
    )

    handler.internal_tool("query_related_member_policies")

    result = handler.responses[0][1]
    assert handler.responses[0][0] == 200
    assert result["member"]["id"] == "spouse"
    assert result["resolvedRelationship"] == "配偶"
    assert [policy["id"] for policy in result["policies"]] == ["spouse-policy"]
    assert result["policyDocuments"] == [{
        "documentId": document["id"],
        "policyId": "spouse-policy",
        "policyName": "配偶护理险",
        "company": "",
    }]


def test_internal_related_member_tool_fails_closed_for_multiple_spouses(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "principal",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1988-01-01",
        "isPrimary": True,
    })
    for member_id, name in (("spouse-a", "王女士"), ("spouse-b", "刘女士")):
        create_member(database, {
            "id": member_id,
            "name": name,
            "relationship": "配偶",
            "birthDate": "1990-01-01",
        })
        create_policy(database, {
            "id": f"policy-{member_id}",
            "name": f"{name}护理险",
            "insured": name,
            "insuredMemberId": member_id,
            "type": "护理险",
            "startDate": "2022-01-01",
        })
    handler = FakeHandler(
        {"relationship": "配偶"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match="matched",
            member_id="principal",
        ),
    )

    handler.internal_tool("query_related_member_policies")

    result = handler.responses[0][1]
    assert result["memberMatch"] == "ambiguous"
    assert {candidate["name"] for candidate in result["candidates"]} == {
        "王女士", "刘女士",
    }
    assert result["policies"] == []
    assert result["policyDocuments"] == []


def test_internal_related_member_tool_resolves_unique_children_and_parents(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "principal",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1988-01-01",
        "isPrimary": True,
    })
    for member_id, name, relationship in (
        ("child", "林小明", "子女"),
        ("parent", "林父", "父母"),
    ):
        create_member(database, {
            "id": member_id,
            "name": name,
            "relationship": relationship,
            "birthDate": "2010-01-01" if relationship == "子女" else "1960-01-01",
        })
        create_policy(database, {
            "id": f"policy-{member_id}",
            "name": f"{name}医疗险",
            "insured": name,
            "insuredMemberId": member_id,
            "type": "医疗险",
            "startDate": "2022-01-01",
        })

    for relationship, expected_member_id in (
        ("子女", "child"),
        ("父母", "parent"),
    ):
        handler = FakeHandler(
            {"relationship": relationship},
            headers=_delegated_tool_headers(
                monkeypatch,
                str(uuid.uuid4()),
                family_match="matched",
                member_id="principal",
            ),
        )

        handler.internal_tool("query_related_member_policies")

        assert handler.responses[0][0] == 200
        assert handler.responses[0][1]["member"]["id"] == expected_member_id


def test_related_spouse_query_from_spouse_principal_resolves_primary_member(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "primary",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1988-01-01",
        "isPrimary": True,
    })
    create_member(database, {
        "id": "principal-spouse",
        "name": "王女士",
        "relationship": "配偶",
        "birthDate": "1990-01-01",
    })
    create_policy(database, {
        "id": "primary-policy",
        "name": "本人护理险",
        "insured": "林先生",
        "insuredMemberId": "primary",
        "type": "护理险",
        "startDate": "2022-01-01",
    })
    handler = FakeHandler(
        {"relationship": "配偶"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match="matched",
            member_id="principal-spouse",
        ),
    )

    handler.internal_tool("query_related_member_policies")

    assert handler.responses[0][1]["member"]["id"] == "primary"
    assert [policy["id"] for policy in handler.responses[0][1]["policies"]] == [
        "primary-policy",
    ]


def test_internal_related_member_tool_never_resolves_without_verified_identity(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "principal",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1988-01-01",
        "isPrimary": True,
    })
    create_member(database, {
        "id": "spouse",
        "name": "王女士",
        "relationship": "配偶",
        "birthDate": "1990-01-01",
    })
    create_policy(database, {
        "id": "spouse-policy",
        "name": "配偶护理险",
        "insured": "王女士",
        "insuredMemberId": "spouse",
        "type": "护理险",
        "startDate": "2022-01-01",
    })
    handler = FakeHandler(
        {"relationship": "配偶"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match="unmatched",
        ),
    )

    handler.internal_tool("query_related_member_policies")

    result = handler.responses[0][1]
    assert result["memberMatch"] == "unmatched"
    assert result["member"] is None
    assert result["policies"] == []
    assert result["policyDocuments"] == []


def test_internal_self_policy_tool_uses_verified_member_and_ignores_model_member_id(
    monkeypatch, tmp_path,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "member-self",
        "name": "林先生",
        "relationship": "本人",
        "birthDate": "1990-05-20",
    })
    create_member(database, {
        "id": "member-other",
        "name": "王女士",
        "relationship": "配偶",
        "birthDate": "1991-05-20",
    })
    create_policy(database, {
        "id": "policy-self",
        "name": "本人医疗险",
        "company": "甲保险",
        "insured": "林先生",
        "insuredMemberId": "member-self",
        "type": "医疗险",
        "startDate": "2021-01-01",
    })
    create_policy(database, {
        "id": "policy-other",
        "name": "配偶医疗险",
        "insured": "王女士",
        "insuredMemberId": "member-other",
        "type": "医疗险",
        "startDate": "2021-01-01",
    })
    own_document = create_document(
        database,
        tmp_path / "documents",
        "本人医疗险条款.pdf",
        b"%PDF-1.7 own policy terms",
        page_count=1,
        extracted_text="本人医疗险条款",
        pages=["本人医疗险条款"],
        metadata={},
        policy_id="policy-self",
    )
    other_document = create_document(
        database,
        tmp_path / "documents",
        "配偶医疗险条款.pdf",
        b"%PDF-1.7 other policy terms",
        page_count=1,
        extracted_text="配偶医疗险条款",
        pages=["配偶医疗险条款"],
        metadata={},
        policy_id="policy-other",
    )
    set_index_status(
        database, own_document["id"], "indexed",
        collection_name="insurance_contracts",
    )
    set_index_status(
        database, other_document["id"], "indexed",
        collection_name="insurance_contracts",
    )
    handler = FakeHandler(
        {"memberId": "member-other"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match="matched",
            member_id="member-self",
        ),
    )

    handler.internal_tool("query_self_policies")

    result = handler.responses[0][1]
    assert handler.responses[0][0] == 200
    assert result["member"]["id"] == "member-self"
    assert [policy["id"] for policy in result["policies"]] == ["policy-self"]
    assert result["policyDocuments"] == [{
        "documentId": own_document["id"],
        "policyId": "policy-self",
        "policyName": "本人医疗险",
        "company": "甲保险",
    }]


@pytest.mark.parametrize(
    ("family_match", "member_id", "expected_match"),
    [
        ("unmatched", None, "unmatched"),
        ("ambiguous", None, "ambiguous"),
        ("linked", None, "linked"),
        ("matched", None, "unmatched"),
    ],
)
def test_internal_self_policy_tool_fails_closed_without_matched_identity(
    monkeypatch, tmp_path, family_match, member_id, expected_match,
):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "member-other",
        "name": "王女士",
        "relationship": "配偶",
        "birthDate": "1991-05-20",
    })
    create_policy(database, {
        "id": "policy-other",
        "name": "配偶医疗险",
        "insured": "王女士",
        "insuredMemberId": "member-other",
        "type": "医疗险",
        "startDate": "2021-01-01",
    })
    handler = FakeHandler(
        {"memberId": "member-other"},
        headers=_delegated_tool_headers(
            monkeypatch,
            str(uuid.uuid4()),
            family_match=family_match,
            member_id=member_id,
        ),
    )

    handler.internal_tool("query_self_policies")

    assert handler.responses == [(200, {
        "sourceType": "structured_policy",
        "memberMatch": expected_match,
        "member": None,
        "candidates": [],
        "policies": [],
        "policyDocuments": [],
        "totalCount": 0,
        "truncated": False,
    })]


def test_internal_self_policy_tool_requires_request_bound_delegation(monkeypatch):
    request_id = str(uuid.uuid4())
    headers = _delegated_tool_headers(
        monkeypatch,
        request_id,
        family_match="matched",
        member_id="member-self",
    )
    headers["X-Request-ID"] = str(uuid.uuid4())
    handler = FakeHandler({"memberId": "member-other"}, headers=headers)

    handler.internal_tool("query_self_policies")

    assert handler.responses == [
        (401, {"error": "Agent delegated request is invalid."})
    ]


def test_send_document_to_agent_posts_page_text_and_metadata(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return FakeResponse(json.dumps({"collection": "insurance_contracts"}).encode())

    monkeypatch.setattr(server, "AGENT_BASE_URL", "http://agent.test")
    monkeypatch.setattr(server, "FF_AGENT_TOKEN", "shared-token")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)
    handler = FakeHandler({})
    document = {
        "id": "a" * 32,
        "filename": "医疗险条款.pdf",
        "contentHash": "pdf-sha256",
        "metadata": {"productName": "家庭医疗险"},
    }

    result = handler.send_document_to_agent(document, ["保险责任", "等待期九十日"])

    request, timeout = calls[0]
    assert result == {"collection": "insurance_contracts"}
    assert request.full_url == f"http://agent.test/internal/documents/{'a' * 32}"
    assert request.get_method() == "PUT"
    assert request.get_header("Content-type") == "application/json"
    assert request.get_header("Authorization") == "Bearer shared-token"
    assert timeout == 300
    assert json.loads(request.data) == {
        "filename": "医疗险条款.pdf",
        "pages": ["保险责任", "等待期九十日"],
        "metadata": {"productName": "家庭医疗险"},
        "source_service": "baoview",
        "source_hash": "pdf-sha256",
    }


def test_public_bind_requires_authentication(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ENABLED", False)

    try:
        server.validate_auth_config("0.0.0.0")
    except RuntimeError as error:
        assert "必须启用" in str(error)
    else:
        raise AssertionError("public binding should require authentication")


def test_signed_session_is_limited_to_allowed_users(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "SESSION_SECRET", "s" * 40)
    monkeypatch.setattr(server, "ALLOWED_USERS", {"family@example.com"})
    monkeypatch.setattr(server, "POLICY_DATABASE", tmp_path / "ff.sqlite3")
    cookie = server.create_session({"sub": "user-123", "email": "FAMILY@example.com"})
    handler = FakeHandler({})
    handler.headers["Cookie"] = f"ff_session={cookie}"

    assert handler.session_user() == {
        "sub": "user-123", "email": "family@example.com",
        "name": "family@example.com", "role": "readonly",
        "familyMatch": "unmatched", "familyMember": None,
    }

    handler.headers["Cookie"] = f"ff_session={cookie}x"
    assert handler.session_user() is None


def test_signed_session_reads_member_role_for_stable_oidc_subject(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "SESSION_SECRET", "s" * 40)
    monkeypatch.setattr(server, "ALLOWED_USERS", {"alice@example.com"})
    monkeypatch.setattr(server, "OIDC_ISSUER", "https://issuer.example/")
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01",
    })
    create_member(database, {
        "id": "admin-2", "name": "Second Admin", "role": "admin",
        "birthDate": "1990-01-01",
    })
    initialize_member_roles(database, {"alice@example.com"})
    cookie = server.create_session({
        "sub": "subject-alice", "email": "alice@example.com", "name": "Alice",
    })
    handler = FakeHandler({})
    handler.headers["Cookie"] = f"ff_session={cookie}"

    assert handler.session_user()["role"] == "admin"
    assert handler.session_user()["familyMember"]["id"] == "alice"

    update_member(database, "alice", {"role": "readonly"})
    assert handler.session_user()["role"] == "readonly"


def test_readonly_user_cannot_update_member_profile(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: {
        "sub": "subject-alice", "email": "alice@example.com", "name": "Alice", "role": "readonly",
    })
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01",
    })
    handler = FakeHandler(
        {"member": {"role": "admin"}}, headers={"Origin": "https://ff.example"}
    )
    handler.path = "/api/members/alice"

    handler.do_PUT()

    assert handler.responses == [(403, {"error": "此操作需要管理员权限。"})]
    assert get_member(database, "alice")["role"] == "readonly"


def test_oidc_discovery_preserves_authentik_issuer_trailing_slash(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    metadata = {
        "issuer": issuer,
        "authorization_endpoint": issuer + "authorize/",
        "token_endpoint": issuer + "token/",
        "jwks_uri": issuer + "jwks/",
        "userinfo_endpoint": issuer + "userinfo/",
    }
    requests = []

    def fake_urlopen(url, timeout):
        requests.append((url, timeout))
        return FakeResponse(json.dumps(metadata).encode("utf-8"))

    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)

    assert server._oidc_metadata() == metadata
    request, timeout = requests[0]
    assert request.full_url == (
        "http://authentik-server:9000/application/o/baoview/.well-known/openid-configuration"
    )
    assert request.get_header("Host") == "auth.havvay.net"
    assert request.get_header("X-forwarded-host") == "auth.havvay.net"
    assert request.get_header("X-forwarded-proto") == "https"
    assert timeout == 10


def test_oidc_discovery_uses_public_issuer_without_internal_base_url(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    metadata = {
        "issuer": issuer,
        "authorization_endpoint": issuer + "authorize/",
        "token_endpoint": issuer + "token/",
        "jwks_uri": issuer + "jwks/",
    }
    requests = []

    def fake_urlopen(url, timeout):
        requests.append((url, timeout))
        return FakeResponse(json.dumps(metadata).encode("utf-8"))

    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)

    assert server._oidc_metadata() == metadata
    request, timeout = requests[0]
    assert request.full_url == (
        "https://auth.havvay.net/application/o/baoview/.well-known/openid-configuration"
    )
    assert request.get_header("Host") is None
    assert request.get_header("X-forwarded-host") is None
    assert request.get_header("X-forwarded-proto") is None
    assert timeout == 10


def test_id_token_validation_uses_exact_configured_issuer(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    captured = {}
    requests = []

    class FakeClaims(dict):
        def validate(self, leeway):
            assert leeway == 60

    class FakeJsonWebToken:
        def __init__(self, algorithms):
            assert algorithms == ["RS256", "ES256"]

        def decode(self, _token, _key_set, claims_options):
            captured["claims_options"] = claims_options
            return FakeClaims({
                "email_verified": True,
                "email": "family@example.com",
                "sub": "user-123",
            })

    fake_jose = SimpleNamespace(
        JsonWebKey=SimpleNamespace(import_key_set=lambda _key_set: "jwks"),
        JsonWebToken=FakeJsonWebToken,
    )
    monkeypatch.setitem(sys.modules, "authlib", SimpleNamespace(jose=fake_jose))
    monkeypatch.setitem(sys.modules, "authlib.jose", fake_jose)
    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_CLIENT_ID", "ff-client")
    monkeypatch.setattr(server, "ALLOWED_USERS", {"family@example.com"})
    monkeypatch.setattr(
        server,
        "urlopen",
        lambda url, **_kwargs: requests.append(url) or FakeResponse(b'{"keys": []}'),
    )

    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    user = server._verify_id_token("signed-id-token", "nonce-123", {"jwks_uri": issuer + "jwks/"})

    assert user == {"sub": "user-123", "email": "family@example.com", "name": "family@example.com"}
    assert captured["claims_options"]["iss"]["value"] == issuer
    assert requests[0].full_url == "http://authentik-server:9000/application/o/baoview/jwks/"
    assert requests[0].get_header("Host") == "auth.havvay.net"
    assert requests[0].get_header("X-forwarded-proto") == "https"


def test_oidc_internal_url_mapping_is_optional_and_hostname_scoped(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "")

    public_url = issuer + "userinfo/"
    assert server._oidc_request_url(public_url) == (public_url, "issuer")

    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    assert server._oidc_request_url(public_url) == (
        "http://authentik-server:9000/application/o/baoview/userinfo/",
        "internal",
    )
    unexpected_url = "https://other.example/application/o/baoview/jwks/"
    assert server._oidc_request_url(unexpected_url) == (unexpected_url, "issuer")


def test_userinfo_request_uses_internal_url_and_does_not_log_access_token(monkeypatch, capsys):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return FakeResponse(b'{"sub": "user-123", "email": "family@example.com"}')

    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)

    userinfo = server._fetch_userinfo("private-access-token", {
        "userinfo_endpoint": issuer + "userinfo/",
    })

    request, timeout = requests[0]
    assert request.full_url == "http://authentik-server:9000/application/o/baoview/userinfo/"
    assert request.get_header("Authorization") == "Bearer private-access-token"
    assert request.get_header("Host") == "auth.havvay.net"
    assert request.get_header("X-forwarded-proto") == "https"
    assert timeout == 10
    assert userinfo["sub"] == "user-123"
    assert "private-access-token" not in capsys.readouterr().out


def test_auth_login_redirect_keeps_public_authorization_endpoint(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    monkeypatch.setattr(server, "OIDC_CLIENT_ID", "ff-client")
    monkeypatch.setattr(server, "session_user", lambda: None, raising=False)
    monkeypatch.setattr(server, "_oidc_metadata", lambda: {
        "authorization_endpoint": issuer + "authorize/",
    })
    handler = FakeHandler({})

    handler.auth_login()

    assert handler.redirects[0][0].startswith(issuer + "authorize/?")
    assert "authentik-server" not in handler.redirects[0][0]


def test_auth_callback_exchanges_code_through_internal_token_endpoint(monkeypatch, caplog):
    caplog.set_level("DEBUG", logger="baoview")
    issuer = "https://auth.havvay.net/application/o/baoview/"
    metadata = {
        "issuer": issuer,
        "token_endpoint": issuer + "token/",
        "jwks_uri": issuer + "jwks/",
        "userinfo_endpoint": issuer + "userinfo/",
    }
    requests = []

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        if request.full_url.endswith("/userinfo/"):
            return FakeResponse(b'{"sub": "user-123"}')
        return FakeResponse(json.dumps({
            "id_token": "private-id-token",
            "access_token": "private-access-token",
        }).encode("utf-8"))

    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_CLIENT_ID", "ff-client")
    monkeypatch.setattr(server, "OIDC_CLIENT_SECRET", "private-client-secret")
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server, "_oidc_metadata", lambda: metadata)
    monkeypatch.setattr(server, "_verify_id_token", lambda *_args: {
        "sub": "user-123",
        "email": "family@example.com",
    })
    monkeypatch.setattr(server, "create_session", lambda _user: "private-session")
    monkeypatch.setattr(server, "urlopen", fake_urlopen)

    handler = FakeHandler({})
    handler.path = "/auth/callback?code=private-code&state=state-123"
    handler.headers["Cookie"] = (
        "ff_oidc_state=state-123; ff_oidc_nonce=nonce-123; ff_oidc_verifier=verifier-123"
    )
    handler.auth_callback()

    assert requests[0][0].full_url == "http://authentik-server:9000/application/o/baoview/token/"
    assert requests[0][1] == 15
    assert requests[1][0].full_url == "http://authentik-server:9000/application/o/baoview/userinfo/"
    assert requests[1][1] == 10
    assert requests[0][0].get_header("Host") == "auth.havvay.net"
    assert requests[0][0].get_header("X-forwarded-proto") == "https"
    assert handler.redirects[0][0] == "/"
    logs = repr([(record.getMessage(), getattr(record, "fields", {})) for record in caplog.records])
    assert "'route': 'internal'" in logs
    assert any(getattr(record, "event", "") == "auth.callback.succeeded" for record in caplog.records)
    assert "private-client-secret" not in logs
    assert "private-id-token" not in logs
    assert "private-access-token" not in logs
    assert "private-code" not in logs


def test_auth_callback_logs_safe_id_token_rejection_reason(monkeypatch, caplog):
    caplog.set_level("DEBUG", logger="baoview")
    issuer = "https://auth.havvay.net/application/o/baoview/"

    def reject_id_token(*_args):
        raise server.OIDCValidationError(
            "email_unverified",
            "unverified-private@example.com",
        )

    monkeypatch.setattr(server, "OIDC_INTERNAL_BASE_URL", "http://authentik-server:9000")
    monkeypatch.setattr(server, "OIDC_ISSUER", issuer)
    monkeypatch.setattr(server, "OIDC_CLIENT_ID", "ff-client")
    monkeypatch.setattr(server, "OIDC_CLIENT_SECRET", "private-client-secret")
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server, "_oidc_metadata", lambda: {
        "token_endpoint": issuer + "token/",
    })
    monkeypatch.setattr(server, "_verify_id_token", reject_id_token)
    monkeypatch.setattr(
        server,
        "urlopen",
        lambda *_args, **_kwargs: FakeResponse(b'{"id_token":"private-id-token"}'),
    )

    handler = FakeHandler({})
    handler.path = "/auth/callback?code=private-auth-code&state=state-123"
    handler.headers["Cookie"] = (
        "ff_oidc_state=state-123; ff_oidc_nonce=nonce-123; ff_oidc_verifier=verifier-123"
    )
    handler.auth_callback()

    logs = repr([(record.getMessage(), getattr(record, "fields", {})) for record in caplog.records])
    assert "'operation': 'id_token_validation'" in logs
    assert "'reason': 'email_unverified'" in logs
    assert "unverified-private@example.com" not in logs
    assert "private-client-secret" not in logs
    assert "private-id-token" not in logs
    assert "private-auth-code" not in logs


def test_unauthenticated_api_request_is_rejected(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    handler = FakeHandler({})

    assert not handler.require_user("GET", "/api/policies")
    assert handler.responses == [(401, {"error": "登录状态已失效，请重新登录。"})]


def test_readonly_user_cannot_create_policy(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: {
        "sub": "user-123", "email": "family@example.com", "name": "小明", "role": "readonly",
    })
    monkeypatch.setattr(server, "create_policy", lambda *_args, **_kwargs: pytest.fail("readonly write reached storage"))
    handler = FakeHandler({"policy": {"name": "不应写入"}}, headers={"Origin": "https://ff.example"})
    handler.path = "/api/policies"

    handler.do_POST()

    assert handler.responses == [(403, {"error": "此操作需要管理员权限。"})]


def test_logout_clears_session_cookie_and_redirects_to_public_provider_endpoint(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/baoview/"
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "OIDC_CLIENT_ID", "ff-client")
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server, "_oidc_metadata", lambda: {
        "end_session_endpoint": issuer + "end-session/",
    })
    handler = FakeHandler({})

    handler.auth_logout()

    location, cookies = handler.redirects[0]
    parsed = server.urlsplit(location)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == issuer + "end-session/"
    assert server.parse_qs(parsed.query) == {
        "client_id": ["ff-client"],
        "post_logout_redirect_uri": ["https://ff.example/"],
    }
    assert "authentik-server" not in location
    assert cookies == ["ff_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax"]


def test_family_member_match_requires_one_normalized_exact_name(monkeypatch):
    members = [
        {"id": "member-1", "name": "  Alice   Example ", "relationship": "本人"},
        {"id": "member-2", "name": "Bob", "relationship": "配偶"},
    ]
    monkeypatch.setattr(server, "list_members", lambda *_args, **_kwargs: members)

    assert server._match_family_member("alice example") == {
        "status": "matched",
        "member": {"id": "member-1", "name": "  Alice   Example "},
    }
    assert server._match_family_member("unknown") == {"status": "unmatched", "member": None}

    members.append({"id": "member-3", "name": "ALICE EXAMPLE", "relationship": "其他"})
    assert server._match_family_member("Alice Example") == {"status": "ambiguous", "member": None}


def test_auth_status_exposes_name_and_matched_family_member(monkeypatch):
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: {
        "sub": "user-123", "email": "family@example.com", "name": "小明", "role": "admin",
        "familyMatch": "matched", "familyMember": {"id": "member-1", "name": "小明"},
    })
    handler = FakeHandler({})
    handler.path = "/auth/status"

    handler.do_GET()

    assert handler.responses == [(200, {
        "enabled": True,
        "email": "family@example.com",
        "name": "小明",
        "role": "admin",
        "familyMatch": "matched",
        "familyMember": {"id": "member-1", "name": "小明"},
    })]


def test_extract_pdf_returns_page_text_for_agent_indexing(monkeypatch):
    extracted = {"pageCount": 2, "text": "第一页\n第二页", "pages": ["第一页", "第二页"]}
    monkeypatch.setattr(
        server.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=json.dumps(extracted)),
    )
    pdf_data = b"%PDF-1.7 test"
    handler = FakeHandler({})
    handler.path = "/extract-pdf"
    handler.headers = {"Content-Length": str(len(pdf_data))}
    handler.rfile = io.BytesIO(pdf_data)
    handler.extractor = "/tmp/pdf-extract-test"

    handler.do_POST()

    assert handler.responses == [(200, extracted)]


def test_linux_pdf_extractor_uses_python_script(monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "linux")

    command = server.build_pdf_extractor("/tmp/unused")

    assert command == [sys.executable, str(server.ROOT / "src" / "pdf_extract_linux.py")]


def test_pdf_extractor_command_runs_with_temporary_pdf(monkeypatch):
    extracted = {"pageCount": 1, "text": "policy text", "pages": ["policy text"]}
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=json.dumps(extracted))

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    pdf_data = b"%PDF-1.7 test"
    handler = FakeHandler({})
    handler.path = "/extract-pdf"
    handler.headers = {"Content-Length": str(len(pdf_data))}
    handler.rfile = io.BytesIO(pdf_data)
    handler.extractor = [sys.executable, "/app/src/pdf_extract_linux.py"]

    handler.do_POST()

    assert calls[0][:2] == [sys.executable, "/app/src/pdf_extract_linux.py"]
    assert calls[0][-1].endswith(".pdf")
    assert handler.responses == [(200, extracted)]


def test_upload_policy_document_archives_pdf_and_sends_pages_to_agent(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    documents = tmp_path / "policy-documents"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", documents)
    pdf_data = b"%PDF-1.7 terms"
    handler = FakeHandler({})
    handler.headers = {
        "Content-Length": str(len(pdf_data)),
        "X-Contract-Filename": "medical-terms.pdf",
    }
    handler.rfile = io.BytesIO(pdf_data)
    handler.extract_pdf_data = lambda _data: {
        "pageCount": 2,
        "text": "产品名称：安心医疗险\n保险公司：海湾保险\n等待期为九十日",
        "pages": ["产品名称：安心医疗险", "等待期为九十日"],
    }
    indexed = []
    handler.send_document_to_agent = lambda document, pages: indexed.append(
        (document["id"], pages)
    ) or {"document_id": document["id"], "chunk_count": 1}

    handler.upload_policy_document()

    status, payload = handler.responses[0]
    saved = payload["document"]
    assert status == 201
    assert payload["message"] == "原始 PDF、提取文本和 Agent 向量索引均已保存。"
    assert saved["metadata"] == {
        "productName": "安心医疗险",
        "productNameSource": "contract_text",
        "company": "海湾保险",
        "companySource": "contract_text",
        "filingNumber": "",
    }
    assert saved["extractionStatus"] == "complete"
    assert saved["indexStatus"] == "indexed"
    assert document_path(documents, saved["id"]).read_bytes() == pdf_data
    assert get_document(database, saved["id"], include_text=True)["extractedText"].endswith("等待期为九十日")
    assert indexed == [(saved["id"], ["产品名称：安心医疗险", "等待期为九十日"])]
    assert get_document(database, saved["id"], include_pages=True)["pages"] == [
        "产品名称：安心医疗险",
        "等待期为九十日",
    ]


def test_upload_policy_document_can_be_associated_with_a_policy(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", tmp_path / "policy-documents")
    create_policy(database, {
        "id": "policy-42",
        "name": "家庭医疗险",
        "insured": "林先生",
        "startDate": "2026-01-01",
    })
    pdf_data = b"%PDF-1.7 terms"
    handler = FakeHandler({})
    handler.path = "/api/policy-documents?policyId=policy-42"
    handler.headers = {
        "Content-Length": str(len(pdf_data)),
        "X-Contract-Filename": "medical-terms.pdf",
    }
    handler.rfile = io.BytesIO(pdf_data)
    handler.extract_pdf_data = lambda _data: {
        "pageCount": 1,
        "text": "保险责任",
        "pages": ["保险责任"],
    }
    handler.send_document_to_agent = lambda document, _pages: {
        "document_id": document["id"],
        "chunk_count": 1,
    }

    handler.upload_policy_document()

    assert handler.responses[0][0] == 201
    assert handler.responses[0][1]["document"]["policyIds"] == ["policy-42"]


def test_extract_policy_document_retries_from_archived_pdf(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    documents = tmp_path / "policy-documents"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", documents)
    create_policy(database, {
        "id": "policy-42",
        "name": "家庭医疗险",
        "insured": "林先生",
        "startDate": "2026-01-01",
    })
    pdf_data = b"%PDF-1.7 terms"
    document = create_document(
        database,
        documents,
        "medical-terms.pdf",
        pdf_data,
        page_count=0,
        extracted_text="",
        pages=[],
        metadata={},
        extraction_error="旧镜像提取失败",
        policy_id="policy-42",
    )
    handler = FakeHandler({})
    handler.extract_pdf_data = lambda data: {
        "pageCount": 1,
        "text": "保险责任",
        "pages": ["保险责任"],
    } if data == pdf_data else {}
    handler.send_document_to_agent = lambda _document, pages: {
        "collection": "insurance_contracts_bge_m3",
        "pages": pages,
    }

    handler.extract_policy_document(document["id"])

    status, payload = handler.responses[0]
    assert status == 200
    assert payload["document"]["extractionStatus"] == "complete"
    assert payload["document"]["indexStatus"] == "indexed"
    assert payload["document"]["policyIds"] == ["policy-42"]
    assert payload["document"]["pageCount"] == 1
    assert document_path(documents, document["id"]).read_bytes() == pdf_data
    assert get_document(database, document["id"], include_text=True)["extractedText"] == "保险责任"


def test_put_policy_documents_replaces_associations(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server.LocalAppHandler, "require_user", lambda *_args, **_kwargs: True)
    create_policy(database, {
        "id": "policy-42",
        "name": "家庭医疗险",
        "insured": "林先生",
        "startDate": "2026-01-01",
    })
    document = create_document(
        database,
        tmp_path / "policy-documents",
        "medical-terms.pdf",
        b"%PDF-1.7 terms",
        page_count=1,
        extracted_text="保险责任",
        pages=["保险责任"],
        metadata={},
    )
    handler = FakeHandler({"documentIds": [document["id"]]})
    handler.path = "/api/policies/policy-42/documents"

    handler.do_PUT()

    assert handler.responses == [(200, {
        "policyId": "policy-42",
        "documentIds": [document["id"]],
    })]
    assert get_document(database, document["id"])["policyIds"] == ["policy-42"]


def test_contract_metadata_falls_back_to_filename_without_inventing_company():
    metadata = server.extract_term_metadata("", "家庭医疗保险条款.pdf")

    assert metadata == {
        "productName": "家庭医疗保险条款",
        "productNameSource": "filename",
        "company": "",
        "filingNumber": "",
        "companySource": "",
    }


def test_upload_policy_document_keeps_original_when_agent_indexing_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "POLICY_DATABASE", tmp_path / "ff.sqlite3")
    monkeypatch.setattr(server, "DOCUMENT_DIRECTORY", tmp_path / "policy-documents")
    pdf_data = b"%PDF-1.7 terms"
    handler = FakeHandler({})
    handler.headers = {
        "Content-Length": str(len(pdf_data)),
        "X-Contract-Filename": "terms.pdf",
    }
    handler.rfile = io.BytesIO(pdf_data)
    handler.extract_pdf_data = lambda _data: {
        "pageCount": 1,
        "text": "保险责任",
        "pages": ["保险责任"],
    }

    def fail_index(_document, _data):
        raise RuntimeError("Agent unavailable")

    handler.send_document_to_agent = fail_index

    handler.upload_policy_document()

    status, payload = handler.responses[0]
    saved = payload["document"]
    assert status == 201
    assert saved["indexStatus"] == "failed"
    assert "Agent unavailable" in saved["indexError"]
    assert document_path(server.DOCUMENT_DIRECTORY, saved["id"]).read_bytes() == pdf_data