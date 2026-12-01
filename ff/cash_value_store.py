"""SQLite-backed actual cash values and versioned policy projections."""

import sqlite3
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from policy_store import initialize_store as initialize_policy_store


ACTUAL_SOURCE_TYPES = {
    "manual", "insurer_statement", "insurer_quotation", "policy_document", "other",
}
PROJECTION_SOURCE_TYPES = {
    "insurer_illustration", "policy_cash_value_table", "policy_document", "manual", "other",
}
PROJECTION_STATUSES = {"draft", "confirmed", "superseded"}
PROJECTION_BASES = {"guaranteed", "non_guaranteed"}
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
    """Raised when a cash value record or projection does not exist."""


class CashValueConflictError(ValueError):
    """Raised when an immutable projection cannot be changed."""


def _connect(database_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_cash_value_store(database_path: Path) -> None:
    initialize_policy_store(database_path)
    with _connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS policy_cash_value_records (
                id TEXT PRIMARY KEY,
                policy_id TEXT NOT NULL REFERENCES policies(id),
                valuation_date TEXT NOT NULL
                    CHECK(valuation_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
                currency TEXT NOT NULL CHECK(currency GLOB '[A-Z][A-Z][A-Z]'),
                cash_value TEXT,
                surrender_value TEXT,
                source_type TEXT NOT NULL CHECK(source_type IN (
                    'manual', 'insurer_statement', 'insurer_quotation',
                    'policy_document', 'other'
                )),
                source_document_id TEXT,
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT,
                CHECK(cash_value IS NOT NULL OR surrender_value IS NOT NULL),
                CHECK(cash_value IS NULL OR (
                    length(cash_value) BETWEEN 1 AND 19
                    AND cash_value NOT GLOB '*[^0-9.]*'
                    AND length(cash_value) - length(replace(cash_value, '.', '')) <= 1
                    AND (instr(cash_value, '.') = 0 OR
                         (instr(cash_value, '.') > 1 AND length(cash_value) - instr(cash_value, '.') <= 2))
                )),
                CHECK(surrender_value IS NULL OR (
                    length(surrender_value) BETWEEN 1 AND 19
                    AND surrender_value NOT GLOB '*[^0-9.]*'
                    AND length(surrender_value) - length(replace(surrender_value, '.', '')) <= 1
                    AND (instr(surrender_value, '.') = 0 OR
                         (instr(surrender_value, '.') > 1 AND length(surrender_value) - instr(surrender_value, '.') <= 2))
                ))
            );
            CREATE INDEX IF NOT EXISTS policy_cash_value_records_policy_date
                ON policy_cash_value_records(policy_id, valuation_date DESC);
            CREATE TABLE IF NOT EXISTS policy_cash_value_projections (
                id TEXT PRIMARY KEY,
                policy_id TEXT NOT NULL REFERENCES policies(id),
                currency TEXT NOT NULL CHECK(currency GLOB '[A-Z][A-Z][A-Z]'),
                projection_date TEXT NOT NULL
                    CHECK(projection_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
                source_type TEXT NOT NULL CHECK(source_type IN (
                    'insurer_illustration', 'policy_cash_value_table',
                    'policy_document', 'manual', 'other'
                )),
                source_document_id TEXT,
                status TEXT NOT NULL DEFAULT 'draft'
                    CHECK(status IN ('draft', 'confirmed', 'superseded')),
                notes TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                created_by TEXT
            );
            CREATE INDEX IF NOT EXISTS policy_cash_value_projections_policy_date
                ON policy_cash_value_projections(policy_id, projection_date DESC);
            CREATE TABLE IF NOT EXISTS policy_cash_value_projection_points (
                id TEXT PRIMARY KEY,
                projection_id TEXT NOT NULL
                    REFERENCES policy_cash_value_projections(id) ON DELETE CASCADE,
                target_date TEXT NOT NULL
                    CHECK(target_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
                policy_year INTEGER,
                projection_basis TEXT NOT NULL
                    CHECK(projection_basis IN ('guaranteed', 'non_guaranteed')),
                cash_value TEXT,
                surrender_value TEXT,
                notes TEXT,
                CHECK(policy_year IS NULL OR policy_year >= 1),
                CHECK(cash_value IS NOT NULL OR surrender_value IS NOT NULL),
                CHECK(cash_value IS NULL OR (
                    length(cash_value) BETWEEN 1 AND 19
                    AND cash_value NOT GLOB '*[^0-9.]*'
                    AND length(cash_value) - length(replace(cash_value, '.', '')) <= 1
                    AND (instr(cash_value, '.') = 0 OR
                         (instr(cash_value, '.') > 1 AND length(cash_value) - instr(cash_value, '.') <= 2))
                )),
                CHECK(surrender_value IS NULL OR (
                    length(surrender_value) BETWEEN 1 AND 19
                    AND surrender_value NOT GLOB '*[^0-9.]*'
                    AND length(surrender_value) - length(replace(surrender_value, '.', '')) <= 1
                    AND (instr(surrender_value, '.') = 0 OR
                         (instr(surrender_value, '.') > 1 AND length(surrender_value) - instr(surrender_value, '.') <= 2))
                )),
                UNIQUE(projection_id, target_date, projection_basis)
            );
            CREATE INDEX IF NOT EXISTS policy_cash_value_projection_points_date
                ON policy_cash_value_projection_points(projection_id, target_date);
            """
        )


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
        "surrenderValue": row[5],
        "sourceType": row[6],
        "sourceDocumentId": row[7],
        "notes": row[8],
        "createdAt": row[9],
        "updatedAt": row[10],
        "createdBy": row[11],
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
    surrender_value = _amount(merged.get("surrenderValue"), "退保价值")
    if cash_value is None and surrender_value is None:
        raise CashValueValidationError("现金价值和退保价值至少填写一项。")
    source_type = str(merged.get("sourceType") or "").strip()
    if source_type not in ACTUAL_SOURCE_TYPES:
        raise CashValueValidationError("实际记录来源类型无效。")
    return {
        "valuationDate": _required_date(merged.get("valuationDate"), "估值日期"),
        "currency": _currency(merged.get("currency")),
        "cashValue": cash_value,
        "surrenderValue": surrender_value,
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
                surrender_value, source_type, source_document_id, notes,
                created_at, updated_at, created_by
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id, policy_id, normalized["valuationDate"],
                normalized["currency"], normalized["cashValue"],
                normalized["surrenderValue"], normalized["sourceType"],
                normalized["sourceDocumentId"], normalized["notes"],
                now, now, created_by,
            ),
        )
        row = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   surrender_value, source_type, source_document_id, notes,
                   created_at, updated_at, created_by
            FROM policy_cash_value_records WHERE id = ?
            """,
            (record_id,),
        ).fetchone()
        return _record(row)


def list_cash_value_records(database_path: Path, policy_id: str) -> list[dict[str, Any]]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        rows = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   surrender_value, source_type, source_document_id, notes,
                   created_at, updated_at, created_by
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
        projection_rows = connection.execute(
            """
            SELECT projection.policy_id, projection.id, projection.currency,
                   projection.projection_date, projection.created_at,
                   point.target_date, point.projection_basis, point.cash_value
            FROM policy_cash_value_projections AS projection
            LEFT JOIN policy_cash_value_projection_points AS point
                ON point.projection_id = projection.id
            WHERE projection.status = 'confirmed'
            ORDER BY projection.policy_id, projection.projection_date DESC,
                     projection.created_at DESC, projection.id DESC,
                     point.target_date DESC
            """
        ).fetchall()

    empty_policies = [
        {"policyId": row[0], "policyName": row[1], "points": []}
        for row in policies
    ]
    policy_names = {row[0]: row[1] for row in policies}
    projection_points = {}
    for row in projection_rows:
        policy_id, projection_id, currency, projection_date, _, target_date, basis, cash_value = row
        if target_date is None:
            continue
        year = int(target_date[:4])
        key = (policy_id, year, basis)
        projection_points.setdefault(key, {
            "currency": currency,
            "projectionDate": projection_date,
            "targetDate": target_date,
            "basis": basis,
            "cashValue": cash_value,
        })

    projection_totals: dict[tuple[int, str, str], dict[str, Any]] = {}
    for (policy_id, year, basis), point in projection_points.items():
        currency = point["currency"]
        bucket = projection_totals.setdefault((year, currency, basis), {
            "total": Decimal("0"),
            "policyCount": 0,
            "unknownPolicies": [],
            "components": [],
        })
        detail = {
            "policyId": policy_id,
            "policyName": policy_names.get(policy_id, policy_id),
            "projectionDate": point["projectionDate"],
            "targetDate": point["targetDate"],
        }
        if point["cashValue"] is None:
            bucket["unknownPolicies"].append(detail)
            continue
        bucket["total"] += Decimal(point["cashValue"])
        bucket["policyCount"] += 1
        bucket["components"].append({**detail, "cashValue": point["cashValue"]})

    projection_currencies = []
    if projection_totals:
        projection_years = [
            year for year, _, _ in projection_totals
        ]
        first_projection_year = min(projection_years)
        last_projection_year = max(projection_years)
        currencies_with_projections = sorted({currency for _, currency, _ in projection_totals})
        for currency in currencies_with_projections:
            points = []
            for year in range(first_projection_year, last_projection_year + 1):
                point = {"year": year}
                for basis in ("guaranteed", "non_guaranteed"):
                    bucket = projection_totals.get((year, currency, basis), {
                        "total": Decimal("0"),
                        "policyCount": 0,
                        "unknownPolicies": [],
                        "components": [],
                    })
                    point[basis] = {
                        "total": format(bucket["total"], ".2f") if bucket["policyCount"] else None,
                        "policyCount": bucket["policyCount"],
                        "unknownPolicies": bucket["unknownPolicies"],
                        "components": bucket["components"],
                    }
                points.append(point)
            projection_currencies.append({"currency": currency, "points": points})

    if not rows:
        return {
            "firstYear": None,
            "lastYear": None,
            "currencies": [],
            "policies": empty_policies,
            "projectionCurrencies": projection_currencies,
        }

    latest_record_year = max(int(row[1][:4]) for row in rows)
    last_year = through_year if through_year is not None else max(date.today().year, latest_record_year)
    end_date = f"{last_year:04d}-12-31"
    eligible_rows = [row for row in rows if row[1] <= end_date]
    if not eligible_rows:
        return {"firstYear": None, "lastYear": last_year, "currencies": [], "policies": empty_policies}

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
        "projectionCurrencies": projection_currencies,
    }


def get_cash_value_record(database_path: Path, record_id: str) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, policy_id, valuation_date, currency, cash_value,
                   surrender_value, source_type, source_document_id, notes,
                   created_at, updated_at, created_by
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
                   surrender_value, source_type, source_document_id, notes,
                   created_at, updated_at, created_by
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
                surrender_value = ?, source_type = ?, source_document_id = ?,
                notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                normalized["valuationDate"], normalized["currency"],
                normalized["cashValue"], normalized["surrenderValue"],
                normalized["sourceType"], normalized["sourceDocumentId"],
                normalized["notes"], _now(), record_id,
            ),
        )
    return get_cash_value_record(database_path, record_id)


def _point(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "targetDate": row[1],
        "policyYear": row[2],
        "projectionBasis": row[3],
        "cashValue": row[4],
        "surrenderValue": row[5],
        "notes": row[6],
    }


def _normalize_points(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise CashValueValidationError("预期值点必须是列表。")
    points = []
    seen: set[tuple[str, str]] = set()
    for point in value:
        if not isinstance(point, dict):
            raise CashValueValidationError("每个预期值点必须是对象。")
        target_date = _required_date(point.get("targetDate"), "目标日期")
        basis = str(point.get("projectionBasis") or "").strip()
        if basis not in PROJECTION_BASES:
            raise CashValueValidationError("演示基础无效。")
        key = (target_date, basis)
        if key in seen:
            raise CashValueValidationError("同一未来现金价值预期中，目标日期和演示基础不能重复。")
        seen.add(key)
        policy_year_value = point.get("policyYear")
        if policy_year_value in (None, ""):
            policy_year = None
        else:
            if isinstance(policy_year_value, bool):
                raise CashValueValidationError("保单年度必须是正整数。")
            try:
                policy_year = int(str(policy_year_value))
            except (TypeError, ValueError) as error:
                raise CashValueValidationError("保单年度必须是正整数。") from error
            if policy_year < 1 or str(policy_year) != str(policy_year_value).strip():
                raise CashValueValidationError("保单年度必须是正整数。")
        cash_value = _amount(point.get("cashValue"), "预期现金价值")
        surrender_value = _amount(point.get("surrenderValue"), "预期退保价值")
        if cash_value is None and surrender_value is None:
            raise CashValueValidationError("每个预期值点至少填写现金价值或退保价值。")
        points.append({
            "id": str(uuid.uuid4()),
            "targetDate": target_date,
            "policyYear": policy_year,
            "projectionBasis": basis,
            "cashValue": cash_value,
            "surrenderValue": surrender_value,
            "notes": _optional_text(point.get("notes"), "预期值点备注"),
        })
    return points


def _normalize_projection(
    connection: sqlite3.Connection,
    value: Any,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CashValueValidationError("未来现金价值预期必须是对象。")
    source_type = str(value.get("sourceType") or "").strip()
    if source_type not in PROJECTION_SOURCE_TYPES:
        raise CashValueValidationError("预期来源类型无效。")
    return {
        "currency": _currency(value.get("currency")),
        "projectionDate": _required_date(value.get("projectionDate"), "演示日期"),
        "sourceType": source_type,
        "sourceDocumentId": _source_document(connection, value.get("sourceDocumentId")),
        "notes": _optional_text(value.get("notes"), "备注"),
        "points": _normalize_points(value.get("points", [])),
    }


def _projection(connection: sqlite3.Connection, row: tuple[Any, ...]) -> dict[str, Any]:
    points = connection.execute(
        """
        SELECT id, target_date, policy_year, projection_basis, cash_value,
               surrender_value, notes
        FROM policy_cash_value_projection_points
        WHERE projection_id = ?
        ORDER BY target_date, projection_basis
        """,
        (row[0],),
    ).fetchall()
    return {
        "id": row[0],
        "policyId": row[1],
        "currency": row[2],
        "projectionDate": row[3],
        "sourceType": row[4],
        "sourceDocumentId": row[5],
        "status": row[6],
        "notes": row[7],
        "createdAt": row[8],
        "updatedAt": row[9],
        "createdBy": row[10],
        "points": [_point(point) for point in points],
    }


def _insert_points(
    connection: sqlite3.Connection,
    projection_id: str,
    points: list[dict[str, Any]],
) -> None:
    connection.executemany(
        """
        INSERT INTO policy_cash_value_projection_points(
            id, projection_id, target_date, policy_year, projection_basis,
            cash_value, surrender_value, notes
        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                point["id"], projection_id, point["targetDate"],
                point["policyYear"], point["projectionBasis"],
                point["cashValue"], point["surrenderValue"], point["notes"],
            )
            for point in points
        ],
    )


def create_cash_value_projection(
    database_path: Path,
    policy_id: str,
    value: Any,
    *,
    created_by: str | None = None,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        normalized = _normalize_projection(connection, value)
        now = _now()
        projection_id = str(uuid.uuid4())
        connection.execute(
            """
            INSERT INTO policy_cash_value_projections(
                id, policy_id, currency, projection_date, source_type,
                source_document_id, status, notes, created_at, updated_at,
                created_by
            ) VALUES(?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)
            """,
            (
                projection_id, policy_id, normalized["currency"],
                normalized["projectionDate"], normalized["sourceType"],
                normalized["sourceDocumentId"], normalized["notes"],
                now, now, created_by,
            ),
        )
        _insert_points(connection, projection_id, normalized["points"])
        row = connection.execute(
            """
            SELECT id, policy_id, currency, projection_date, source_type,
                   source_document_id, status, notes, created_at, updated_at,
                   created_by
            FROM policy_cash_value_projections WHERE id = ?
            """,
            (projection_id,),
        ).fetchone()
        return _projection(connection, row)


def list_cash_value_projections(
    database_path: Path, policy_id: str
) -> list[dict[str, Any]]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        _require_policy(connection, policy_id)
        rows = connection.execute(
            """
            SELECT id, policy_id, currency, projection_date, source_type,
                   source_document_id, status, notes, created_at, updated_at,
                   created_by
            FROM policy_cash_value_projections WHERE policy_id = ?
            ORDER BY projection_date DESC, created_at DESC, id DESC
            """,
            (policy_id,),
        ).fetchall()
        return [_projection(connection, row) for row in rows]


def get_cash_value_projection(
    database_path: Path, projection_id: str
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, policy_id, currency, projection_date, source_type,
                   source_document_id, status, notes, created_at, updated_at,
                   created_by
            FROM policy_cash_value_projections WHERE id = ?
            """,
            (projection_id,),
        ).fetchone()
        if row is None:
            raise CashValueNotFoundError(projection_id)
        return _projection(connection, row)


def update_cash_value_projection(
    database_path: Path,
    projection_id: str,
    value: Any,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    if not isinstance(value, dict):
        raise CashValueValidationError("未来现金价值预期必须是对象。")
    with _connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, policy_id, currency, projection_date, source_type,
                   source_document_id, status, notes, created_at, updated_at,
                   created_by
            FROM policy_cash_value_projections WHERE id = ?
            """,
            (projection_id,),
        ).fetchone()
        if row is None:
            raise CashValueNotFoundError(projection_id)
        existing = _projection(connection, row)
        requested_status = value.get("status")
        if requested_status == "superseded":
            connection.execute(
                """
                UPDATE policy_cash_value_projections
                SET status = 'superseded', updated_at = ? WHERE id = ?
                """,
                (_now(), projection_id),
            )
        else:
            if existing["status"] != "draft":
                raise CashValueConflictError(
                    "已确认或已替代的未来现金价值预期不能编辑；请创建新版本。"
                )
            if requested_status is not None:
                raise CashValueValidationError("请使用确认操作变更预期状态。")
            merged = {
                **existing,
                **value,
                "points": value.get("points", existing["points"]),
            }
            normalized = _normalize_projection(connection, merged)
            connection.execute(
                """
                UPDATE policy_cash_value_projections
                SET currency = ?, projection_date = ?, source_type = ?,
                    source_document_id = ?, notes = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    normalized["currency"], normalized["projectionDate"],
                    normalized["sourceType"], normalized["sourceDocumentId"],
                    normalized["notes"], _now(), projection_id,
                ),
            )
            connection.execute(
                "DELETE FROM policy_cash_value_projection_points WHERE projection_id = ?",
                (projection_id,),
            )
            _insert_points(connection, projection_id, normalized["points"])
        updated = connection.execute(
            """
            SELECT id, policy_id, currency, projection_date, source_type,
                   source_document_id, status, notes, created_at, updated_at,
                   created_by
            FROM policy_cash_value_projections WHERE id = ?
            """,
            (projection_id,),
        ).fetchone()
        return _projection(connection, updated)


def confirm_cash_value_projection(
    database_path: Path,
    projection_id: str,
) -> dict[str, Any]:
    initialize_cash_value_store(database_path)
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT status FROM policy_cash_value_projections WHERE id = ?",
            (projection_id,),
        ).fetchone()
        if row is None:
            raise CashValueNotFoundError(projection_id)
        if row[0] != "draft":
            raise CashValueConflictError("只有草稿预期可以确认。")
        point_count = connection.execute(
            "SELECT COUNT(*) FROM policy_cash_value_projection_points WHERE projection_id = ?",
            (projection_id,),
        ).fetchone()[0]
        if point_count == 0:
            raise CashValueValidationError("未来现金价值预期至少需要一个预期值点才能确认。")
        connection.execute(
            """
            UPDATE policy_cash_value_projections
            SET status = 'confirmed', updated_at = ? WHERE id = ?
            """,
            (_now(), projection_id),
        )
    return get_cash_value_projection(database_path, projection_id)
