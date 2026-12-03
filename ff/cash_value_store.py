"""SQLite-backed guaranteed cash values recorded by valuation date."""

import sqlite3
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from policy_store import initialize_store as initialize_policy_store


ACTUAL_SOURCE_TYPES = {
    "manual", "insurer_statement", "insurer_quotation", "policy_document",
    "insurer_illustration", "policy_cash_value_table", "other",
}
CURRENCY_CODES = set("""
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB "
    "BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU CRC CUP "
    "CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ "
    "GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW "
    "KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR "
    "MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN "
    "PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN "
    "SVC SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS "
    "VED VES VND VUV WST XAF XAG XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT "
    "XSU XTS XUA YER ZAR ZMW ZWG"
""".split())
CENT = Decimal("0.01")
MAX_AMOUNT = Decimal("9999999999999999.99")


class CashValueValidationError(ValueError):
    """Raised when cash value input is invalid."""


class CashValueNotFoundError(KeyError):
    """Raised when a cash value record does not exist."""


def _connect(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_cash_value_store(database_path: Path) -> None:
    initialize_policy_store(database_path)
    with _connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "policy_cash_value_records" not in tables:
            _create_cash_value_record_table(connection)
        else:
            columns = {
                row[1]: row for row in
                connection.execute("PRAGMA table_info(policy_cash_value_records)")
            }
            if "surrender_value" in columns or not columns["cash_value"][3]:
                connection.execute(
                    "ALTER TABLE policy_cash_value_records RENAME TO policy_cash_value_records_legacy"
                )
                _create_cash_value_record_table(connection)
                legacy_columns = {
                    row[1] for row in
                    connection.execute("PRAGMA table_info(policy_cash_value_records_legacy)")
                }
                if "cash_value" in legacy_columns:
                    connection.execute(
                        """
                        INSERT INTO policy_cash_value_records(
                            id, policy_id, valuation_date, currency, cash_value,
                            source_type, source_document_id, notes, created_at,
                            updated_at, created_by
                        )
                        SELECT id, policy_id, valuation_date, currency, cash_value,
                               source_type, source_document_id, notes, created_at,
                               updated_at, created_by
                        FROM policy_cash_value_records_legacy
                        WHERE cash_value IS NOT NULL
                        """
                    )
                connection.execute("DROP TABLE policy_cash_value_records_legacy")
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS policy_cash_value_records_policy_date
                ON policy_cash_value_records(policy_id, valuation_date DESC)
            """
        )
        _migrate_legacy_projections(connection, tables)


def _create_cash_value_record_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
            CREATE TABLE IF NOT EXISTS policy_cash_value_records (
                id TEXT PRIMARY KEY,
                policy_id TEXT NOT NULL REFERENCES policies(id),
                valuation_date TEXT NOT NULL
                    CHECK(valuation_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
                currency TEXT NOT NULL CHECK(currency GLOB '[A-Z][A-Z][A-Z]'),
                cash_value TEXT NOT NULL,
                source_type TEXT NOT NULL CHECK(source_type IN (
                    'manual', 'insurer_statement', 'insurer_quotation',
                    'policy_document', 'insurer_illustration',
                    'policy_cash_value_table', 'other'
                )),
                source_document_id TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT,
                CHECK(
                    length(cash_value) BETWEEN 1 AND 19
                    AND cash_value NOT GLOB '*[^0-9.]*'
                    AND length(cash_value) - length(replace(cash_value, '.', '')) <= 1
                    AND (instr(cash_value, '.') = 0 OR
                         (instr(cash_value, '.') > 1 AND length(cash_value) - instr(cash_value, '.') <= 2))
                )
            )
        """
    )


def _migrate_legacy_projections(
    connection: sqlite3.Connection,
    tables: set[str],
) -> None:
    has_projections = "policy_cash_value_projections" in tables
    has_points = "policy_cash_value_projection_points" in tables
    if has_points and not has_projections:
        raise sqlite3.DatabaseError(
            "Legacy cash value projection points exist without their parent table."
        )
    if not has_projections:
        return
    if has_points:
        rows = connection.execute(
            """
            SELECT projection.id, projection.policy_id, projection.currency,
                   projection.projection_date, projection.source_type,
                   projection.source_document_id, projection.notes,
                   projection.created_at, projection.updated_at,
                   projection.created_by, point.id, point.target_date,
                   point.policy_year, point.cash_value, point.projection_basis,
                   point.notes
            FROM policy_cash_value_projections AS projection
            JOIN policy_cash_value_projection_points AS point
                ON point.projection_id = projection.id
            WHERE projection.status = 'confirmed'
              AND point.projection_basis = 'guaranteed'
            ORDER BY projection.policy_id, projection.currency, point.target_date,
                     projection.projection_date DESC, projection.created_at DESC,
                     projection.id DESC
            """
        ).fetchall()
        seen: set[tuple[str, str, str]] = set()
        for row in rows:
            (
                _, policy_id, currency, projection_date, source_type,
                source_document_id, projection_notes, created_at, updated_at,
                created_by, point_id, target_date, policy_year, cash_value,
                _, point_notes,
            ) = row
            key = (policy_id, currency, target_date)
            if key in seen:
                continue
            seen.add(key)
            if cash_value is None:
                continue
            note_parts = [f"由旧版预期记录迁移（演示日期：{projection_date}）"]
            if policy_year is not None:
                note_parts.append(f"保单年度：{policy_year}")
            note_parts.extend(
                note for note in (projection_notes, point_notes) if note
            )
            connection.execute(
                """
                INSERT INTO policy_cash_value_records(
                    id, policy_id, valuation_date, currency, cash_value,
                    source_type, source_document_id, notes, created_at,
                    updated_at, created_by
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"legacy-projection-point:{point_id}", policy_id,
                    target_date, currency, cash_value, source_type,
                    source_document_id, "\n".join(note_parts), created_at,
                    updated_at, created_by,
                ),
            )
        connection.execute("DROP TABLE policy_cash_value_projection_points")
    connection.execute("DROP TABLE policy_cash_value_projections")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _required_date(value: Any, field: str) -> str:
    text = str(value or "").strip()
    try:
        if len(text) != 10 or date.fromisoformat(text).isoformat() != text:
            raise ValueError
    except ValueError as error:
        raise CashValueValidationError(f"{field} 必须是 YYYY-MM-DD。") from error
    return text


def _currency(value: Any) -> str:
    currency = str(value or "").strip().upper()
    if currency not in CURRENCY_CODES:
        raise CashValueValidationError("请选择有效的 ISO 4217 货币代码。")
    return currency


def _amount(value: Any, field: str) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise CashValueValidationError(f"{field} 必须是有效金额。")
    if isinstance(value, float):
        raise CashValueValidationError(f"{field} 必须以十进制字符串提交，不能使用 JSON 浮点数。")
    try:
        text = str(value).strip()
        if len(text) > 64:
            raise CashValueValidationError(f"{field} 超出允许的金额范围。")
        amount = Decimal(text)
        if not amount.is_finite() or amount < 0:
            raise CashValueValidationError(f"{field} 必须是大于或等于 0 的金额。")
        if amount == 0:
            amount = Decimal(0)
        quantized = amount.quantize(CENT)
    except (InvalidOperation, ValueError) as error:
        if isinstance(error, CashValueValidationError):
            raise
        raise CashValueValidationError(f"{field} 必须是最多两位小数的金额。") from error
    if amount != quantized:
        raise CashValueValidationError(f"{field} 最多只能有两位小数。")
    if quantized > MAX_AMOUNT:
        raise CashValueValidationError(f"{field} 超出允许的金额范围。")
    return format(quantized, ".2f")


def _optional_text(value: Any, field: str, limit: int = 2000) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    if len(text) > limit:
        raise CashValueValidationError(f"{field} 不能超过 {limit} 字。")
    return text


def _source_document(
    connection: sqlite3.Connection, value: Any
) -> str | None:
    if value is None or value == "":
        return None
    document_id = str(value).strip()
    if len(document_id) > 120:
        raise CashValueValidationError("来源文档 ID 无效。")
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'policy_documents'"
    ).fetchone()
    if not exists or not connection.execute(
        "SELECT 1 FROM policy_documents WHERE id = ?", (document_id,)
    ).fetchone():
        raise CashValueValidationError("来源文档不存在。")
    return document_id


def _require_policy(connection: sqlite3.Connection, policy_id: str) -> None:
    if not connection.execute(
        "SELECT 1 FROM policies WHERE id = ?", (policy_id,)
    ).fetchone():
        raise CashValueNotFoundError(policy_id)


def _record(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "policyId": row[1],
        "valuationDate": row[2],
        "currency": row[3],
        "cashValue": row[4],
        "sourceType": row[5],
        "sourceDocumentId": row[6],
        "notes": row[7],
        "createdAt": row[8],
        "updatedAt": row[9],
        "createdBy": row[10],
    }


def _normalize_record(
    connection: sqlite3.Connection,
    value: Any,
    *,
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CashValueValidationError("现金价值记录必须是 JSON 对象。")
    merged = {**(existing or {}), **value}
    cash_value = _amount(merged.get("cashValue"), "现金价值")
    if cash_value is None:
        raise CashValueValidationError("请填写保底现金价值。")
    source_type = str(merged.get("sourceType") or "manual").strip()
    if source_type not in ACTUAL_SOURCE_TYPES:
        raise CashValueValidationError("实际记录来源类型无效。")
    return {
        "valuationDate": _required_date(merged.get("valuationDate"), "估值日期"),
        "currency": _currency(merged.get("currency")),
        "cashValue": cash_value,
        "sourceType": source_type,
        "sourceDocumentId": _source_document(connection, merged.get("sourceDocumentId")),
        "notes": _optional_text(merged.get("notes"), "备注"),
    }


def create_cash_value_record(
    database_path: Path,
    policy_id: str,
    value: Any,
    *,
    created_by: str | None = None,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        normalized = _normalize_record(connection, value)
        now = _now()
        record_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO policy_cash_value_records(
                id, policy_id, valuation_date, currency, cash_value,
                source_type, source_document_id, notes, created_at,
                updated_at, created_by
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id, policy_id, normalized["valuationDate"],
                normalized["currency"], normalized["cashValue"], normalized["sourceType"],
                normalized["sourceDocumentId"], normalized["notes"],
                now, now, created_by,
            ),
        )
        row = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   source_type, source_document_id, notes, created_at,
                   updated_at, created_by
            FROM policy_cash_value_records WHERE id = ?
            """,
            (record_id,),
        ).fetchone()
        return _record(row)


def import_cash_value_records(
    database_path: Path,
    policy_id: str,
    currency: Any,
    records: Any,
    *,
    created_by: str | None = None,
) -> dict[str, int]:
    initialize_cash_value_store(database_path)
    if not isinstance(records, list) or not records:
        raise CashValueValidationError("CSV 至少需要包含一条现金价值记录。")

    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        normalized_records = []
        seen_dates = set()
        for index, record in enumerate(records, start=1):
            if not isinstance(record, dict):
                raise CashValueValidationError(f"第 {index} 条记录格式无效。")
            normalized = _normalize_record(connection, {
                "valuationDate": record.get("valuationDate"),
                "currency": currency,
                "cashValue": record.get("cashValue"),
            })
            if normalized["valuationDate"][5:] != "12-31":
                raise CashValueValidationError(f"第 {index} 条记录的估值日期必须是当年12月31日。")
            if normalized["valuationDate"] in seen_dates:
                raise CashValueValidationError(f"导入文件中包含重复年度：{normalized['valuationDate'][:4]}。")
            seen_dates.add(normalized["valuationDate"])
            normalized_records.append(normalized)

        created = 0
        updated = 0
        now = _now()
        for normalized in normalized_records:
            existing = connection.execute(
                """
                SELECT id FROM policy_cash_value_records
                WHERE policy_id = ? AND valuation_date = ? AND currency = ?
                ORDER BY updated_at DESC, created_at DESC, id DESC
                LIMIT 1
                """,
                (policy_id, normalized["valuationDate"], normalized["currency"]),
            ).fetchone()
            if existing:
                connection.execute(
                    """
                    UPDATE policy_cash_value_records
                    SET cash_value = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (normalized["cashValue"], now, existing[0]),
                )
                updated += 1
            else:
                connection.execute(
                    """
                    INSERT INTO policy_cash_value_records(
                        id, policy_id, valuation_date, currency, cash_value,
                        source_type, source_document_id, notes, created_at,
                        updated_at, created_by
                    ) VALUES(?, ?, ?, ?, ?, 'manual', NULL, NULL, ?, ?, ?)
                    """,
                    (
                        str(uuid.uuid4()), policy_id, normalized["valuationDate"],
                        normalized["currency"], normalized["cashValue"],
                        now, now, created_by,
                    ),
                )
                created += 1
    return {"created": created, "updated": updated}


def list_cash_value_records(database_path: Path, policy_id: str) -> list[dict[str, Any]]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        rows = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   source_type, source_document_id, notes, created_at,
                   updated_at, created_by
            FROM policy_cash_value_records WHERE policy_id = ?
            ORDER BY valuation_date DESC, created_at DESC, id DESC
            """,
            (policy_id,),
        ).fetchall()
    return [_record(row) for row in rows]


def get_cash_value_timeline(
    database_path: Path,
    through_year: int | None = None,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        policies = connection.execute(
            "SELECT id, name FROM policies ORDER BY name, id"
        ).fetchall()
        rows = connection.execute(
            """
            SELECT policy_id, valuation_date, currency, cash_value, created_at, id
            FROM policy_cash_value_records
            ORDER BY policy_id, valuation_date, created_at, id
            """
        ).fetchall()

    empty_policies = [
        {"policyId": row[0], "policyName": row[1], "points": []}
        for row in policies
    ]
    if not rows:
        return {
            "firstYear": None,
            "lastYear": None,
            "currencies": [],
            "policies": empty_policies,
        }

    latest_record_year = max(int(row[1][:4]) for row in rows)
    last_year = through_year if through_year is not None else max(date.today().year, latest_record_year)
    end_date = f"{last_year:04d}-12-31"
    eligible_rows = [row for row in rows if row[1] <= end_date]
    if not eligible_rows:
        return {
            "firstYear": None,
            "lastYear": last_year,
            "currencies": [],
            "policies": empty_policies,
        }

    first_year = min(int(row[1][:4]) for row in eligible_rows)
    records_by_policy: dict[str, list[tuple[Any, ...]]] = {}
    currencies = set()
    for row in eligible_rows:
        records_by_policy.setdefault(row[0], []).append(row)
        currencies.add(row[2])

    totals: dict[tuple[int, str], dict[str, Any]] = {}
    policy_timelines = []
    for policy_id, policy_name in policies:
        records = records_by_policy.get(policy_id, [])
        latest_record = None
        record_index = 0
        points = []
        for year in range(first_year, last_year + 1):
            year_end = f"{year:04d}-12-31"
            while record_index < len(records) and records[record_index][1] <= year_end:
                latest_record = records[record_index]
                record_index += 1
            if latest_record is None:
                continue

            _, valuation_date, currency, cash_value, _, _ = latest_record
            points.append({
                "year": year,
                "currency": currency,
                "cashValue": cash_value,
                "valuationDate": valuation_date,
            })
            bucket = totals.setdefault((year, currency), {
                "total": Decimal("0"),
                "policyCount": 0,
                "unknownPolicies": [],
                "components": [],
            })
            if cash_value is None:
                bucket["unknownPolicies"].append({
                    "policyId": policy_id,
                    "policyName": policy_name,
                    "valuationDate": valuation_date,
                })
                continue
            bucket["total"] += Decimal(cash_value)
            bucket["policyCount"] += 1
            bucket["components"].append({
                "policyId": policy_id,
                "policyName": policy_name,
                "cashValue": cash_value,
                "valuationDate": valuation_date,
            })
        policy_timelines.append({
            "policyId": policy_id,
            "policyName": policy_name,
            "points": points,
        })

    currency_timelines = []
    for currency in sorted(currencies):
        points = []
        for year in range(first_year, last_year + 1):
            bucket = totals.get((year, currency))
            bucket = bucket or {
                "total": Decimal("0"),
                "policyCount": 0,
                "unknownPolicies": [],
                "components": [],
            }
            points.append({
                "year": year,
                "total": format(bucket["total"], ".2f") if bucket["policyCount"] else None,
                "policyCount": bucket["policyCount"],
                "unknownPolicies": bucket["unknownPolicies"],
                "components": bucket["components"],
            })
        currency_timelines.append({"currency": currency, "points": points})

    return {
        "firstYear": first_year,
        "lastYear": last_year,
        "currencies": currency_timelines,
        "policies": policy_timelines,
    }


def get_cash_value_record(database_path: Path, record_id: str) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   source_type, source_document_id, notes, created_at,
                   updated_at, created_by
            FROM policy_cash_value_records WHERE id = ?
            """,
            (record_id,),
        ).fetchone()
    if row is None:
        raise CashValueNotFoundError(record_id)
    return _record(row)


def update_cash_value_record(
    database_path: Path,
    record_id: str,
    value: Any,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   source_type, source_document_id, notes, created_at,
                   updated_at, created_by
            FROM policy_cash_value_records WHERE id = ?
            """,
            (record_id,),
        ).fetchone()
        if row is None:
            raise CashValueNotFoundError(record_id)
        existing = _record(row)
        normalized = _normalize_record(connection, value, existing=existing)
        connection.execute(
            """
            UPDATE policy_cash_value_records
            SET valuation_date = ?, currency = ?, cash_value = ?,
                source_type = ?, source_document_id = ?,
                notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                normalized["valuationDate"], normalized["currency"],
                normalized["cashValue"], normalized["sourceType"],
                normalized["sourceDocumentId"],
                normalized["notes"], _now(), record_id,
            ),
        )
    return get_cash_value_record(database_path, record_id)
