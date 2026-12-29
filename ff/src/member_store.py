"""SQLite-backed family member profiles and age calculations."""

import json
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


MEMBER_FIELDS = (
    "id", "name", "email", "role", "relationship", "birthDate", "gender",
    "occupationCategory", "isPrimary", "notes", "createdAt", "updatedAt",
)
ALLOWED_RELATIONSHIPS = {"本人", "配偶", "子女", "父母", "其他"}
ALLOWED_GENDERS = {"", "女", "男", "其他", "不填写"}
ALLOWED_ROLES = {"admin", "readonly"}


class MemberValidationError(ValueError):
    """Raised when a family member payload is invalid."""


class MemberNotFoundError(KeyError):
    """Raised when a requested member does not exist."""


class LastAdminMemberError(ValueError):
    """Raised when a change would leave no administrator profiles."""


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
                updated_at TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'readonly'
            );
            CREATE INDEX IF NOT EXISTS members_name ON members(name);
            CREATE INDEX IF NOT EXISTS members_relationship ON members(relationship);
            """
        )
        columns = {row[1] for row in connection.execute("PRAGMA table_info(members)")}
        email_added = "email" not in columns
        role_added = "role" not in columns
        if email_added:
            connection.execute("ALTER TABLE members ADD COLUMN email TEXT NOT NULL DEFAULT ''")
        if role_added:
            connection.execute("ALTER TABLE members ADD COLUMN role TEXT NOT NULL DEFAULT 'readonly'")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS members_email_unique ON members(email COLLATE NOCASE) WHERE email != ''"
        )
        for member_id, data, email, role in connection.execute(
            "SELECT id, data, email, role FROM members"
        ).fetchall():
            member = json.loads(data)
            email = str(member.get("email", email) or "") if email_added else email
            role = str(member.get("role", role) or "readonly") if role_added else role
            if role not in ALLOWED_ROLES:
                role = "readonly"
            if member.get("email") != email or member.get("role") != role:
                member["email"] = email
                member["role"] = role
                connection.execute(
                    "UPDATE members SET data = ?, email = ?, role = ? WHERE id = ?",
                    (json.dumps(member, ensure_ascii=False), email, role, member_id),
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
    email = str(value.get("email", (existing or {}).get("email", ""))).strip().lower()
    role = str(value.get("role", (existing or {}).get("role", "readonly"))).strip()
    relationship = str(value.get("relationship", "其他")).strip()
    birth_date = str(value.get("birthDate", "")).strip()
    gender = str(value.get("gender", "")).strip()
    occupation = str(value.get("occupationCategory", "")).strip()
    notes = str(value.get("notes", "")).strip()
    if not name or len(name) > 60:
        raise MemberValidationError("成员姓名必须为 1 到 60 字。")
    if email and (len(email) > 254 or "@" not in email or any(char.isspace() for char in email)):
        raise MemberValidationError("邮箱格式无效。")
    if role not in ALLOWED_ROLES:
        raise MemberValidationError("成员权限无效。")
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
        "email": email,
        "role": role,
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
        INSERT INTO members(id, data, name, relationship, birth_date, is_primary, updated_at, email, role)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            data=excluded.data,
            name=excluded.name,
            relationship=excluded.relationship,
            birth_date=excluded.birth_date,
            is_primary=excluded.is_primary,
            updated_at=excluded.updated_at,
            email=excluded.email,
            role=excluded.role
        """,
        (
            member["id"], json.dumps(member, ensure_ascii=False), member["name"],
            member["relationship"], member["birthDate"], int(member["isPrimary"]),
            member["updatedAt"], member["email"], member["role"],
        ),
    )


def _effective_admin_count(connection: sqlite3.Connection) -> int:
    member_admins = connection.execute(
        "SELECT COUNT(*) FROM members WHERE role = 'admin'"
    ).fetchone()[0]
    tables = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('bootstrap_admin_emails', 'bootstrap_admin_members')"
    ).fetchall()
    if len(tables) != 2:
        return member_admins
    pending_admins = connection.execute(
        """SELECT COUNT(*) FROM bootstrap_admin_emails AS bootstrap
           LEFT JOIN bootstrap_admin_members AS resolved ON resolved.email = bootstrap.email
           WHERE resolved.email IS NULL"""
    ).fetchone()[0]
    return member_admins + pending_admins


def _resolve_bootstrap_admin(connection: sqlite3.Connection, email: str) -> bool:
    if not email:
        return False
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='bootstrap_admin_emails'"
    ).fetchone()
    if not exists:
        return False
    bootstrap_admin = connection.execute(
        "SELECT 1 FROM bootstrap_admin_emails WHERE email = ?", (email,)
    ).fetchone()
    if not bootstrap_admin:
        return False
    resolved = connection.execute(
        "SELECT 1 FROM bootstrap_admin_members WHERE email = ?", (email,)
    ).fetchone()
    if resolved:
        return False
    connection.execute(
        "INSERT OR IGNORE INTO bootstrap_admin_members(email) VALUES(?)", (email,)
    )
    return True


def create_member(database_path: Path, value: Any) -> dict[str, Any]:
    initialize_member_store(database_path)
    member = normalize_member(value)
    try:
        with sqlite3.connect(database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            _write_member(connection, member)
            pending_admin = _resolve_bootstrap_admin(connection, member["email"])
            if pending_admin and member["role"] != "admin" and _effective_admin_count(connection) <= 0:
                raise LastAdminMemberError("至少需要保留一位管理员。")
    except sqlite3.IntegrityError as error:
        raise MemberValidationError("该邮箱已关联到其他成员档案。") from error
    return member


def get_member(database_path: Path, member_id: str) -> dict[str, Any] | None:
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        row = connection.execute("SELECT data FROM members WHERE id = ?", (member_id,)).fetchone()
    return json.loads(row[0]) if row else None


def list_member_names(database_path: Path) -> list[str]:
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        return [row[0] for row in connection.execute("SELECT name FROM members")]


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
    if not isinstance(value, dict):
        raise MemberValidationError("家庭成员必须是 JSON 对象。")
    initialize_member_store(database_path)
    try:
        with sqlite3.connect(database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT data FROM members WHERE id = ?", (member_id,)).fetchone()
            if row is None:
                raise MemberNotFoundError(member_id)
            existing = json.loads(row[0])
            member = normalize_member({**existing, **value, "id": member_id}, existing=existing)
            if existing.get("role", "readonly") == "admin" and member["role"] != "admin":
                if _effective_admin_count(connection) <= 1:
                    raise LastAdminMemberError("至少需要保留一位管理员。")
            _write_member(connection, member)
            pending_admin = _resolve_bootstrap_admin(connection, member["email"])
            if pending_admin and member["role"] != "admin" and _effective_admin_count(connection) <= 0:
                raise LastAdminMemberError("至少需要保留一位管理员。")
    except sqlite3.IntegrityError as error:
        raise MemberValidationError("该邮箱已关联到其他成员档案。") from error
    return member


def delete_member(database_path: Path, member_id: str) -> bool:
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT role FROM members WHERE id = ?", (member_id,)).fetchone()
        if row is None:
            return False
        if row[0] == "admin":
            if _effective_admin_count(connection) <= 1:
                raise LastAdminMemberError("至少需要保留一位管理员。")
        cursor = connection.execute("DELETE FROM members WHERE id = ?", (member_id,))
        if cursor.rowcount:
            tables = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_identities'"
            ).fetchone()
            if tables:
                connection.execute("DELETE FROM auth_identities WHERE member_id = ?", (member_id,))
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


def query_member_policies(
    database_path: Path,
    member_name: Any,
    *,
    member_id: Any = "",
    policy_type: Any = "",
    limit: int = 50,
) -> dict[str, Any]:
    if not isinstance(member_name, str) or not member_name.strip() or len(member_name.strip()) > 60:
        raise MemberValidationError("成员姓名必须为 1 到 60 字。")
    if not isinstance(member_id, str) or len(member_id) > 120:
        raise MemberValidationError("成员 ID 无效。")
    if not isinstance(policy_type, str) or len(policy_type) > 40:
        raise MemberValidationError("险种筛选条件无效。")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise MemberValidationError("limit 必须是 1 到 50 之间的整数。")

    def normalized_name(value: Any) -> str:
        return "".join(str(value or "").split()).casefold()

    requested_name = normalized_name(member_name)
    requested_member_id = member_id.strip()
    requested_type = "".join(policy_type.split()).casefold()
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        members = [
            json.loads(row[0])
            for row in connection.execute("SELECT data FROM members ORDER BY name, id")
        ]
        member_matches = [
            member for member in members
            if normalized_name(member.get("name")) == requested_name
        ]
        if requested_member_id:
            member_matches = [
                member for member in member_matches
                if member.get("id") == requested_member_id
            ]
            if not member_matches:
                raise MemberValidationError("成员姓名与成员 ID 不匹配。")
        if len(member_matches) > 1:
            candidates = [
                {
                    "id": member["id"],
                    "name": member["name"],
                    "relationship": member["relationship"],
                }
                for member in member_matches
            ]
            return {
                "memberMatch": "ambiguous",
                "member": None,
                "candidates": candidates,
                "policies": [],
                "totalCount": 0,
                "truncated": False,
            }

        has_policies = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'policies'"
        ).fetchone()
        stored_policies = (
            [json.loads(row[0]) for row in connection.execute("SELECT data FROM policies")]
            if has_policies else []
        )

    member = member_matches[0] if member_matches else None
    if member:
        linked_policies = [
            policy for policy in stored_policies
            if policy.get("insuredMemberId") == member["id"] or (
                not policy.get("insuredMemberId")
                and normalized_name(policy.get("insured")) == requested_name
            )
        ]
        member_match = "matched"
        member_result = {
            "id": member["id"],
            "name": member["name"],
            "relationship": member["relationship"],
        }
    else:
        linked_policies = [
            policy for policy in stored_policies
            if normalized_name(policy.get("insured")) == requested_name
        ]
        member_match = "policy_name_only" if linked_policies else "not_found"
        member_result = None

    if requested_type:
        linked_policies = [
            policy for policy in linked_policies
            if requested_type in "".join(str(policy.get("type") or "").split()).casefold()
        ]
    linked_policies.sort(key=lambda policy: (
        str(policy.get("name") or "").casefold(),
        str(policy.get("startDate") or ""),
        str(policy.get("id") or ""),
    ))
    total_count = len(linked_policies)
    return {
        "memberMatch": member_match,
        "member": member_result,
        "candidates": [],
        "policies": [
            {
                key: policy.get(key, "")
                for key in ("id", "name", "company", "type", "coverage", "startDate")
            }
            for policy in linked_policies[:limit]
        ],
        "totalCount": total_count,
        "truncated": total_count > limit,
    }
