import logging

import pytest

import src.retriever as retriever_module


def test_retriever_searches_configured_collections_and_keeps_page_source(monkeypatch):
    collections = {
        "agent_docs": [{
            "id": "guide-1",
            "score": 0.4,
            "payload": {"source": "guide.md", "text": "General context"},
        }],
        "insurance_contracts": [{
            "id": "policy-1",
            "score": 0.9,
            "payload": {
                "source": "健康险条款.pdf",
                "page_number": 12,
                "text": "等待期为九十日。",
            },
        }],
    }
    created = []

    class FakeVectorStore:
        def __init__(self, collection_name, vector_size):
            created.append((collection_name, vector_size))
            self.collection_name = collection_name

        def search_by_vector(self, _embedding, top_k, document_ids=None):
            return collections[self.collection_name][:top_k]

    monkeypatch.setattr(retriever_module, "VectorStore", FakeVectorStore)
    monkeypatch.setattr(retriever_module, "get_embedding", lambda _query: [0.2, 0.4])
    monkeypatch.setenv("QDRANT_COLLECTIONS", "agent_docs,insurance_contracts")
    monkeypatch.setenv("EMBEDDING_DIMENSION", "2")

    retriever = retriever_module.Retriever()
    results = retriever.retrieve("健康险等待期", top_k=2)

    assert created == [("agent_docs", 2), ("insurance_contracts", 2)]
    assert results == [
        "Source: 健康险条款.pdf, 第 12 页\n等待期为九十日。",
        "Source: guide.md\nGeneral context",
    ]


def test_retriever_always_includes_dedicated_insurance_collection(monkeypatch):
    created = []

    class FakeVectorStore:
        def __init__(self, collection_name, vector_size):
            created.append(collection_name)

    monkeypatch.setattr(retriever_module, "VectorStore", FakeVectorStore)
    monkeypatch.setenv("QDRANT_COLLECTIONS", "agent_docs")
    monkeypatch.setenv("INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts_bge_m3")

    retriever_module.Retriever()

    assert created == ["agent_docs", "insurance_contracts_bge_m3"]


def test_retriever_returns_no_fabricated_context_for_empty_collections(monkeypatch):
    class EmptyVectorStore:
        def __init__(self, **_kwargs):
            pass

        def search_by_vector(self, _embedding, top_k):
            return []

    monkeypatch.setattr(retriever_module, "VectorStore", EmptyVectorStore)
    monkeypatch.setattr(retriever_module, "get_embedding", lambda _query: [0.2])
    monkeypatch.setenv("QDRANT_COLLECTIONS", "insurance_contracts")

    assert retriever_module.Retriever().retrieve("等待期") == []


def test_self_policy_retrieval_only_searches_linked_contract_documents(monkeypatch):
    calls = []
    document_id = "a" * 32

    class FakeVectorStore:
        def __init__(self, collection_name, vector_size):
            self.collection_name = collection_name

        def search_by_vector(self, _embedding, top_k, document_ids=None):
            calls.append((self.collection_name, document_ids))
            return [
                {
                    "id": "other",
                    "score": 1.0,
                    "payload": {
                        "document_id": "b" * 32,
                        "source": "other.pdf",
                        "text": "unrelated clause",
                    },
                },
                {
                    "id": "self",
                    "score": 0.5,
                    "payload": {
                        "document_id": document_id,
                        "source": "own-policy.pdf",
                        "page_number": 4,
                        "text": "本人保单条款",
                    },
                },
            ]

    monkeypatch.setattr(retriever_module, "VectorStore", FakeVectorStore)
    monkeypatch.setattr(retriever_module, "get_embedding", lambda _query: [0.2])
    monkeypatch.setenv("QDRANT_COLLECTIONS", "agent_docs,insurance_contracts")
    monkeypatch.setenv("INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts")
    monkeypatch.setenv("EMBEDDING_DIMENSION", "1")

    results = retriever_module.Retriever().retrieve(
        "护理保障", document_ids=[document_id]
    )

    assert calls == [("insurance_contracts", [document_id])]
    assert results == [
        f"Source: own-policy.pdf [document_id: {document_id}], 第 4 页\n本人保单条款"
    ]


def test_empty_self_policy_scope_never_searches_global_collections(monkeypatch):
    def unexpected_embedding(_query):
        raise AssertionError("An empty self-policy scope must not search")

    monkeypatch.setenv("RAG_ENABLED", "false")
    monkeypatch.setattr(retriever_module, "get_embedding", unexpected_embedding)

    assert retriever_module.Retriever().retrieve(
        "护理保障", document_ids=[]
    ) == []


def test_disabled_retriever_returns_no_self_policy_context(monkeypatch):
    monkeypatch.setenv("RAG_ENABLED", "false")

    assert retriever_module.Retriever().retrieve(
        "护理保障", document_ids=["a" * 32]
    ) == []


def test_retriever_surfaces_missing_embedding_configuration(monkeypatch):
    class EmptyVectorStore:
        def __init__(self, **_kwargs):
            pass

    def fail_embedding(_query):
        raise RuntimeError("Set EMBEDDING_API_KEY")

    monkeypatch.setattr(retriever_module, "VectorStore", EmptyVectorStore)
    monkeypatch.setattr(retriever_module, "get_embedding", fail_embedding)
    monkeypatch.setenv("QDRANT_COLLECTIONS", "insurance_contracts")

    with pytest.raises(RuntimeError, match="EMBEDDING_API_KEY"):
        retriever_module.Retriever().retrieve("等待期")


def test_retriever_can_be_disabled_before_embedding_is_configured(monkeypatch):
    def unexpected_embedding(_query):
        raise AssertionError("Embedding must not be called when RAG is disabled")

    monkeypatch.setenv("RAG_ENABLED", "false")
    monkeypatch.setattr(retriever_module, "get_embedding", unexpected_embedding)

    retriever = retriever_module.Retriever()

    assert retriever.vector_stores == []
    assert retriever.retrieve("等待期") == []


def test_retriever_logs_candidates_scores_and_selected_sources(caplog, monkeypatch):
    class ScoredVectorStore:
        collection_name = "insurance_contracts"

        def search_by_vector(self, _embedding, top_k):
            return [{
                "id": "point-17",
                "score": 0.91,
                "payload": {
                    "document_id": "doc-17",
                    "source": "contract.pdf",
                    "text": "private contract text",
                },
            }][:top_k]

    monkeypatch.setenv("AGENT_ENVIRONMENT", "production")
    monkeypatch.setattr(retriever_module, "get_embedding", lambda _query: [0.1])
    retriever = retriever_module.Retriever.__new__(retriever_module.Retriever)
    retriever.enabled = True
    retriever.vector_stores = [ScoredVectorStore()]
    retriever.unavailable_collections = []
    retriever.unavailable_collection_errors = {}
    logger = logging.getLogger("agent_starter")
    propagate = logger.propagate
    logger.propagate = True
    try:
        with caplog.at_level(logging.INFO, logger="agent_starter"):
            results = retriever.retrieve("private query", top_k=2)
    finally:
        logger.propagate = propagate

    events = {
        record.event: record.fields
        for record in caplog.records
        if getattr(record, "event", "").startswith("agent.retriever.")
    }
    assert results == ["Source: contract.pdf\nprivate contract text"]
    candidate = events["agent.retriever.collection.completed"]["candidate_documents"][0]
    assert candidate["collection_rank"] == 1
    assert candidate["document_id"] == "doc-17"
    assert candidate["document_id_available"] is True
    assert candidate["source"] == "contract.pdf"
    assert candidate["source_available"] is True
    assert candidate["score"] == 0.91
    assert candidate["point_id_available"] is True
    assert "point_id" not in candidate
    selected = events["agent.retriever.completed"]["selected_documents"][0]
    assert selected["rank"] == 1
    assert selected["document_id"] == "doc-17"
    assert selected["source"] == "contract.pdf"
    assert selected["source_available"] is True
    assert "query" not in events["agent.retriever.started"]
    assert "document" not in selected


def test_retriever_raises_when_every_collection_search_fails(monkeypatch):
    class BrokenVectorStore:
        collection_name = "insurance_contracts"

        def search_by_vector(self, _embedding, top_k):
            raise RuntimeError("secret-bearing upstream error")

    monkeypatch.setattr(retriever_module, "get_embedding", lambda _query: [0.1])
    retriever = retriever_module.Retriever.__new__(retriever_module.Retriever)
    retriever.enabled = True
    retriever.vector_stores = [BrokenVectorStore()]
    retriever.unavailable_collections = []
    retriever.unavailable_collection_errors = {}

    with pytest.raises(RuntimeError, match="All configured vector collection searches failed"):
        retriever.retrieve("query")