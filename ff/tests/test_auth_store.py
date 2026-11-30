import pytest

from auth_store import (
    ADMIN_ROLE,
    READONLY_ROLE,
    LastAdminError,
    ensure_auth_user,
    initialize_member_roles,
    list_auth_users,
    resolve_member_identity,
    set_auth_user_role,
)
from member_store import create_member, get_member, update_member


def test_initial_allowlist_is_bootstrapped_as_admins(tmp_path):
    database = tmp_path / "ff.sqlite3"

    current = ensure_auth_user(
        database,
        "ALICE@example.com",
        "Alice",
        {"Alice@example.com", "bob@example.com"},
    )

    assert current["role"] == ADMIN_ROLE
    users = list_auth_users(database, {"alice@example.com", "bob@example.com"})
    assert {user["email"] for user in users} == {"alice@example.com", "bob@example.com"}
    assert all(user["role"] == ADMIN_ROLE for user in users)
    assert next(user for user in users if user["email"] == "alice@example.com")["display_name"] == "Alice"


def test_new_allowlisted_user_defaults_to_readonly_without_resetting_roles(tmp_path):
    database = tmp_path / "ff.sqlite3"
    initial_allowlist = {"alice@example.com", "bob@example.com"}
    ensure_auth_user(database, "alice@example.com", "Alice", initial_allowlist)
    set_auth_user_role(database, "alice@example.com", READONLY_ROLE)

    current = ensure_auth_user(
        database,
        "carol@example.com",
        "Carol",
        initial_allowlist | {"carol@example.com"},
    )

    users = {
        user["email"]: user
        for user in list_auth_users(database, initial_allowlist | {"carol@example.com"})
    }
    assert current["role"] == READONLY_ROLE
    assert users["alice@example.com"]["role"] == READONLY_ROLE
    assert users["bob@example.com"]["role"] == ADMIN_ROLE
    assert users["carol@example.com"]["role"] == READONLY_ROLE


def test_last_admin_cannot_be_demoted(tmp_path):
    database = tmp_path / "ff.sqlite3"
    ensure_auth_user(database, "alice@example.com", "Alice", {"alice@example.com"})

    with pytest.raises(LastAdminError):
        set_auth_user_role(database, "alice@example.com", READONLY_ROLE)


def test_current_allowlist_is_migrated_to_member_admin_roles(tmp_path):
    database = tmp_path / "ff.sqlite3"
    allowed = {"alice@example.com", "bob@example.com"}
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01", "role": ADMIN_ROLE,
    })
    create_member(database, {
        "id": "bob", "name": "Bob", "birthDate": "1990-01-01",
    })
    ensure_auth_user(database, "alice@example.com", "Alice", allowed)
    ensure_auth_user(database, "bob@example.com", "Bob", allowed)

    initialize_member_roles(database, allowed)

    assert get_member(database, "alice")["role"] == ADMIN_ROLE
    assert get_member(database, "alice")["email"] == "alice@example.com"
    assert get_member(database, "bob")["role"] == ADMIN_ROLE
    assert get_member(database, "bob")["email"] == "bob@example.com"


def test_oidc_identity_binding_uses_member_role_after_name_changes(tmp_path):
    database = tmp_path / "ff.sqlite3"
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01", "role": ADMIN_ROLE,
    })
    create_member(database, {
        "id": "admin-2", "name": "Second Admin", "role": ADMIN_ROLE,
        "birthDate": "1990-01-01",
    })
    initialize_member_roles(database, {"alice@example.com"})
    identity = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Alice", {"alice@example.com"},
    )
    assert identity["status"] == "matched"
    assert identity["role"] == ADMIN_ROLE

    update_member(database, "alice", {"name": "Alice New", "role": READONLY_ROLE})
    resolved = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Different OIDC Name", {"alice@example.com"},
    )

    assert resolved["status"] == "matched"
    assert resolved["member"] == {"id": "alice", "name": "Alice New"}
    assert resolved["role"] == READONLY_ROLE


def test_emails_added_after_initial_bootstrap_default_to_readonly(tmp_path):
    database = tmp_path / "ff.sqlite3"
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01",
    })
    initialize_member_roles(database, {"alice@example.com"})
    create_member(database, {
        "id": "bob", "name": "Bob", "birthDate": "1990-01-01",
    })

    identity = resolve_member_identity(
        database, "https://issuer.example/", "subject-bob", "bob@example.com",
        "Bob", {"alice@example.com", "bob@example.com"},
    )

    assert identity["status"] == "matched"
    assert identity["role"] == READONLY_ROLE


def test_unmatched_initial_admin_transitions_to_member_role_after_linking(tmp_path):
    database = tmp_path / "ff.sqlite3"
    allowed = {"alice@example.com"}
    initialize_member_roles(database, allowed)

    pending = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Alice", allowed,
    )
    assert pending == {"status": "unmatched", "member": None, "role": ADMIN_ROLE}

    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01", "role": ADMIN_ROLE,
    })
    linked = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Alice", allowed,
    )
    assert linked["status"] == "matched"
    assert linked["role"] == ADMIN_ROLE

    create_member(database, {
        "id": "admin-2", "name": "Second Admin", "role": ADMIN_ROLE,
        "birthDate": "1990-01-01",
    })
    update_member(database, "alice", {"role": READONLY_ROLE})
    assert resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Changed Name", allowed,
    )["role"] == READONLY_ROLE


def test_member_role_choice_overrides_pending_bootstrap_grant(tmp_path):
    database = tmp_path / "ff.sqlite3"
    allowed = {"alice@example.com", "bob@example.com"}
    initialize_member_roles(database, allowed)
    create_member(database, {
        "id": "alice", "name": "Alice", "email": "alice@example.com",
        "birthDate": "1990-01-01", "role": READONLY_ROLE,
    })

    identity = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Alice", allowed,
    )

    assert identity["status"] == "matched"
    assert identity["role"] == READONLY_ROLE


def test_ambiguous_member_name_does_not_bind_oidc_identity(tmp_path):
    database = tmp_path / "ff.sqlite3"
    allowed = {"alice@example.com"}
    create_member(database, {
        "id": "alice-1", "name": "Alice", "birthDate": "1990-01-01",
    })
    create_member(database, {
        "id": "alice-2", "name": "Ａｌｉｃｅ", "birthDate": "1990-01-01",
    })
    initialize_member_roles(database, allowed)

    identity = resolve_member_identity(
        database, "https://issuer.example/", "subject-alice", "alice@example.com",
        "Alice", allowed,
    )

    assert identity == {"status": "ambiguous", "member": None, "role": ADMIN_ROLE}


def test_allowlist_migration_does_not_assign_one_member_to_same_name_accounts(tmp_path):
    database = tmp_path / "ff.sqlite3"
    allowed = {"alice@example.com", "alice2@example.com"}
    create_member(database, {
        "id": "alice", "name": "Alice", "birthDate": "1990-01-01",
    })
    ensure_auth_user(database, "alice@example.com", "Alice", allowed)
    ensure_auth_user(database, "alice2@example.com", "Alice", allowed)

    initialize_member_roles(database, allowed)

    member = get_member(database, "alice")
    assert member["email"] == ""
    assert member["role"] == READONLY_ROLE