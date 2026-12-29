"""SQLite-backed structured policy storage and payment calculations."""

import json
import math
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


PERIODS_PER_YEAR = {
    "yearly": 1,
    "half-yearly": 2,
    "quarterly": 4,
    "monthly": 12,
}
POLICY_FIELDS = (
    "id", "name", "company", "policyNumber", "insured", "insuredMemberId", "type", "coverage",
    "premium", "frequency", "termYears", "startDate", "paidInstallments",
    "paidInstallmentsMode", "coverageEnd", "beneficiary", "bonusStart",
    "payoutFrequency", "payoutAmount", "returnRate", "notes", "createdAt", "updatedAt",
)


class PolicyValidationError(ValueError):
    """Raised when policy input does not match the public schema."""


class PolicyNotFoundError(KeyError):
    """Raised when a requested policy does not exist."""


def initialize_store(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS policies (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                name TEXT NOT NULL,
                company TEXT NOT NULL,
                policy_number TEXT NOT NULL,
                insured TEXT NOT NULL,
                type TEXT NOT NULL,
                frequency TEXT NOT NULL,
                start_date TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS policies_name ON policies(name);
            CREATE INDEX IF NOT EXISTS policies_company ON policies(company);
            CREATE INDEX IF NOT EXISTS policies_insured ON policies(insured);
            CREATE INDEX IF NOT EXISTS policies_start_date ON policies(start_date);
            CREATE TABLE IF NOT EXISTS policy_document_links (
                policy_id TEXT NOT NULL,
                document_id TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                PRIMARY KEY(policy_id, document_id)
            );
            CREATE INDEX IF NOT EXISTS policy_document_links_document
                ON policy_document_links(document_id);
            """
        )
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(policies)")}
        if "cash_value_status" in columns:
            connection.execute(
                """
                CREATE TABLE policies_without_cash_value_status (
                    id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    name TEXT NOT NULL,
                    company TEXT NOT NULL,
                    policy_number TEXT NOT NULL,
                    insured TEXT NOT NULL,
                    type TEXT NOT NULL,
                    frequency TEXT NOT NULL,
                    start_date TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO policies_without_cash_value_status(
                    id, data, name, company, policy_number, insured, type,
                    frequency, start_date, updated_at
                )
                SELECT id, data, name, company, policy_number, insured, type,
                       frequency, start_date, updated_at
                FROM policies
                """
            )
            connection.execute("DROP TABLE policies")
            connection.execute(
                "ALTER TABLE policies_without_cash_value_status RENAME TO policies"
            )
            connection.execute("CREATE INDEX policies_name ON policies(name)")
            connection.execute("CREATE INDEX policies_company ON policies(company)")
            connection.execute("CREATE INDEX policies_insured ON policies(insured)")
            connection.execute("CREATE INDEX policies_start_date ON policies(start_date)")
        for policy_id, data in connection.execute(
            "SELECT id, data FROM policies"
        ).fetchall():
            policy = json.loads(data)
            if "cashValueStatus" in policy:
                del policy["cashValueStatus"]
                connection.execute(
                    "UPDATE policies SET data = ? WHERE id = ?",
                    (json.dumps(policy, ensure_ascii=False), policy_id),
                )


def _parse_date(value: Any, field: str, *, required: bool = False) -> str:
    text = str(value or "").strip()
    if not text:
        if required:
            raise PolicyValidationError(f"{field} 不能为空。")
        return ""
    try:
        date.fromisoformat(text)
    except ValueError as error:
        raise PolicyValidationError(f"{field} 必须是 YYYY-MM-DD。") from error
    return text


def _number(value: Any, field: str, *, minimum: float = 0, integer: bool = False) -> int | float:
    if value == "" or value is None:
        if minimum == 0:
            return 0
        raise PolicyValidationError(f"{field} 不能为空。")
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise PolicyValidationError(f"{field} 必须是数字。") from error
    if not math.isfinite(number) or number < minimum:
        raise PolicyValidationError(f"{field} 必须大于或等于 {minimum}。")
    if integer:
        if not number.is_integer():
            raise PolicyValidationError(f"{field} 必须是整数。")
        return int(number)
    return int(number) if number.is_integer() else number


def normalize_policy(value: Any, *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PolicyValidationError("保单必须是 JSON 对象。")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    policy_id = str(value.get("id") or (existing or {}).get("id") or f"policy-{uuid.uuid4().hex}").strip()
    if len(policy_id) > 120 or not policy_id or policy_id in {".", ".."}:
        raise PolicyValidationError("保单 ID 无效。")
    name = str(value.get("name", "")).strip()
    insured = str(value.get("insured", "")).strip()
    frequency = str(value.get("frequency", "yearly")).strip()
    if not name or len(name) > 80:
        raise PolicyValidationError("产品名称必须为 1 到 80 字。")
    if not insured or len(insured) > 60:
        raise PolicyValidationError("被保险人必须为 1 到 60 字。")
    if frequency not in PERIODS_PER_YEAR:
        raise PolicyValidationError("缴费频率无效。")

    text_limits = {
        "company": 80, "policyNumber": 80, "type": 20, "coverage": 240,
        "beneficiary": 100, "payoutFrequency": 20, "notes": 240,
    }
    normalized: dict[str, Any] = {
        "id": policy_id,
        "name": name,
        "insured": insured,
        "insuredMemberId": str(value.get("insuredMemberId", "")).strip(),
        "premium": _number(value.get("premium", 0), "每期保费"),
        "frequency": frequency,
        "termYears": _number(value.get("termYears", 1), "缴费年限", minimum=1, integer=True),
        "startDate": _parse_date(value.get("startDate"), "生效日期", required=True),
        "paidInstallments": _number(value.get("paidInstallments", 0), "已缴期数", integer=True),
        "paidInstallmentsMode": str(value.get("paidInstallmentsMode") or "manual"),
        "coverageEnd": _parse_date(value.get("coverageEnd"), "保障到期日"),
        "bonusStart": _parse_date(value.get("bonusStart"), "回馈开始日"),
        "payoutAmount": _number(value.get("payoutAmount", 0), "每次领取额度"),
        "returnRate": _number(value.get("returnRate", 0), "预期收益率"),
        "createdAt": str((existing or {}).get("createdAt") or value.get("createdAt") or now),
        "updatedAt": now,
    }
    if normalized["paidInstallmentsMode"] not in {"auto", "manual"}:
        raise PolicyValidationError("已缴期数模式无效。")
    for field, limit in text_limits.items():
        text = str(value.get(field, "")).strip()
        if len(text) > limit:
            raise PolicyValidationError(f"{field} 不能超过 {limit} 字。")
        normalized[field] = text
    if normalized["payoutFrequency"] and normalized["payoutFrequency"] not in PERIODS_PER_YEAR | {"once": 1}:
        raise PolicyValidationError("领取频次无效。")
    return {field: normalized.get(field, "") for field in POLICY_FIELDS}


def _write_policy(connection: sqlite3.Connection, policy: dict[str, Any]) -> None:
    connection.execute(
        """
        INSERT INTO policies(id, data, name, company, policy_number, insured, type, frequency, start_date, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            data=excluded.data,
            name=excluded.name,
            company=excluded.company,
            policy_number=excluded.policy_number,
            insured=excluded.insured,
            type=excluded.type,
            frequency=excluded.frequency,
            start_date=excluded.start_date,
            updated_at=excluded.updated_at
        """,
        (
            policy["id"], json.dumps(policy, ensure_ascii=False), policy["name"],
            policy["company"], policy["policyNumber"], policy["insured"],
            policy["type"], policy["frequency"], policy["startDate"], policy["updatedAt"],
        ),
    )


def create_policy(database_path: Path, value: Any) -> dict[str, Any]:
    initialize_store(database_path)
    policy = normalize_policy(value)
    with sqlite3.connect(database_path) as connection:
        _write_policy(connection, policy)
    return policy


def get_policy(database_path: Path, policy_id: str) -> dict[str, Any] | None:
    initialize_store(database_path)
    with sqlite3.connect(database_path) as connection:
        row = connection.execute("SELECT data FROM policies WHERE id = ?", (policy_id,)).fetchone()
    return json.loads(row[0]) if row else None


def update_policy(database_path: Path, policy_id: str, value: Any) -> dict[str, Any]:
    existing = get_policy(database_path, policy_id)
    if existing is None:
        raise PolicyNotFoundError(policy_id)
    if not isinstance(value, dict):
        raise PolicyValidationError("保单必须是 JSON 对象。")
    merged = {**existing, **value, "id": policy_id}
    policy = normalize_policy(merged, existing=existing)
    with sqlite3.connect(database_path) as connection:
        _write_policy(connection, policy)
    return policy


def delete_policy(database_path: Path, policy_id: str) -> bool:
    initialize_store(database_path)
    from cash_value_store import initialize_cash_value_store

    initialize_cash_value_store(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "DELETE FROM policy_cash_value_records WHERE policy_id = ?", (policy_id,)
        )
        connection.execute(
            "DELETE FROM policy_document_links WHERE policy_id = ?", (policy_id,)
        )
        cursor = connection.execute("DELETE FROM policies WHERE id = ?", (policy_id,))
        return cursor.rowcount > 0


def list_policies(database_path: Path, *, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
    initialize_store(database_path)
    term = query.strip()
    with sqlite3.connect(database_path) as connection:
        if term:
            like = f"%{term}%"
            rows = connection.execute(
                """SELECT data FROM policies
                   WHERE name LIKE ? OR company LIKE ? OR insured LIKE ? OR policy_number LIKE ? OR type LIKE ?
                   ORDER BY updated_at DESC LIMIT ?""",
                (like, like, like, like, like, max(1, min(int(limit), 500))),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT data FROM policies ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
    return [json.loads(row[0]) for row in rows]


def list_policy_insured_names(database_path: Path) -> list[str]:
    initialize_store(database_path)
    with sqlite3.connect(database_path) as connection:
        return [row[0] for row in connection.execute(
            "SELECT DISTINCT insured FROM policies WHERE insured != ''"
        )]


def find_named_policies(
    database_path: Path, name: str, insured: str = "",
) -> list[dict[str, Any]]:
    """Return up to two matches so callers can distinguish unique from ambiguous."""
    initialize_store(database_path)
    name = name.casefold()
    insured = insured.strip().casefold()
    matches = []
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT name, insured, data FROM policies ORDER BY updated_at DESC"
        )
        for policy_name, policy_insured, data in rows:
            if name in policy_name.casefold() and (
                not insured or policy_insured.strip().casefold() == insured
            ):
                matches.append(json.loads(data))
                if len(matches) == 2:
                    break
    return matches


def mentions_policy_name(database_path: Path, text: str) -> bool:
    initialize_store(database_path)
    text = text.casefold()
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute("SELECT DISTINCT name FROM policies")
        return any(len(name) >= 2 and name.casefold() in text for (name,) in rows)


def replace_policies(database_path: Path, values: Any) -> list[dict[str, Any]]:
    if not isinstance(values, list):
        raise PolicyValidationError("导入数据必须是保单数组。")
    policies = [normalize_policy(value) for value in values]
    identifiers = [policy["id"] for policy in policies]
    if len(identifiers) != len(set(identifiers)):
        raise PolicyValidationError("导入数据包含重复的保单 ID。")
    initialize_store(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute("DELETE FROM policy_document_links")
        connection.execute("DELETE FROM policies")
        for policy in policies:
            _write_policy(connection, policy)
    return policies


def add_months_clamped(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    last_day = date(year + (month == 12), 1 if month == 12 else month + 1, 1).toordinal() - 1
    day = min(value.day, date.fromordinal(last_day).day)
    return date(year, month, day)


def installment_count(policy: dict[str, Any]) -> int:
    return int(policy["termYears"]) * PERIODS_PER_YEAR[policy["frequency"]]


def paid_installments(policy: dict[str, Any], as_of: date | None = None) -> int:
    total = installment_count(policy)
    if policy.get("paidInstallmentsMode") != "auto":
        return min(total, max(0, int(policy.get("paidInstallments", 0))))
    current = as_of or date.today()
    start = date.fromisoformat(policy["startDate"])
    if start > current:
        return 0
    estimate = 1
    interval_months = 12 // PERIODS_PER_YEAR[policy["frequency"]]
    for index in range(1, total):
        if add_months_clamped(start, index * interval_months) >= current:
            break
        estimate += 1
    return estimate


def payment_schedule(policy: dict[str, Any], *, as_of: date | None = None) -> dict[str, Any]:
    start = date.fromisoformat(policy["startDate"])
    total = installment_count(policy)
    paid = paid_installments(policy, as_of)
    interval_months = 12 // PERIODS_PER_YEAR[policy["frequency"]]
    next_date = add_months_clamped(start, paid * interval_months) if paid < total else None
    return {
        "policyId": policy["id"],
        "policyName": policy["name"],
        "paidInstallments": paid,
        "totalInstallments": total,
        "complete": paid >= total,
        "nextDueDate": next_date.isoformat() if next_date else None,
        "nextAmount": policy["premium"] if next_date else 0,
        "annualPremium": policy["premium"] * PERIODS_PER_YEAR[policy["frequency"]],
    }


def upcoming_payments(
    database_path: Path,
    start_date: date,
    end_date: date,
    *,
    as_of: date | None = None,
) -> list[dict[str, Any]]:
    if end_date < start_date:
        raise PolicyValidationError("结束日期不能早于开始日期。")
    results = []
    for policy in list_policies(database_path, limit=500):
        schedule = payment_schedule(policy, as_of=as_of)
        due = schedule["nextDueDate"]
        if due and start_date.isoformat() <= due <= end_date.isoformat():
            results.append({
                **schedule,
                "currency": "CNY",
                "company": policy["company"],
                "insured": policy["insured"],
            })
    return sorted(results, key=lambda item: (item["nextDueDate"], item["policyName"]))


def family_summary(database_path: Path, *, as_of: date | None = None) -> dict[str, Any]:
    policies = list_policies(database_path, limit=500)
    schedules = [payment_schedule(policy, as_of=as_of) for policy in policies]
    return {
        "policyCount": len(policies),
        "paidPolicyCount": sum(1 for schedule in schedules if schedule["complete"]),
        "activePolicyCount": sum(1 for schedule in schedules if not schedule["complete"]),
        "annualPremium": sum(schedule["annualPremium"] for schedule in schedules if not schedule["complete"]),
        "insuredMembers": sorted({policy["insured"] for policy in policies if policy["insured"]}),
        "policyTypes": sorted({policy["type"] for policy in policies if policy["type"]}),
    }
