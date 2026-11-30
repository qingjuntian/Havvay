import hashlib
import io
import json

import scripts.index_pdfs as index_pdfs


def test_extract_pdf_pages_posts_pdf_to_ff_and_returns_page_text(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(json.dumps({"pages": ["第一页", "第二页"]}).encode("utf-8"))

    monkeypatch.setattr(index_pdfs, "urlopen", fake_urlopen)

    pages = index_pdfs.extract_pdf_pages(b"%PDF-1.7 data", "http://ff.test")

    assert pages == ["第一页", "第二页"]
    request, timeout = calls[0]
    assert request.full_url == "http://ff.test/extract-pdf"
    assert request.get_method() == "POST"
    assert request.data == b"%PDF-1.7 data"
    assert timeout == 180


def test_extract_pdf_pages_uses_service_auth_for_internal_ff_endpoint(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        return io.BytesIO(json.dumps({"pages": ["条款内容"]}).encode("utf-8"))

    monkeypatch.setattr(index_pdfs, "urlopen", fake_urlopen)

    pages = index_pdfs.extract_pdf_pages(
        b"%PDF-1.7 data", "http://ff.test", agent_token="shared-token"
    )

    request, timeout = calls[0]
    assert pages == ["条款内容"]
    assert request.full_url == "http://ff.test/api/internal/extract-pdf"
    assert request.get_header("Authorization") == "Bearer shared-token"
    assert timeout == 180


def test_chunk_pages_preserves_page_and_heading_and_redacts_identifiers():
    chunks = index_pdfs.chunk_pages([
        "等待期\n保险责任自生效之日起九十日。",
        "客户资料\n证件号码 11010519491231002X，联系电话 13800138000",
    ])

    assert chunks[0]["page_number"] == 1
    assert chunks[0]["heading"] == "等待期"
    assert chunks[1]["page_number"] == 2
    assert "11010519491231002X" not in chunks[1]["text"]
    assert "13800138000" not in chunks[1]["text"]


def test_index_document_upserts_page_metadata_and_removes_stale_chunks(monkeypatch, tmp_path):
    pdf_path = tmp_path / "健康险.pdf"
    pdf_data = b"%PDF-1.7 test contract"
    pdf_path.write_bytes(pdf_data)
    writes = []
    deletions = []

    class FakeVectorStore:
        collection_name = "insurance_terms"

        def upsert(self, **kwargs):
            writes.append(kwargs)

        def delete_by_metadata(self, *args, **kwargs):
            deletions.append((args, kwargs))

    extraction_calls = []

    def fake_extract_pdf_pages(*args):
        extraction_calls.append(args)
        return ["等待期\n等待期为九十日。"]

    monkeypatch.setattr(index_pdfs, "extract_pdf_pages", fake_extract_pdf_pages)
    monkeypatch.setattr(index_pdfs, "get_embeddings", lambda texts: [[0.1, 0.2] for _ in texts])
    monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")
    monkeypatch.setenv("FF_AGENT_TOKEN", "shared-token")

    count = index_pdfs.index_document(
        pdf_path,
        tmp_path,
        FakeVectorStore(),
        "http://ff.test",
        batch_size=4,
    )

    assert count == 1
    assert extraction_calls == [(pdf_data, "http://ff.test", "shared-token")]
    assert len(writes) == 1
    payload = writes[0]["payloads"][0]
    assert payload["source"] == "健康险.pdf"
    assert payload["page_number"] == 1
    assert payload["knowledge_base_id"] == "family-insurance"
    assert payload["content_hash"] == hashlib.sha256(pdf_data).hexdigest()
    assert payload["embedding_model"] == "test-embedding-model"
    assert deletions == [(('source', '健康险.pdf'), {
        'exclude_field': 'content_hash',
        'exclude_value': hashlib.sha256(pdf_data).hexdigest(),
    })]


def test_index_policy_pages_upserts_redacted_text_and_replaces_stale_chunks(monkeypatch):
    writes = []
    deletions = []

    class FakeVectorStore:
        def upsert(self, **kwargs):
            writes.append(kwargs)

        def delete_by_metadata(self, *args, **kwargs):
            deletions.append((args, kwargs))

    monkeypatch.setattr(index_pdfs, "get_embeddings", lambda texts: [[0.1, 0.2] for _ in texts])
    monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")
    pages = ["等待期\n保险责任自生效之日起九十日。", "客户资料 联系电话 13800138000"]

    result = index_pdfs.index_policy_pages(
        "policy-123", "健康险.pdf", pages, FakeVectorStore(), batch_size=4,
    )

    assert result["policy_id"] == "policy-123"
    assert result["chunk_count"] == 2
    assert len(writes) == 1
    payload = writes[0]["payloads"][1]
    assert payload["policy_id"] == "policy-123"
    assert payload["source"] == "健康险.pdf"
    assert payload["knowledge_base_id"] == "family-insurance"
    assert payload["embedding_model"] == "test-embedding-model"
    assert "13800138000" not in payload["text"]
    assert deletions == [(('policy_id', 'policy-123'), {
        'exclude_field': 'content_hash',
        'exclude_value': result["content_hash"],
    })]


def test_index_contract_pages_uses_document_id_metadata(monkeypatch):
    writes = []
    deletions = []

    class FakeVectorStore:
        collection_name = "insurance_contracts_bge_m3"

        def upsert(self, **kwargs):
            writes.append(kwargs)

        def delete_by_metadata(self, *args, **kwargs):
            deletions.append((args, kwargs))

    monkeypatch.setattr(index_pdfs, "get_embeddings", lambda texts: [[0.1, 0.2] for _ in texts])
    monkeypatch.setenv("EMBEDDING_MODEL", "test-embedding-model")

    result = index_pdfs.index_contract_pages(
        "document-123",
        "医疗险条款.pdf",
        ["等待期\n条款责任内容"],
        FakeVectorStore(),
        batch_size=4,
        metadata={"productName": "家庭医疗险"},
        source_service="baoview",
        source_hash="pdf-sha256",
    )

    assert result["document_id"] == "document-123"
    assert result["chunk_count"] == 1
    payload = writes[0]["payloads"][0]
    assert payload["document_id"] == "document-123"
    assert payload["filename"] == "医疗险条款.pdf"
    assert payload["knowledge_base_id"] == "family-insurance"
    assert payload["source_type"] == "insurance_contract"
    assert payload["embedding_model"] == "test-embedding-model"
    assert payload["metadata"] == {"productName": "家庭医疗险"}
    assert payload["source_service"] == "baoview"
    assert payload["source_hash"] == "pdf-sha256"
    assert result["collection"] == "insurance_contracts_bge_m3"
    assert deletions == [(("document_id", "document-123"), {
        "exclude_field": "content_hash",
        "exclude_value": result["content_hash"],
    })]

def test_delete_policy_document_removes_all_chunks_for_policy():
    deletions = []

    class FakeVectorStore:
        def delete_by_metadata(self, *args, **kwargs):
            deletions.append((args, kwargs))

    index_pdfs.delete_policy_document("policy-123", FakeVectorStore())

    assert deletions == [(('policy_id', 'policy-123'), {})]