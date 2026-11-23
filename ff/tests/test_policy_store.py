import tempfile
import unittest
from datetime import date
from pathlib import Path

from policy_store import (
    PolicyValidationError,
    create_policy,
    family_summary,
    get_policy,
    list_policies,
    payment_schedule,
    replace_policies,
    upcoming_payments,
    update_policy,
)


class PolicyStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "policies.sqlite3"
        self.policy = {
            "id": "policy-1",
            "name": "家庭寿险",
            "company": "示例保险",
            "policyNumber": "P-001",
            "insured": "林先生",
            "type": "寿险",
            "coverage": "身故保障",
            "premium": 1200,
            "frequency": "monthly",
            "termYears": 1,
            "startDate": "2026-01-31",
            "paidInstallments": 2,
            "paidInstallmentsMode": "manual",
            "beneficiary": "家人",
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_create_get_update_and_search(self):
        create_policy(self.database_path, self.policy)
        saved = get_policy(self.database_path, "policy-1")
        self.assertEqual(saved["name"], "家庭寿险")
        updated = update_policy(self.database_path, "policy-1", {"premium": 1500})
        self.assertEqual(updated["premium"], 1500)
        self.assertEqual(list_policies(self.database_path, query="林先生")[0]["id"], "policy-1")

    def test_invalid_required_fields_are_rejected(self):
        with self.assertRaises(PolicyValidationError):
            create_policy(self.database_path, {**self.policy, "startDate": "not-a-date"})

    def test_payment_schedule_clamps_month_end_and_respects_paid_count(self):
        create_policy(self.database_path, self.policy)
        schedule = payment_schedule(get_policy(self.database_path, "policy-1"), as_of=date(2026, 3, 1))
        self.assertEqual(schedule["nextDueDate"], "2026-03-31")
        self.assertEqual(schedule["nextAmount"], 1200)

    def test_upcoming_payments_filters_date_range(self):
        create_policy(self.database_path, self.policy)
        payments = upcoming_payments(
            self.database_path, date(2026, 3, 1), date(2026, 3, 31), as_of=date(2026, 3, 1)
        )
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0]["policyId"], "policy-1")

    def test_replace_is_atomic_when_input_contains_duplicate_ids(self):
        create_policy(self.database_path, self.policy)
        with self.assertRaises(PolicyValidationError):
            replace_policies(self.database_path, [self.policy, self.policy])
        self.assertEqual(len(list_policies(self.database_path)), 1)

    def test_family_summary_reports_payment_totals(self):
        replace_policies(self.database_path, [self.policy, {**self.policy, "id": "policy-2", "paidInstallments": 12}])
        summary = family_summary(self.database_path, as_of=date(2026, 3, 1))
        self.assertEqual(summary["policyCount"], 2)
        self.assertEqual(summary["activePolicyCount"], 1)
        self.assertEqual(summary["annualPremium"], 14400)


if __name__ == "__main__":
    unittest.main()
