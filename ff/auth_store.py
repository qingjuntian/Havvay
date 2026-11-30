"""SQLite-backed user roles for OIDC-authenticated FF accounts."""

import json
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


ADMIN_ROLE = "admin"
READONLY_ROLE = "readonly"
VALID_ROLES = {ADMIN_ROLE, READONLY_ROLE}


class AuthUserNotFoundError(KeyError):
    pass


class InvalidRoleError(ValueError):
    pass


class LastAdminError(ValueError):
    pass


def initialize_auth_store(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                email TEXT PRIMARY KEY COLLATE NOCASE,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'readonly')),
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS auth_identities (
                issuer TEXT NOT NULL,
                subject TEXT NOT NULL,
                member_id TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL COLLATE NOCASE,
                PRIMARY KEY (issuer, subject)
            );
            CREATE TABLE IF NOT EXISTS bootstrap_admin_emails (
                email TEXT PRIMARY KEY COLLATE NOCASE
            );
            CREATE TABLE IF NOT EXISTS bootstrap_admin_members (
                email TEXT PRIMARY KEY COLLATE NOCASE
            );
            """
        )


def ensure_auth_user(
    database_path: Path,
    email: str,
    display_name: str,
    allowed_emails: set[str],
) -> dict:
    initialize_auth_store(database_path)
    normalized_email = email.strip().lower()
    normalized_allowed = {item.strip().lower() for item in allowed_emails if item.strip()}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        bootstrap = connection.execute(
            "SELECT value FROM auth_settings WHERE key = 'roles_bootstrapped'"
        ).fetchone()
        if bootstrap is None:
            for allowed_email in normalized_allowed:
                connection.execute(
                    """INSERT INTO auth_users(email, display_name, role, updated_at)
                       VALUES(?, ?, ?, ?)
                       ON CONFLICT(email) DO UPDATE SET role = excluded.role""",
                    (allowed_email, allowed_email, ADMIN_ROLE, now),
                )
            connection.execute(
                "INSERT INTO auth_settings(key, value) VALUES('roles_bootstrapped', 'true')"
            )
        else:
            for allowed_email in normalized_allowed:
                connection.execute(
                    """INSERT OR IGNORE INTO auth_users(email, display_name, role, updated_at)
                       VALUES(?, ?, ?, ?)""",
                    (allowed_email, allowed_email, READONLY_ROLE, now),
                )

        connection.execute(
            """INSERT INTO auth_users(email, display_name, role, updated_at)
               VALUES(?, ?, ?, ?)
               ON CONFLICT(email) DO UPDATE SET
                   display_name = excluded.display_name,
                   updated_at = excluded.updated_at""",
            (normalized_email, display_name.strip() or normalized_email, READONLY_ROLE, now),
        )

    return get_auth_user(database_path, normalized_email)


def get_auth_user(database_path: Path, email: str) -> dict | None:
    initialize_auth_store(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT email, display_name, role, updated_at FROM auth_users WHERE email = ?",
            (email.strip().lower(),),
        ).fetchone()
    return dict(row) if row else None


def list_auth_users(database_path: Path, allowed_emails: set[str]) -> list[dict]:
    initialize_auth_store(database_path)
    allowed = {item.strip().lower() for item in allowed_emails if item.strip()}
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT email, display_name, role, updated_at FROM auth_users ORDER BY display_name COLLATE NOCASE"
        ).fetchall()
    return [dict(row) for row in rows if row["email"].lower() in allowed]


def set_auth_user_role(database_path: Path, email: str, role: str) -> dict:
    if role not in VALID_ROLES:
        raise InvalidRoleError("用户角色无效。")
    initialize_auth_store(database_path)
    normalized_email = email.strip().lower()
    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT role FROM auth_users WHERE email = ?", (normalized_email,)
        ).fetchone()
        if row is None:
            raise AuthUserNotFoundError(normalized_email)
        if row[0] == ADMIN_ROLE and role == READONLY_ROLE:
            admin_count = connection.execute(
                "SELECT COUNT(*) FROM auth_users WHERE role = ?", (ADMIN_ROLE,)
            ).fetchone()[0]
            if admin_count <= 1:
                raise LastAdminError("至少需要保留一位管理员。")
        connection.execute(
            "UPDATE auth_users SET role = ?, updated_at = ? WHERE email = ?",
            (role, datetime.now(timezone.utc).isoformat(timespec="seconds"), normalized_email),
        )
    return get_auth_user(database_path, normalized_email)


def _normalized_name(value: object) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def initialize_member_roles(database_path: Path, allowed_emails: set[str]) -> None:
    from member_store import initialize_member_store

    initialize_auth_store(database_path)
    initialize_member_store(database_path)
    allowed = {item.strip().lower() for item in allowed_emails if item.strip()}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with sqlite3.connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        migrated = connection.execute(
            "SELECT value FROM auth_settings WHERE key = 'member_roles_migrated'"
        ).fetchone()
        if migrated:
            return

        profiles = []
        for member_id, data, email, role in connection.execute(
            "SELECT id, data, email, role FROM members"
        ):
            profiles.append({
                "id": member_id,
                "data": json.loads(data),
                "email": email.lower(),
                "role": role,
            })
        legacy_names = {
            email.lower(): display_name
            for email, display_name in connection.execute(
                "SELECT email, display_name FROM auth_users"
            )
        }

        candidate_matches = {}
        for email in sorted(allowed):
            matches = [profile for profile in profiles if profile["email"] == email]
            legacy_name = legacy_names.get(email, "")
            if not matches and legacy_name and _normalized_name(legacy_name) != _normalized_name(email):
                matches = [
                    profile for profile in profiles
                    if _normalized_name(profile["data"].get("name")) == _normalized_name(legacy_name)
                    and profile["email"] in ("", email)
                ]
            if len(matches) == 1:
                candidate_matches[email] = matches[0]

        assignments_by_member = {}
        for email, profile in candidate_matches.items():
            assignments_by_member.setdefault(profile["id"], []).append(email)

        for email in sorted(allowed):
            connection.execute(
                "INSERT OR IGNORE INTO bootstrap_admin_emails(email) VALUES(?)", (email,)
            )
            profile = candidate_matches.get(email)
            if profile is None or len(assignments_by_member[profile["id"]]) != 1:
                continue

            if profile["email"] not in ("", email):
                continue
            member = profile["data"]
            member["email"] = email
            member["role"] = ADMIN_ROLE
            connection.execute(
                "UPDATE members SET data = ?, email = ?, role = ? WHERE id = ?",
                (json.dumps(member, ensure_ascii=False), email, ADMIN_ROLE, profile["id"]),
            )
            profile["email"] = email
            profile["role"] = ADMIN_ROLE
            connection.execute(
                "INSERT OR IGNORE INTO bootstrap_admin_members(email) VALUES(?)", (email,)
            )

        connection.execute(
            "INSERT INTO auth_settings(key, value) VALUES('member_roles_migrated', ?) ",
            (now,),
        )


def resolve_member_identity(
    database_path: Path,
    issuer: str,
    subject: str,
    email: str,
    display_name: str,
    allowed_emails: set[str],
) -> dict:
    normalized_email = email.strip().lower()
    allowed = {item.strip().lower() for item in allowed_emails if item.strip()}
    if normalized_email not in allowed or not issuer.strip() or not subject.strip():
        return {"status": "unmatched", "member": None, "role": READONLY_ROLE}

    from member_store import initialize_member_store

    initialize_auth_store(database_path)
    initialize_member_store(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        identity = connection.execute(
            "SELECT member_id FROM auth_identities WHERE issuer = ? AND subject = ?",
            (issuer, subject),
        ).fetchone()
        if identity:
            row = connection.execute(
                "SELECT data, role FROM members WHERE id = ?", (identity["member_id"],)
            ).fetchone()
            if row:
                member = json.loads(row["data"])
                return {
                    "status": "matched",
                    "member": {"id": member["id"], "name": member["name"]},
                    "role": row["role"],
                }
            connection.execute(
                "DELETE FROM auth_identities WHERE issuer = ? AND subject = ?",
                (issuer, subject),
            )

        profiles = [
            {"id": row["id"], "data": json.loads(row["data"]), "email": row["email"].lower(), "role": row["role"]}
            for row in connection.execute("SELECT id, data, email, role FROM members")
        ]
        matches = [profile for profile in profiles if profile["email"] == normalized_email]
        if not matches:
            normalized_name = _normalized_name(display_name)
            matches = [
                profile for profile in profiles
                if normalized_name
                and _normalized_name(profile["data"].get("name")) == normalized_name
                and profile["email"] in ("", normalized_email)
            ]
        bootstrap_admin = connection.execute(
            "SELECT 1 FROM bootstrap_admin_emails WHERE email = ?", (normalized_email,)
        ).fetchone()
        bootstrap_applied = connection.execute(
            "SELECT 1 FROM bootstrap_admin_members WHERE email = ?", (normalized_email,)
        ).fetchone()
        pending_bootstrap_admin = bool(bootstrap_admin and not bootstrap_applied)
        if len(matches) != 1:
            return {
                "status": "ambiguous" if matches else "unmatched",
                "member": None,
                "role": ADMIN_ROLE if pending_bootstrap_admin else READONLY_ROLE,
            }

        profile = matches[0]
        linked = connection.execute(
            "SELECT issuer, subject FROM auth_identities WHERE member_id = ?",
            (profile["id"],),
        ).fetchone()
        if linked:
            return {
                "status": "linked",
                "member": None,
                "role": ADMIN_ROLE if pending_bootstrap_admin else READONLY_ROLE,
            }

        role = profile["role"]
        if pending_bootstrap_admin:
            role = ADMIN_ROLE

        member = profile["data"]
        member["email"] = normalized_email
        member["role"] = role
        connection.execute(
            "UPDATE members SET data = ?, email = ?, role = ? WHERE id = ?",
            (json.dumps(member, ensure_ascii=False), normalized_email, role, profile["id"]),
        )
        connection.execute(
            "INSERT INTO auth_identities(issuer, subject, member_id, email) VALUES(?, ?, ?, ?)",
            (issuer, subject, profile["id"], normalized_email),
        )
        if bootstrap_admin:
            connection.execute(
                "INSERT OR IGNORE INTO bootstrap_admin_members(email) VALUES(?)",
                (normalized_email,),
            )
        return {
            "status": "matched",
            "member": {"id": member["id"], "name": member["name"]},
            "role": role,
        }