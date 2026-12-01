import io
import json

import server
from policy_store import create_policy


class FakeHandler(server.LocalAppHandler):
    def __init__(self, body=None, headers=None):
        encoded = json.dumps(body or {}).encode("utf-8")
        self.headers = {"Content-Length": str(len(encoded)), **(headers or {})}
        self.rfile = io.BytesIO(encoded)
        self.responses = []

    def send_json(self, status, data, headers=None):
        self.responses.append((status, data))


def _create_policy(database):
    create_policy(database, {
        "id": "policy-1",
        "name": "储蓄险",
        "insured": "林先生",
        "startDate": "2020-01-01",
    })


def test_actual_record_routes_create_list_and_patch(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    _create_policy(database)

    create = FakeHandler({
        "record": {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": "123.45",
            "sourceType": "manual",
        }
    })
    create.path = "/api/policies/policy-1/cash-values"
    create.do_POST()
    record = create.responses[0][1]["record"]

    assert create.responses[0][0] == 201
    assert record["cashValue"] == "123.45"
    listing = FakeHandler()
    listing.path = "/api/policies/policy-1/cash-values"
    listing.do_GET()
    assert listing.responses == [(200, {"records": [record]})]

    update = FakeHandler({"record": {"cashValue": None, "surrenderValue": "100.00"}})
    update.path = "/api/cash-value-records/" + record["id"]
    update.do_PATCH()
    assert update.responses[0][0] == 200
    assert update.responses[0][1]["record"]["cashValue"] is None
    assert update.responses[0][1]["record"]["surrenderValue"] == "100.00"


def test_actual_record_route_rejects_json_float_amount(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    _create_policy(database)
    handler = FakeHandler({
        "record": {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": 0.1,
            "sourceType": "manual",
        }
    })
    handler.path = "/api/policies/policy-1/cash-values"

    handler.do_POST()

    assert handler.responses[0][0] == 400
    assert "不能使用 JSON 浮点数" in handler.responses[0][1]["error"]


def test_projection_routes_create_confirm_and_read(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    _create_policy(database)
    create = FakeHandler({
        "projection": {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "insurer_illustration",
            "points": [{
                "targetDate": "2030-01-01",
                "projectionBasis": "guaranteed",
                "cashValue": "100",
            }],
        }
    })
    create.path = "/api/policies/policy-1/cash-value-projections"
    create.do_POST()
    projection = create.responses[0][1]["projection"]
    assert create.responses[0][0] == 201
    assert projection["status"] == "draft"

    confirm = FakeHandler()
    confirm.path = "/api/cash-value-projections/" + projection["id"] + "/confirm"
    confirm.do_POST()
    assert confirm.responses[0][0] == 200
    assert confirm.responses[0][1]["projection"]["status"] == "confirmed"

    listing = FakeHandler()
    listing.path = "/api/policies/policy-1/cash-value-projections"
    listing.do_GET()
    assert listing.responses[0][1]["projections"][0]["status"] == "confirmed"


def test_read_only_user_can_read_but_cannot_write_cash_values(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    monkeypatch.setattr(server, "AUTH_ENABLED", True)
    monkeypatch.setattr(server, "OIDC_REDIRECT_URI", "https://ff.example/auth/callback")
    monkeypatch.setattr(server.LocalAppHandler, "session_user", lambda _self: {
        "email": "family@example.com",
        "role": "readonly",
    })
    _create_policy(database)
    headers = {"Origin": "https://ff.example"}
    write = FakeHandler({
        "record": {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": "10",
            "sourceType": "manual",
        }
    }, headers=headers)
    write.path = "/api/policies/policy-1/cash-values"

    write.do_POST()

    assert write.responses == [(403, {"error": "此操作需要管理员权限。"})]
    read = FakeHandler(headers=headers)
    read.path = "/api/policies/policy-1/cash-values"
    read.do_GET()
    assert read.responses == [(200, {"records": []})]
    timeline = FakeHandler(headers=headers)
    timeline.path = "/api/cash-value-timeline"
    timeline.do_GET()
    assert timeline.responses[0][0] == 200
    assert timeline.responses[0][1]["currencies"] == []


def test_cash_value_timeline_route_includes_confirmed_forecasts(monkeypatch, tmp_path):
    database = tmp_path / "ff.sqlite3"
    monkeypatch.setattr(server, "POLICY_DATABASE", database)
    _create_policy(database)
    projection = server.create_cash_value_projection(database, "policy-1", {
        "currency": "CNY",
        "projectionDate": "2026-01-01",
        "sourceType": "insurer_illustration",
        "points": [{
            "targetDate": "2030-01-01",
            "projectionBasis": "guaranteed",
            "cashValue": "1234.50",
        }],
    })
    server.confirm_cash_value_projection(database, projection["id"])
    handler = FakeHandler()
    handler.path = "/api/cash-value-timeline"

    handler.do_GET()

    assert handler.responses[0][0] == 200
    result = handler.responses[0][1]
    assert result["currencies"] == []
    assert result["projectionCurrencies"][0]["currency"] == "CNY"
    assert result["projectionCurrencies"][0]["points"][0]["year"] == 2030
    assert result["projectionCurrencies"][0]["points"][0]["guaranteed"]["total"] == "1234.50"
