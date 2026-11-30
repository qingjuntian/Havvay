import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from member_store import (
    LastAdminMemberError,
    MemberValidationError,
    age_summary,
    calculate_age,
    create_member,
    delete_member,
    get_member,
    initialize_member_store,
    member_insurance_summaries,
    update_member,
)
from policy_store import create_policy


class MemberStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "family.sqlite3"
        self.member = {
            "id": "member-1",
            "name": "林先生",
            "relationship": "本人",
            "birthDate": "1990-05-20",
            "isPrimary": True,
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_calculate_age_handles_birthday_boundary(self):
        self.assertEqual(calculate_age("1990-05-20", date(2026, 5, 19)), 35)
        self.assertEqual(calculate_age("1990-05-20", date(2026, 5, 20)), 36)

    def test_rejects_future_birth_date(self):
        with self.assertRaises(MemberValidationError):
            create_member(self.database_path, {**self.member, "birthDate": "2999-01-01"})

    def test_member_email_and_role_are_persisted(self):
        member = create_member(self.database_path, {
            **self.member, "email": " ALICE@example.com ", "role": "admin",
        })

        stored = get_member(self.database_path, member["id"])
        self.assertEqual(stored["email"], "alice@example.com")
        self.assertEqual(stored["role"], "admin")

    def test_member_email_must_be_unique(self):
        create_member(self.database_path, {**self.member, "email": "alice@example.com"})

        with self.assertRaisesRegex(MemberValidationError, "已关联"):
            create_member(self.database_path, {
                **self.member, "id": "member-2", "name": "Alice Two", "email": "ALICE@example.com",
            })

    def test_existing_member_schema_migrates_with_safe_defaults(self):
        with sqlite3.connect(self.database_path) as connection:
            connection.execute(
                """CREATE TABLE members (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, name TEXT NOT NULL,
                    relationship TEXT NOT NULL, birth_date TEXT NOT NULL,
                    is_primary INTEGER NOT NULL, updated_at TEXT NOT NULL
                )"""
            )
            legacy_member = {
                **self.member,
                "gender": "",
                "occupationCategory": "",
                "notes": "",
                "createdAt": "2025-01-01T00:00:00+00:00",
                "updatedAt": "2025-01-01T00:00:00+00:00",
            }
            connection.execute(
                "INSERT INTO members VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    "member-1", json.dumps(legacy_member), "林先生", "本人",
                    "1990-05-20", 1, legacy_member["updatedAt"],
                ),
            )

        initialize_member_store(self.database_path)

        migrated = get_member(self.database_path, "member-1")
        self.assertEqual(migrated["email"], "")
        self.assertEqual(migrated["role"], "readonly")

    def test_last_admin_cannot_be_demoted_or_deleted(self):
        create_member(self.database_path, {**self.member, "role": "admin"})

        with self.assertRaises(LastAdminMemberError):
            update_member(self.database_path, "member-1", {"role": "readonly"})
        with self.assertRaises(LastAdminMemberError):
            delete_member(self.database_path, "member-1")

    def test_age_summary_does_not_expose_birth_date(self):
        create_member(self.database_path, self.member)
        summary = age_summary(self.database_path, as_of=date(2026, 6, 1))[0]
        self.assertEqual(summary["age"], 36)
        self.assertNotIn("birthDate", summary)

    def test_insurance_summary_links_by_id_and_legacy_name(self):
        create_member(self.database_path, self.member)
        create_policy(self.database_path, {
            "id": "policy-1", "name": "家庭寿险", "insured": "林先生",
            "insuredMemberId": "member-1", "premium": 1000, "frequency": "monthly",
            "termYears": 10, "startDate": "2020-01-01", "type": "寿险",
        })
        create_policy(self.database_path, {
            "id": "policy-2", "name": "医疗险", "insured": "林先生",
            "premium": 500, "frequency": "yearly", "termYears": 1,
            "startDate": "2026-01-01", "type": "医疗险",
        })
        summary = member_insurance_summaries(self.database_path, as_of=date(2026, 6, 1))[0]
        self.assertEqual(summary["policyCount"], 2)
        self.assertEqual(summary["annualPremium"], 12500)
        self.assertEqual(summary["policyTypes"], ["医疗险", "寿险"])


if __name__ == "__main__":
    unittest.main()
