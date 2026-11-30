import sqlite3

import pytest

from document_store import (
    create_document,
    document_path,
    get_document,
    list_documents,
    set_policy_documents,
    set_extraction_result,
    set_index_status,
)
from policy_store import create_policy, delete_policy


def test_document_store_persists_original_and_extracted_text(tmp_path):
    database = tmp_path / "ff.sqlite3"
    directory = tmp_path / "policy-documents"
    pdf_data = b"%PDF-1.7 contract"

    document = create_document(
        database,
        directory,
        "产品条款.pdf",
        pdf_data,
        page_count=3,
        extracted_text="保险责任文本",
        pages=["保险责任文本", "缴费说明"],
        metadata={"productName": "家庭医疗险"},
    )

    assert document["filename"] == "产品条款.pdf"
    assert document["pageCount"] == 3
    assert document["extractionStatus"] == "complete"
    assert document["indexStatus"] == "pending"
    assert document_path(directory, document["id"]).read_bytes() == pdf_data
    assert get_document(database, document["id"], include_text=True)["extractedText"] == "保险责任文本"
    assert get_document(database, document["id"], include_pages=True)["pages"] == [
        "保险责任文本",
        "缴费说明",
    ]
    assert list_documents(database) == [document]

    indexed = set_index_status(database, document["id"], "indexed")

    assert indexed["indexStatus"] == "indexed"
    assert set_index_status(database, "0" * 32, "failed") is None


def test_document_store_records_extraction_failures_without_losing_pdf(tmp_path):
    database = tmp_path / "ff.sqlite3"
    directory = tmp_path / "policy-documents"

    document = create_document(
        database,
        directory,
        "扫描件.pdf",
        b"%PDF-1.7 scan",
        page_count=0,
        extracted_text="",
        pages=[],
        metadata={},
        extraction_error="没有可提取文字",
    )

    assert document["extractionStatus"] == "failed"
    assert document["extractionError"] == "没有可提取文字"
    assert document_path(directory, document["id"]).is_file()


def test_document_store_migrates_legacy_text_for_reindexing(tmp_path):
    database = tmp_path / "ff.sqlite3"
    document_id = "1" * 32
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE policy_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                storage_name TEXT NOT NULL UNIQUE,
                content_hash TEXT NOT NULL,
                page_count INTEGER NOT NULL,
                extracted_text TEXT NOT NULL,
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
        connection.execute(
            """
            INSERT INTO policy_documents VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                document_id,
                "旧条款.pdf",
                f"{document_id}.pdf",
                "legacy-hash",
                2,
                "已提取的旧条款全文",
                "{}",
                "complete",
                "",
                "failed",
                "旧索引失败",
                "",
                "2024-01-01T00:00:00+00:00",
                "2024-01-01T00:00:00+00:00",
            ),
        )

    document = get_document(database, document_id, include_pages=True)

    assert document["pages"] == ["已提取的旧条款全文"]


def test_policy_documents_can_be_shared_and_unlinked_without_deleting_pdf(tmp_path):
    database = tmp_path / "ff.sqlite3"
    directory = tmp_path / "policy-documents"
    for policy_id, name in (("policy-1", "家庭医疗险"), ("policy-2", "配偶医疗险")):
        create_policy(database, {
            "id": policy_id,
            "name": name,
            "insured": name,
            "startDate": "2026-01-01",
        })

    document = create_document(
        database,
        directory,
        "通用医疗险条款.pdf",
        b"%PDF-1.7 shared terms",
        page_count=1,
        extracted_text="保险责任",
        pages=["保险责任"],
        metadata={"productName": "家庭医疗险"},
        policy_id="policy-1",
    )
    set_policy_documents(database, "policy-2", [document["id"]])

    assert get_document(database, document["id"])["policyIds"] == ["policy-1", "policy-2"]
    assert list_documents(database)[0]["policyIds"] == ["policy-1", "policy-2"]

    set_policy_documents(database, "policy-1", [])
    assert get_document(database, document["id"])["policyIds"] == ["policy-2"]
    assert delete_policy(database, "policy-2")
    assert get_document(database, document["id"])["policyIds"] == []
    assert document_path(directory, document["id"]).is_file()


def test_document_store_updates_extraction_result_without_losing_policy_links(tmp_path):
    database = tmp_path / "ff.sqlite3"
    directory = tmp_path / "policy-documents"
    create_policy(database, {
        "id": "policy-1",
        "name": "家庭医疗险",
        "insured": "林先生",
        "startDate": "2026-01-01",
    })
    document = create_document(
        database,
        directory,
        "医疗险条款.pdf",
        b"%PDF-1.7 terms",
        page_count=0,
        extracted_text="",
        pages=[],
        metadata={},
        extraction_error="第一次提取失败",
        policy_id="policy-1",
    )

    updated = set_extraction_result(
        database,
        document["id"],
        page_count=2,
        extracted_text="等待期为九十日",
        pages=["等待期", "为九十日"],
        metadata={"productName": "家庭医疗险"},
    )

    assert updated["extractionStatus"] == "complete"
    assert updated["extractionError"] == ""
    assert updated["indexStatus"] == "pending"
    assert updated["policyIds"] == ["policy-1"]
    assert get_document(database, document["id"], include_pages=True)["pages"] == [
        "等待期",
        "为九十日",
    ]


@pytest.mark.parametrize("document_id", ["../outside", "not-a-uuid", ""])
def test_document_store_rejects_unsafe_ids(tmp_path, document_id):
    with pytest.raises(ValueError):
        document_path(tmp_path, document_id)
