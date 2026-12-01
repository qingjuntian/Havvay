import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cash_value_store import (
    CashValueConflictError,
    CashValueValidationError,
    confirm_cash_value_projection,
    create_cash_value_projection,
    create_cash_value_record,
    get_cash_value_timeline,
    list_cash_value_projections,
    list_cash_value_records,
    update_cash_value_projection,
)
from policy_store import (
    create_policy,
    delete_policy,
    family_summary,
    get_policy,
    initialize_store,
    update_policy,
)


class CashValueStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "ff.sqlite3"
        self.policy = create_policy(self.database_path, {
            "id": "policy-1",
            "name": "储蓄保险",
            "insured": "林先生",
            "startDate": "2020-01-01",
        })

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_policy_status_defaults_and_can_be_updated(self):
        self.assertEqual(self.policy["cashValueStatus"], "unknown")
        updated = update_policy(
            self.database_path, "policy-1", {"cashValueStatus": "available"}
        )
        self.assertEqual(updated["cashValueStatus"], "available")
        with self.assertRaisesRegex(ValueError, "现金价值状态"):
            update_policy(self.database_path, "policy-1", {"cashValueStatus": "yes"})

    def test_existing_policy_migrates_with_unknown_status(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        legacy_data = {
            "id": "legacy-policy",
            "name": "旧保单",
            "company": "",
            "policyNumber": "",
            "insured": "林先生",
            "type": "储蓄险",
            "frequency": "yearly",
            "startDate": "2020-01-01",
            "createdAt": "2020-01-01T00:00:00+00:00",
            "updatedAt": "2020-01-01T00:00:00+00:00",
        }
        with sqlite3.connect(legacy_path) as connection:
            connection.execute(
                """CREATE TABLE policies (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, name TEXT NOT NULL,
                    company TEXT NOT NULL, policy_number TEXT NOT NULL,
                    insured TEXT NOT NULL, type TEXT NOT NULL, frequency TEXT NOT NULL,
                    start_date TEXT NOT NULL, updated_at TEXT NOT NULL
                )"""
            )
            connection.execute(
                "INSERT INTO policies VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "legacy-policy", json.dumps(legacy_data), "旧保单", "", "",
                    "林先生", "储蓄险", "yearly", "2020-01-01",
                    "2020-01-01T00:00:00+00:00",
                ),
            )

        initialize_store(legacy_path)

        self.assertEqual(get_policy(legacy_path, "legacy-policy")["cashValueStatus"], "unknown")
        with sqlite3.connect(legacy_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT cash_value_status FROM policies WHERE id = 'legacy-policy'"
                ).fetchone()[0],
                "unknown",
            )

    def test_actual_records_accept_optional_values_and_preserve_history(self):
        cash_only = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2025-01-01",
            "currency": "CNY",
            "cashValue": "0",
            "sourceType": "manual",
        })
        surrender_only = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "USD",
            "surrenderValue": "1234.50",
            "sourceType": "insurer_statement",
        })

        records = list_cash_value_records(self.database_path, "policy-1")

        self.assertEqual([record["id"] for record in records], [surrender_only["id"], cash_only["id"]])
        self.assertEqual(cash_only["cashValue"], "0.00")
        self.assertIsNone(cash_only["surrenderValue"])
        self.assertIsNone(surrender_only["cashValue"])
        self.assertEqual(surrender_only["surrenderValue"], "1234.50")
        self.assertNotEqual(cash_only["id"], surrender_only["id"])
        with sqlite3.connect(self.database_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT typeof(cash_value) FROM policy_cash_value_records WHERE id = ?",
                    (cash_only["id"],),
                ).fetchone()[0],
                "text",
            )

    def test_cash_value_timeline_uses_year_end_values_and_keeps_null_unknown(self):
        create_policy(self.database_path, {
            "id": "policy-2",
            "name": "医疗储蓄险",
            "insured": "林先生",
            "startDate": "2021-01-01",
        })
        create_policy(self.database_path, {
            "id": "policy-3",
            "name": "美元保单",
            "insured": "林先生",
            "startDate": "2022-01-01",
        })
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2024-12-01",
            "currency": "CNY",
            "cashValue": "100.10",
            "sourceType": "manual",
        })
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2025-03-01",
            "currency": "CNY",
            "cashValue": "120.10",
            "sourceType": "manual",
        })
        create_cash_value_record(self.database_path, "policy-2", {
            "valuationDate": "2024-06-01",
            "currency": "CNY",
            "cashValue": "200.20",
            "sourceType": "manual",
        })
        create_cash_value_record(self.database_path, "policy-2", {
            "valuationDate": "2025-07-01",
            "currency": "CNY",
            "surrenderValue": "210.00",
            "sourceType": "manual",
        })
        create_cash_value_record(self.database_path, "policy-3", {
            "valuationDate": "2025-09-01",
            "currency": "USD",
            "cashValue": "50.25",
            "sourceType": "manual",
        })

        timeline = get_cash_value_timeline(self.database_path, through_year=2025)
        currencies = {item["currency"]: item["points"] for item in timeline["currencies"]}
        cny_2024 = currencies["CNY"][0]
        cny_2025 = currencies["CNY"][1]
        usd_2025 = currencies["USD"][1]
        policy_points = {
            item["policyId"]: {point["year"]: point for point in item["points"]}
            for item in timeline["policies"]
        }

        self.assertEqual(timeline["firstYear"], 2024)
        self.assertEqual(timeline["lastYear"], 2025)
        self.assertEqual(cny_2024["total"], "300.30")
        self.assertEqual(cny_2024["policyCount"], 2)
        self.assertEqual(cny_2025["total"], "120.10")
        self.assertEqual(cny_2025["policyCount"], 1)
        self.assertEqual(cny_2025["unknownPolicies"][0]["policyId"], "policy-2")
        self.assertEqual(cny_2025["unknownPolicies"][0]["valuationDate"], "2025-07-01")
        self.assertEqual(usd_2025["total"], "50.25")
        self.assertIsNone(policy_points["policy-2"][2025]["cashValue"])
        self.assertEqual(policy_points["policy-2"][2025]["valuationDate"], "2025-07-01")

    def test_cash_value_timeline_includes_latest_confirmed_forecasts_separately(self):
        create_policy(self.database_path, {
            "id": "policy-2",
            "name": "另一份保单",
            "insured": "林先生",
            "startDate": "2021-01-01",
        })
        first_version = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "insurer_illustration",
            "points": [
                {"targetDate": "2030-01-01", "projectionBasis": "guaranteed", "cashValue": "1000"},
                {"targetDate": "2030-12-01", "projectionBasis": "guaranteed", "cashValue": "1100"},
                {"targetDate": "2031-12-01", "projectionBasis": "guaranteed", "cashValue": "1300"},
            ],
        })
        confirm_cash_value_projection(self.database_path, first_version["id"])
        second_version = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-02-01",
            "sourceType": "insurer_illustration",
            "points": [
                {"targetDate": "2030-01-01", "projectionBasis": "guaranteed", "cashValue": "1150"},
                {"targetDate": "2030-12-01", "projectionBasis": "guaranteed", "cashValue": "1200"},
                {"targetDate": "2031-12-01", "projectionBasis": "guaranteed", "cashValue": "1400"},
                {"targetDate": "2031-12-01", "projectionBasis": "non_guaranteed", "surrenderValue": "1800"},
            ],
        })
        confirm_cash_value_projection(self.database_path, second_version["id"])
        third_version = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-03-01",
            "sourceType": "manual",
            "points": [{
                "targetDate": "2032-12-01",
                "projectionBasis": "guaranteed",
                "cashValue": "1700",
            }],
        })
        confirm_cash_value_projection(self.database_path, third_version["id"])
        other_policy_version = create_cash_value_projection(self.database_path, "policy-2", {
            "currency": "CNY",
            "projectionDate": "2026-02-15",
            "sourceType": "manual",
            "points": [{
                "targetDate": "2030-11-01",
                "projectionBasis": "non_guaranteed",
                "cashValue": "600.25",
            }],
        })
        confirm_cash_value_projection(self.database_path, other_policy_version["id"])
        draft = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-04-01",
            "sourceType": "manual",
            "points": [{
                "targetDate": "2033-12-31",
                "projectionBasis": "guaranteed",
                "cashValue": "9999",
            }],
        })

        timeline = get_cash_value_timeline(self.database_path, through_year=2026)
        cny = timeline["projectionCurrencies"][0]
        points_by_year = {point["year"]: point for point in cny["points"]}
        year_2030 = points_by_year[2030]
        year_2031 = points_by_year[2031]
        year_2032 = points_by_year[2032]

        self.assertEqual(timeline["currencies"], [])
        self.assertEqual(cny["currency"], "CNY")
        self.assertEqual(year_2030["guaranteed"]["total"], "1200.00")
        self.assertEqual(year_2030["guaranteed"]["policyCount"], 1)
        self.assertEqual(year_2030["non_guaranteed"]["total"], "600.25")
        self.assertEqual(year_2030["non_guaranteed"]["policyCount"], 1)
        self.assertEqual(year_2031["guaranteed"]["total"], "1400.00")
        self.assertIsNone(year_2031["non_guaranteed"]["total"])
        self.assertEqual(year_2031["non_guaranteed"]["policyCount"], 0)
        self.assertEqual(
            year_2031["non_guaranteed"]["unknownPolicies"][0]["policyId"],
            "policy-1",
        )
        self.assertEqual(year_2032["guaranteed"]["total"], "1700.00")

    def test_actual_record_can_store_both_values_in_the_same_currency(self):
        record = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-03-01",
            "currency": "HKD",
            "cashValue": "1200.25",
            "surrenderValue": "999.99",
            "sourceType": "insurer_quotation",
        })

        self.assertEqual(record["currency"], "HKD")
        self.assertEqual(record["cashValue"], "1200.25")
        self.assertEqual(record["surrenderValue"], "999.99")

    def test_actual_record_rejects_missing_negative_and_invalid_amounts(self):
        base = {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "sourceType": "manual",
        }
        for values in (
            {},
            {"cashValue": "-0.01"},
            {"cashValue": "1.001"},
            {"cashValue": "NaN"},
            {"cashValue": 0.1},
            {"cashValue": "1", "currency": "ZZZ"},
        ):
            with self.subTest(values=values), self.assertRaises(CashValueValidationError):
                create_cash_value_record(self.database_path, "policy-1", {**base, **values})

    def test_actual_record_accepts_integer_amount_without_float_conversion(self):
        record = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": 1000,
            "sourceType": "manual",
        })

        self.assertEqual(record["cashValue"], "1000.00")

    def test_database_rejects_actual_records_without_amounts(self):
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": "1",
            "sourceType": "manual",
        })
        with sqlite3.connect(self.database_path) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """INSERT INTO policy_cash_value_records(
                        id, policy_id, valuation_date, currency, cash_value,
                        surrender_value, source_type, created_at, updated_at
                    ) VALUES('invalid', 'policy-1', '2026-02-01', 'CNY',
                        NULL, NULL, 'manual', 'now', 'now')"""
                )

    def test_actual_records_require_real_currency_and_existing_policy(self):
        with self.assertRaises(CashValueValidationError):
            create_cash_value_record(self.database_path, "policy-1", {
                "valuationDate": "2026-02-29",
                "currency": "CNY",
                "cashValue": "1",
                "sourceType": "manual",
            })
        with self.assertRaises(KeyError):
            list_cash_value_records(self.database_path, "missing")

    def test_projection_versions_keep_guaranteed_and_non_guaranteed_points_separate(self):
        shared_date_points = [
            {
                "targetDate": "2030-01-01",
                "policyYear": 10,
                "projectionBasis": "guaranteed",
                "cashValue": "1000.00",
            },
            {
                "targetDate": "2030-01-01",
                "policyYear": 10,
                "projectionBasis": "non_guaranteed",
                "surrenderValue": "1800.00",
            },
        ]
        first = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "insurer_illustration",
            "points": shared_date_points,
        })
        second = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "USD",
            "projectionDate": "2026-02-01",
            "sourceType": "manual",
            "points": [shared_date_points[0]],
        })

        projections = list_cash_value_projections(self.database_path, "policy-1")

        self.assertEqual([item["id"] for item in projections], [second["id"], first["id"]])
        self.assertEqual(
            {point["projectionBasis"] for point in first["points"]},
            {"guaranteed", "non_guaranteed"},
        )
        self.assertEqual(first["status"], "draft")

    def test_projection_cannot_be_created_as_confirmed_without_confirmation_action(self):
        projection = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "manual",
            "status": "confirmed",
            "points": [{
                "targetDate": "2030-01-01",
                "projectionBasis": "guaranteed",
                "cashValue": "10",
            }],
        })

        self.assertEqual(projection["status"], "draft")

    def test_projection_duplicate_points_and_invalid_amounts_are_rejected(self):
        duplicate = {
            "targetDate": "2030-01-01",
            "projectionBasis": "guaranteed",
            "cashValue": "10",
        }
        base = {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "manual",
        }
        with self.assertRaisesRegex(CashValueValidationError, "不能重复"):
            create_cash_value_projection(self.database_path, "policy-1", {
                **base, "points": [duplicate, duplicate],
            })
        with self.assertRaises(CashValueValidationError):
            create_cash_value_projection(self.database_path, "policy-1", {
                **base,
                "points": [{
                    "targetDate": "2030-01-01",
                    "projectionBasis": "guaranteed",
                    "cashValue": "-1",
                }],
            })

    def test_database_enforces_projection_point_uniqueness(self):
        projection = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "manual",
            "points": [{
                "targetDate": "2030-01-01",
                "projectionBasis": "guaranteed",
                "cashValue": "10",
            }],
        })
        with sqlite3.connect(self.database_path) as connection:
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    """INSERT INTO policy_cash_value_projection_points(
                        id, projection_id, target_date, projection_basis,
                        cash_value
                    ) VALUES('duplicate', ?, '2030-01-01', 'guaranteed', '20.00')""",
                    (projection["id"],),
                )

    def test_confirmed_projection_is_immutable_and_can_be_superseded(self):
        projection = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "policy_cash_value_table",
            "points": [{
                "targetDate": "2030-01-01",
                "projectionBasis": "guaranteed",
                "cashValue": "100",
            }],
        })
        confirmed = confirm_cash_value_projection(self.database_path, projection["id"])
        self.assertEqual(confirmed["status"], "confirmed")
        with self.assertRaises(CashValueConflictError):
            update_cash_value_projection(
                self.database_path, projection["id"], {"notes": "silent overwrite"}
            )

        superseded = update_cash_value_projection(
            self.database_path, projection["id"], {"status": "superseded"}
        )

        self.assertEqual(superseded["status"], "superseded")
        self.assertEqual(superseded["points"][0]["cashValue"], "100.00")

    def test_projection_cannot_be_confirmed_without_points(self):
        projection = create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "manual",
            "points": [],
        })
        with self.assertRaisesRegex(CashValueValidationError, "至少需要一个"):
            confirm_cash_value_projection(self.database_path, projection["id"])

    def test_cash_values_and_projections_do_not_enter_existing_asset_summary(self):
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "USD",
            "cashValue": "5000",
            "sourceType": "manual",
        })
        create_cash_value_projection(self.database_path, "policy-1", {
            "currency": "CNY",
            "projectionDate": "2026-01-01",
            "sourceType": "manual",
            "points": [{
                "targetDate": "2030-01-01",
                "projectionBasis": "non_guaranteed",
                "cashValue": "9000",
            }],
        })

        summary = family_summary(self.database_path)

        self.assertNotIn("cashValueAssets", summary)
        self.assertNotIn("projectedCashValue", summary)

    def test_policy_deletion_removes_values_but_does_not_remove_documents(self):
        from document_store import create_document, get_document

        document = create_document(
            self.database_path,
            Path(self.temp_dir.name) / "documents",
            "statement.pdf",
            b"%PDF-1.7 statement",
            page_count=0,
            extracted_text="",
            pages=[],
            metadata={},
        )
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "CNY",
            "cashValue": "100",
            "sourceType": "insurer_statement",
            "sourceDocumentId": document["id"],
        })

        self.assertTrue(delete_policy(self.database_path, "policy-1"))

        self.assertIsNotNone(get_document(self.database_path, document["id"]))
        with sqlite3.connect(self.database_path) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM policy_cash_value_records").fetchone()[0],
                0,
            )


if __name__ == "__main__":
    unittest.main()
