import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cash_value_store import (
    CashValueValidationError,
    create_cash_value_record,
    get_cash_value_timeline,
    import_cash_value_records,
    initialize_cash_value_store,
    list_cash_value_records,
    update_cash_value_record,
)
from policy_store import (
    create_policy,
    delete_policy,
    family_summary,
    get_policy,
)


class CashValueStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        self.database_path = Path(self.temp_dir.name) / "ff.sqlite3"
        create_policy(self.database_path, {
            "id": "policy-1",
            "name": "储蓄保险",
            "insured": "林先生",
            "startDate": "2020-01-01",
        })

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_records_can_be_created_listed_and_edited(self):
        first = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2025-01-01",
            "currency": "CNY",
            "cashValue": "1234.5",
            "sourceType": "policy_cash_value_table",
            "notes": "现有备注保留",
        })
        second = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "USD",
            "cashValue": 2000,
        })

        updated = update_cash_value_record(self.database_path, first["id"], {
            "valuationDate": "2025-02-01",
            "cashValue": "2345.67",
        })

        self.assertEqual(updated["cashValue"], "2345.67")
        self.assertEqual(updated["valuationDate"], "2025-02-01")
        self.assertEqual(updated["sourceType"], "policy_cash_value_table")
        self.assertEqual(updated["notes"], "现有备注保留")
        self.assertEqual(second["sourceType"], "manual")
        self.assertEqual([item["id"] for item in list_cash_value_records(
            self.database_path, "policy-1"
        )], [second["id"], first["id"]])
        self.assertNotIn("surrenderValue", updated)
        with sqlite3.connect(self.database_path) as connection:
            self.assertEqual(
                connection.execute(
                    "SELECT typeof(cash_value) FROM policy_cash_value_records WHERE id = ?",
                    (first["id"],),
                ).fetchone()[0],
                "text",
            )

    def test_import_upserts_year_end_records_for_selected_currency(self):
        existing = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2025-12-31",
            "currency": "CNY",
            "cashValue": "123.45",
            "sourceType": "policy_cash_value_table",
            "notes": "手工维护的说明",
        })
        other_currency = create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2025-12-31",
            "currency": "USD",
            "cashValue": "50",
        })

        result = import_cash_value_records(
            self.database_path,
            "policy-1",
            "CNY",
            [
                {"valuationDate": "2025-12-31", "cashValue": "200"},
                {"valuationDate": "2026-12-31", "cashValue": "300.50"},
            ],
            created_by="admin@example.com",
        )

        records = list_cash_value_records(self.database_path, "policy-1")
        by_date_currency = {
            (record["valuationDate"], record["currency"]): record for record in records
        }
        updated = by_date_currency[("2025-12-31", "CNY")]
        created = by_date_currency[("2026-12-31", "CNY")]
        self.assertEqual(result, {"created": 1, "updated": 1})
        self.assertEqual(updated["id"], existing["id"])
        self.assertEqual(updated["cashValue"], "200.00")
        self.assertEqual(updated["sourceType"], "policy_cash_value_table")
        self.assertEqual(updated["notes"], "手工维护的说明")
        self.assertEqual(by_date_currency[("2025-12-31", "USD")]["id"], other_currency["id"])
        self.assertEqual(created["cashValue"], "300.50")
        self.assertEqual(created["createdBy"], "admin@example.com")

    def test_import_rejects_duplicate_or_non_year_end_rows_without_changes(self):
        with self.assertRaises(CashValueValidationError):
            import_cash_value_records(
                self.database_path,
                "policy-1",
                "CNY",
                [
                    {"valuationDate": "2025-12-31", "cashValue": "100"},
                    {"valuationDate": "2025-12-31", "cashValue": "200"},
                ],
            )
        with self.assertRaises(CashValueValidationError):
            import_cash_value_records(
                self.database_path,
                "policy-1",
                "CNY",
                [{"valuationDate": "2026-01-01", "cashValue": "200"}],
            )
        self.assertEqual(list_cash_value_records(self.database_path, "policy-1"), [])

    def test_records_require_valid_cash_value_currency_date_and_policy(self):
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
            {"cashValue": "1", "valuationDate": "2026-02-29"},
        ):
            with self.subTest(values=values), self.assertRaises(CashValueValidationError):
                create_cash_value_record(self.database_path, "policy-1", {**base, **values})

        with self.assertRaises(KeyError):
            create_cash_value_record(self.database_path, "missing", {
                **base, "cashValue": "1",
            })

    def test_database_requires_cash_value(self):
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
                        source_type, created_at, updated_at
                    ) VALUES('invalid', 'policy-1', '2026-02-01', 'CNY',
                        NULL, 'manual', 'now', 'now')"""
                )

    def test_timeline_sums_latest_annual_values_by_currency(self):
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
        for policy_id, valuation_date, currency, cash_value in (
            ("policy-1", "2024-12-01", "CNY", "100.10"),
            ("policy-1", "2025-03-01", "CNY", "120.10"),
            ("policy-2", "2024-06-01", "CNY", "200.20"),
            ("policy-2", "2025-07-01", "CNY", "210.20"),
            ("policy-3", "2025-09-01", "USD", "50.25"),
        ):
            create_cash_value_record(self.database_path, policy_id, {
                "valuationDate": valuation_date,
                "currency": currency,
                "cashValue": cash_value,
                "sourceType": "manual",
            })

        timeline = get_cash_value_timeline(self.database_path, through_year=2025)
        currencies = {item["currency"]: item["points"] for item in timeline["currencies"]}
        cny_2024, cny_2025 = currencies["CNY"]
        usd_2024, usd_2025 = currencies["USD"]

        self.assertEqual(timeline["firstYear"], 2024)
        self.assertEqual(timeline["lastYear"], 2025)
        self.assertEqual((cny_2024["total"], cny_2024["policyCount"]), ("300.30", 2))
        self.assertEqual((cny_2025["total"], cny_2025["policyCount"]), ("330.30", 2))
        self.assertIsNone(usd_2024["total"])
        self.assertEqual(usd_2025["total"], "50.25")
        self.assertNotIn("projectionCurrencies", timeline)

    def test_legacy_projection_and_redundant_columns_migrate_to_one_cash_value_table(self):
        with sqlite3.connect(self.database_path) as connection:
            connection.execute("DROP TABLE policies")
            connection.execute(
                """CREATE TABLE policies (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL, name TEXT NOT NULL,
                    company TEXT NOT NULL, policy_number TEXT NOT NULL,
                    insured TEXT NOT NULL, type TEXT NOT NULL, frequency TEXT NOT NULL,
                    start_date TEXT NOT NULL, updated_at TEXT NOT NULL,
                    cash_value_status TEXT NOT NULL DEFAULT 'unknown'
                        CHECK(cash_value_status IN ('unknown', 'available', 'not_available'))
                )"""
            )
            for policy_id, name in (("policy-1", "一号保单"), ("policy-2", "二号保单")):
                data = {
                    "id": policy_id, "name": name, "insured": "林先生",
                    "startDate": "2020-01-01", "cashValueStatus": "available",
                }
                connection.execute(
                    """INSERT INTO policies VALUES(?, ?, ?, '', '', ?, '', 'yearly',
                        '2020-01-01', '2026-01-01', 'available')""",
                    (policy_id, json.dumps(data, ensure_ascii=False), name, "林先生"),
                )
            connection.executescript(
                """
                CREATE TABLE policy_cash_value_records (
                    id TEXT PRIMARY KEY, policy_id TEXT NOT NULL,
                    valuation_date TEXT NOT NULL, currency TEXT NOT NULL,
                    cash_value TEXT, surrender_value TEXT,
                    source_type TEXT NOT NULL, source_document_id TEXT, notes TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, created_by TEXT
                );
                CREATE TABLE policy_cash_value_projections (
                    id TEXT PRIMARY KEY, policy_id TEXT NOT NULL, currency TEXT NOT NULL,
                    projection_date TEXT NOT NULL, source_type TEXT NOT NULL,
                    source_document_id TEXT, status TEXT NOT NULL, notes TEXT,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, created_by TEXT
                );
                CREATE TABLE policy_cash_value_projection_points (
                    id TEXT PRIMARY KEY, projection_id TEXT NOT NULL,
                    target_date TEXT NOT NULL, policy_year INTEGER,
                    projection_basis TEXT NOT NULL, cash_value TEXT,
                    surrender_value TEXT, notes TEXT
                );
                """
            )
            connection.executemany(
                """INSERT INTO policy_cash_value_records VALUES(
                    ?, 'policy-1', ?, 'CNY', ?, ?, 'manual', NULL, NULL,
                    '2025-01-01', '2025-01-01', NULL)""",
                [
                    ("existing-cash", "2025-01-01", "50.00", "40.00"),
                    ("surrender-only", "2025-02-01", None, "45.00"),
                ],
            )
            projections = (
                ("old", "policy-1", "2026-01-01", "confirmed", "旧版本"),
                ("new", "policy-1", "2026-06-01", "confirmed", "最新版本"),
                ("draft", "policy-1", "2026-10-01", "draft", "未确认版本"),
                ("other-policy", "policy-2", "2026-02-01", "confirmed", None),
            )
            for projection_id, policy_id, projection_date, status, notes in projections:
                connection.execute(
                    """INSERT INTO policy_cash_value_projections VALUES(
                        ?, ?, 'CNY', ?, 'insurer_illustration', NULL, ?, ?,
                        ?, ?, NULL)""",
                    (
                        projection_id, policy_id, projection_date, status, notes,
                        projection_date, projection_date,
                    ),
                )
            points = (
                ("old-2030", "old", "2030-01-01", 10, "guaranteed", "100.00", None),
                ("old-2031", "old", "2031-01-01", 11, "guaranteed", "150.00", None),
                ("old-nonguaranteed", "old", "2030-01-01", 10, "non_guaranteed", "999.00", None),
                ("new-2030", "new", "2030-01-01", 10, "guaranteed", "120.00", "点备注"),
                ("draft-2030", "draft", "2030-01-01", 10, "guaranteed", "9999.00", None),
                ("other-2030", "other-policy", "2030-01-01", 10, "guaranteed", "200.00", None),
            )
            for point_id, projection_id, target_date, year, basis, value, notes in points:
                connection.execute(
                    """INSERT INTO policy_cash_value_projection_points VALUES(
                        ?, ?, ?, ?, ?, ?, NULL, ?)""",
                    (point_id, projection_id, target_date, year, basis, value, notes),
                )

        initialize_cash_value_store(self.database_path)

        records = list_cash_value_records(self.database_path, "policy-1")
        migrated = {item["valuationDate"]: item for item in records}
        self.assertEqual(migrated["2025-01-01"]["cashValue"], "50.00")
        self.assertEqual(migrated["2030-01-01"]["cashValue"], "120.00")
        self.assertEqual(migrated["2031-01-01"]["cashValue"], "150.00")
        self.assertEqual(migrated["2030-01-01"]["sourceType"], "insurer_illustration")
        self.assertIn("旧版本", migrated["2031-01-01"]["notes"])
        self.assertIn("点备注", migrated["2030-01-01"]["notes"])
        self.assertEqual(
            [item["cashValue"] for item in list_cash_value_records(
                self.database_path, "policy-2"
            )],
            ["200.00"],
        )
        self.assertNotIn("cashValueStatus", get_policy(self.database_path, "policy-1"))
        with sqlite3.connect(self.database_path) as connection:
            tables = {
                row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            record_columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(policy_cash_value_records)"
                )
            }
            policy_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(policies)")
            }
            self.assertNotIn("policy_cash_value_projections", tables)
            self.assertNotIn("policy_cash_value_projection_points", tables)
            self.assertNotIn("surrender_value", record_columns)
            self.assertNotIn("cash_value_status", policy_columns)
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM policy_cash_value_records"
                ).fetchone()[0],
                4,
            )

        initialize_cash_value_store(self.database_path)
        self.assertEqual(
            len(list_cash_value_records(self.database_path, "policy-1")), 3
        )

    def test_cash_values_do_not_enter_existing_asset_summary(self):
        create_cash_value_record(self.database_path, "policy-1", {
            "valuationDate": "2026-01-01",
            "currency": "USD",
            "cashValue": "5000",
            "sourceType": "manual",
        })

        summary = family_summary(self.database_path)

        self.assertNotIn("cashValueAssets", summary)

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
