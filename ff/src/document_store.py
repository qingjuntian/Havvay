"""Persistent storage for uploaded insurance product-term PDFs."""

import hashlib
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from policy_store import initialize_store as initialize_policy_store


DOCUMENT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")


def initialize_store(database_path: Path) -> None:
    initialize_policy_store(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS policy_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                storage_name TEXT NOT NULL UNIQUE,
                content_hash TEXT NOT NULL,
                page_count INTEGER NOT NULL,
                extracted_text TEXT NOT NULL,
                pages_json TEXT NOT NULL DEFAULT '[]',
                metadata TEXT NOT NULL,
                extraction_status TEXT NOT NULL,
                extraction_error TEXT NOT NULL,
                index_status TEXT NOT NULL,
                index_error TEXT NOT NULL,
                index_collection TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(policy_documents)")
        }
        if "pages_json" not in columns:
            connection.execute(
                "ALTER TABLE policy_documents ADD COLUMN pages_json TEXT NOT NULL DEFAULT '[]'"
            )


def _document_id(value: str) -> str:
    document_id = str(value).strip()
    if not DOCUMENT_ID_PATTERN.fullmatch(document_id):
        raise ValueError("条款文档 ID 无效。")
    return document_id


def _document(
    row: tuple[Any, ...],
    *,
    include_text: bool = False,
    include_pages: bool = False,
) -> dict[str, Any]:
    result = {
        "id": row[0],
        "filename": row[1],
        "contentHash": row[3],
        "pageCount": row[4],
        "metadata": json.loads(row[7]),
        "extractionStatus": row[8],
        "extractionError": row[9],
        "indexStatus": row[10],
        "indexError": row[11],
        "indexCollection": row[12],
        "createdAt": row[13],
        "updatedAt": row[14],
    }
    if include_text:
        result["extractedText"] = row[5]
    if include_pages:
        pages = json.loads(row[6])
        result["pages"] = pages if pages else ([row[5]] if row[5] else [])
    return result


def _policy_document_ids(connection: sqlite3.Connection, document_id: str) -> list[str]:
    rows = connection.execute(
        """
        SELECT policy_id FROM policy_document_links
        WHERE document_id = ? ORDER BY linked_at, policy_id
        """,
        (document_id,),
    ).fetchall()
    return [row[0] for row in rows]


def create_document(
    database_path: Path,
    document_directory: Path,
    filename: str,
    pdf_data: bytes,
    *,
    page_count: int,
    extracted_text: str,
    pages: list[str],
    metadata: dict[str, Any],
    extraction_error: str = "",
    policy_id: str = "",
) -> dict[str, Any]:
    initialize_store(database_path)
    policy_id = str(policy_id).strip()
    if len(policy_id) > 120:
        raise ValueError("保单 ID 无效。")
    if not pdf_data.startswith(b"%PDF-"):
        raise ValueError("文件内容不是有效的 PDF。")
    document_id = uuid.uuid4().hex
    storage_name = f"{document_id}.pdf"
    document_directory.mkdir(parents=True, exist_ok=True)
    final_path = document_directory / storage_name
    temporary_path = document_directory / f".{storage_name}.tmp"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    extraction_status = "failed" if extraction_error else "complete"
    content_hash = hashlib.sha256(pdf_data).hexdigest()

    try:
        with temporary_path.open("xb") as document_file:
            document_file.write(pdf_data)
        temporary_path.replace(final_path)
        with sqlite3.connect(database_path) as connection:
            if policy_id and connection.execute(
                "SELECT 1 FROM policies WHERE id = ?", (policy_id,)
            ).fetchone() is None:
                raise ValueError("保单不存在，无法关联条款文档。")
            connection.execute(
                """
                INSERT INTO policy_documents(
                    id, filename, storage_name, content_hash, page_count,
                    extracted_text, pages_json, metadata, extraction_status, extraction_error,
                    index_status, index_error, index_collection, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    filename,
                    storage_name,
                    content_hash,
                    max(0, int(page_count)),
                    extracted_text,
                    json.dumps(pages, ensure_ascii=False),
                    json.dumps(metadata, ensure_ascii=False),
                    extraction_status,
                    extraction_error,
                    "pending",
                    "",
                    "",
                    now,
                    now,
                ),
            )
            if policy_id:
                connection.execute(
                    """
                    INSERT INTO policy_document_links(policy_id, document_id, linked_at)
                    VALUES (?, ?, ?)
                    """,
                    (policy_id, document_id, now),
                )
    except Exception:
        temporary_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise

    return get_document(database_path, document_id) or {}


def get_document(
    database_path: Path,
    document_id: str,
    *,
    include_text: bool = False,
    include_pages: bool = False,
) -> dict[str, Any] | None:
    initialize_store(database_path)
    document_id = _document_id(document_id)
    with sqlite3.connect(database_path) as connection:
        row = connection.execute(
            """
            SELECT id, filename, storage_name, content_hash, page_count,
                   extracted_text, pages_json, metadata, extraction_status, extraction_error,
                   index_status, index_error, index_collection, created_at, updated_at
            FROM policy_documents WHERE id = ?
            """,
            (document_id,),
        ).fetchone()
        if row:
            document = _document(row, include_text=include_text, include_pages=include_pages)
            document["policyIds"] = _policy_document_ids(connection, document_id)
            return document
    return None


def list_documents(database_path: Path) -> list[dict[str, Any]]:
    initialize_store(database_path)
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT id, filename, storage_name, content_hash, page_count,
                   extracted_text, pages_json, metadata, extraction_status, extraction_error,
                   index_status, index_error, index_collection, created_at, updated_at
            FROM policy_documents ORDER BY created_at DESC, id DESC
            """
        ).fetchall()
        links = connection.execute(
            "SELECT policy_id, document_id FROM policy_document_links ORDER BY linked_at, policy_id"
        ).fetchall()
    policy_ids_by_document: dict[str, list[str]] = {}
    for policy_id, document_id in links:
        policy_ids_by_document.setdefault(document_id, []).append(policy_id)
    return [
        {**_document(row), "policyIds": policy_ids_by_document.get(row[0], [])}
        for row in rows
    ]


def set_policy_documents(
    database_path: Path,
    policy_id: str,
    document_ids: list[str],
) -> list[str]:
    initialize_store(database_path)
    policy_id = str(policy_id).strip()
    if not policy_id or len(policy_id) > 120:
        raise ValueError("保单 ID 无效。")
    if not isinstance(document_ids, list):
        raise ValueError("条款文档 ID 必须是数组。")
    normalized_ids = list(dict.fromkeys(_document_id(value) for value in document_ids))
    if len(normalized_ids) > 100:
        raise ValueError("单份保单最多关联 100 份条款文档。")

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with sqlite3.connect(database_path) as connection:
        if connection.execute(
            "SELECT 1 FROM policies WHERE id = ?", (policy_id,)
        ).fetchone() is None:
            raise ValueError("保单不存在。")
        if normalized_ids:
            placeholders = ",".join("?" for _ in normalized_ids)
            rows = connection.execute(
                f"SELECT id FROM policy_documents WHERE id IN ({placeholders})",
                normalized_ids,
            ).fetchall()
            existing_ids = {row[0] for row in rows}
            if existing_ids != set(normalized_ids):
                raise ValueError("包含不存在的条款文档。")
        connection.execute(
            "DELETE FROM policy_document_links WHERE policy_id = ?", (policy_id,)
        )
        connection.executemany(
            """
            INSERT INTO policy_document_links(policy_id, document_id, linked_at)
            VALUES (?, ?, ?)
            """,
            [(policy_id, document_id, now) for document_id in normalized_ids],
        )
    return normalized_ids


def set_index_status(
    database_path: Path,
    document_id: str,
    status: str,
    error: str = "",
    collection_name: str = "",
) -> dict[str, Any] | None:
    if status not in {"pending", "indexed", "failed"}:
        raise ValueError("条款文档索引状态无效。")
    initialize_store(database_path)
    document_id = _document_id(document_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with sqlite3.connect(database_path) as connection:
        cursor = connection.execute(
            """
            UPDATE policy_documents
            SET index_status = ?, index_error = ?,
                index_collection = CASE WHEN ? != '' THEN ? ELSE index_collection END,
                updated_at = ?
            WHERE id = ?
            """,
            (status, error[:1000], collection_name, collection_name, now, document_id),
        )
        if cursor.rowcount == 0:
            return None
    return get_document(database_path, document_id)


def set_extraction_result(
    database_path: Path,
    document_id: str,
    *,
    page_count: int,
    extracted_text: str,
    pages: list[str],
    metadata: dict[str, Any],
    error: str = "",
) -> dict[str, Any] | None:
    initialize_store(database_path)
    document_id = _document_id(document_id)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    extraction_status = "failed" if error else "complete"
    with sqlite3.connect(database_path) as connection:
        cursor = connection.execute(
            """
            UPDATE policy_documents
            SET page_count = ?, extracted_text = ?, pages_json = ?, metadata = ?,
                extraction_status = ?, extraction_error = ?, index_status = 'pending',
                index_error = '', updated_at = ?
            WHERE id = ?
            """,
            (
                max(0, int(page_count)),
                extracted_text[:2_000_000],
                json.dumps(pages, ensure_ascii=False),
                json.dumps(metadata, ensure_ascii=False),
                extraction_status,
                error[:1000],
                now,
                document_id,
            ),
        )
        if cursor.rowcount == 0:
            return None
    return get_document(database_path, document_id)


def document_path(document_directory: Path, document_id: str) -> Path:
    return document_directory / f"{_document_id(document_id)}.pdf"
