import tempfile
import unittest
from datetime import date
from pathlib import Path

from member_store import (
    MemberValidationError,
    age_summary,
    calculate_age,
    create_member,
    member_insurance_summaries,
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
