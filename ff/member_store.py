"""SQLite-backed family member profiles and age calculations."""

import json
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


MEMBER_FIELDS = (
    "id", "name", "relationship", "birthDate", "gender", "occupationCategory",
    "isPrimary", "notes", "createdAt", "updatedAt",
)
ALLOWED_RELATIONSHIPS = {"本人", "配偶", "子女", "父母", "其他"}
ALLOWED_GENDERS = {"", "女", "男", "其他", "不填写"}


class MemberValidationError(ValueError):
    """Raised when a family member payload is invalid."""


class MemberNotFoundError(KeyError):
    """Raised when a requested member does not exist."""


def initialize_member_store(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS members (
                id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                name TEXT NOT NULL,
                relationship TEXT NOT NULL,
                birth_date TEXT NOT NULL,
                is_primary INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS members_name ON members(name);
            CREATE INDEX IF NOT EXISTS members_relationship ON members(relationship);
            """
        )


def calculate_age(birth_date: str, as_of: date | None = None) -> int:
    born = date.fromisoformat(birth_date)
    current = as_of or date.today()
    if born > current:
        raise MemberValidationError("出生日期不能晚于查询日期。")
    return current.year - born.year - ((current.month, current.day) < (born.month, born.day))


def normalize_member(value: Any, *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MemberValidationError("家庭成员必须是 JSON 对象。")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    member_id = str(value.get("id") or (existing or {}).get("id") or f"member-{uuid.uuid4().hex}").strip()
    if not member_id or len(member_id) > 120 or member_id in {".", ".."}:
        raise MemberValidationError("成员 ID 无效。")
    name = str(value.get("name", "")).strip()
    relationship = str(value.get("relationship", "其他")).strip()
    birth_date = str(value.get("birthDate", "")).strip()
    gender = str(value.get("gender", "")).strip()
    occupation = str(value.get("occupationCategory", "")).strip()
    notes = str(value.get("notes", "")).strip()
    if not name or len(name) > 60:
        raise MemberValidationError("成员姓名必须为 1 到 60 字。")
    if relationship not in ALLOWED_RELATIONSHIPS:
        raise MemberValidationError("家庭关系无效。")
    if not birth_date:
        raise MemberValidationError("出生日期不能为空。")
    try:
        born = date.fromisoformat(birth_date)
    except ValueError as error:
        raise MemberValidationError("出生日期必须是 YYYY-MM-DD。") from error
    if born > date.today():
        raise MemberValidationError("出生日期不能晚于今天。")
    if gender not in ALLOWED_GENDERS:
        raise MemberValidationError("性别选项无效。")
    if len(occupation) > 40 or len(notes) > 240:
        raise MemberValidationError("职业类别或备注超过长度限制。")
    return {
        "id": member_id,
        "name": name,
        "relationship": relationship,
        "birthDate": birth_date,
        "gender": gender,
        "occupationCategory": occupation,
        "isPrimary": bool(value.get("isPrimary", False)),
        "notes": notes,
        "createdAt": str((existing or {}).get("createdAt") or value.get("createdAt") or now),
        "updatedAt": now,
    }


def _write_member(connection: sqlite3.Connection, member: dict[str, Any]) -> None:
    connection.execute(
        """
        INSERT INTO members(id, data, name, relationship, birth_date, is_primary, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            data=excluded.data,
            name=excluded.name,
            relationship=excluded.relationship,
            birth_date=excluded.birth_date,
            is_primary=excluded.is_primary,
            updated_at=excluded.updated_at
        """,
        (
            member["id"], json.dumps(member, ensure_ascii=False), member["name"],
            member["relationship"], member["birthDate"], int(member["isPrimary"]),
            member["updatedAt"],
        ),
    )


def create_member(database_path: Path, value: Any) -> dict[str, Any]:
    initialize_member_store(database_path)
    member = normalize_member(value)
    with sqlite3.connect(database_path) as connection:
        _write_member(connection, member)
    return member


def get_member(database_path: Path, member_id: str) -> dict[str, Any] | None:
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        row = connection.execute("SELECT data FROM members WHERE id = ?", (member_id,)).fetchone()
    return json.loads(row[0]) if row else None


def list_members(database_path: Path, *, query: str = "", limit: int = 100) -> list[dict[str, Any]]:
    initialize_member_store(database_path)
    term = query.strip()
    limit = max(1, min(int(limit), 200))
    with sqlite3.connect(database_path) as connection:
        if term:
            like = f"%{term}%"
            rows = connection.execute(
                "SELECT data FROM members WHERE name LIKE ? OR relationship LIKE ? ORDER BY name LIMIT ?",
                (like, like, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT data FROM members ORDER BY is_primary DESC, name LIMIT ?", (limit,)
            ).fetchall()
    return [json.loads(row[0]) for row in rows]


def update_member(database_path: Path, member_id: str, value: Any) -> dict[str, Any]:
    existing = get_member(database_path, member_id)
    if existing is None:
        raise MemberNotFoundError(member_id)
    if not isinstance(value, dict):
        raise MemberValidationError("家庭成员必须是 JSON 对象。")
    member = normalize_member({**existing, **value, "id": member_id}, existing=existing)
    with sqlite3.connect(database_path) as connection:
        _write_member(connection, member)
    return member


def delete_member(database_path: Path, member_id: str) -> bool:
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        cursor = connection.execute("DELETE FROM members WHERE id = ?", (member_id,))
    return cursor.rowcount > 0


def member_view(member: dict[str, Any], *, as_of: date | None = None) -> dict[str, Any]:
    return {
        "id": member["id"],
        "name": member["name"],
        "relationship": member["relationship"],
        "age": calculate_age(member["birthDate"], as_of),
        "gender": member["gender"],
        "isPrimary": member["isPrimary"],
        "occupationCategory": member["occupationCategory"],
    }


def age_summary(database_path: Path, *, as_of: date | None = None) -> list[dict[str, Any]]:
    return sorted(
        [member_view(member, as_of=as_of) for member in list_members(database_path, limit=200)],
        key=lambda item: (item["relationship"], item["name"]),
    )


def member_insurance_summaries(database_path: Path, *, as_of: date | None = None) -> list[dict[str, Any]]:
    initialize_member_store(database_path)
    members = list_members(database_path, limit=200)
    with sqlite3.connect(database_path) as connection:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='policies'"
        ).fetchone()
        policies = [json.loads(row[0]) for row in connection.execute("SELECT data FROM policies").fetchall()] if exists else []
    result = []
    for member in members:
        linked = [
            policy for policy in policies
            if policy.get("insuredMemberId") == member["id"] or (
                not policy.get("insuredMemberId") and policy.get("insured") == member["name"]
            )
        ]
        result.append({
            **member_view(member, as_of=as_of),
            "policyCount": len(linked),
            "annualPremium": sum(
                policy.get("premium", 0) * {"yearly": 1, "half-yearly": 2, "quarterly": 4, "monthly": 12}.get(policy.get("frequency"), 1)
                for policy in linked
            ),
            "policyTypes": sorted({policy.get("type", "") for policy in linked if policy.get("type")}),
            "policyIds": [policy.get("id") for policy in linked],
        })
    return result
