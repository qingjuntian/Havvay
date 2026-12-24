from types import SimpleNamespace

import pytest

from src.vector_store import VectorStore


@pytest.mark.parametrize("search_method", ["search", "query_points"])
def test_search_by_vector_filters_to_exact_contract_document_ids(search_method):
    calls = []
    point = SimpleNamespace(
        id="point-1",
        score=0.7,
        payload={"document_id": "a" * 32, "text": "contract clause"},
    )

    class SearchClient:
        def search(self, **kwargs):
            calls.append(kwargs)
            return [point]

    class QueryPointsClient:
        def query_points(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(points=[point])

    store = VectorStore.__new__(VectorStore)
    store.client = SearchClient() if search_method == "search" else QueryPointsClient()
    store.collection_name = "insurance_contracts"

    hits = store.search_by_vector(
        [0.1, 0.2],
        top_k=3,
        document_ids=["a" * 32, "b" * 32],
    )

    assert hits[0]["payload"]["document_id"] == "a" * 32
    query_filter = calls[0]["query_filter"]
    assert {
        condition.match.value
        for condition in query_filter.should
    } == {"a" * 32, "b" * 32}
    assert {condition.key for condition in query_filter.should} == {"document_id"}
    assert calls[0]["collection_name"] == "insurance_contracts"
    assert ("query_vector" in calls[0]) == (search_method == "search")
    assert ("query" in calls[0]) == (search_method == "query_points")


def test_search_by_vector_skips_empty_document_scope():
    class UnexpectedClient:
        def search(self, **_kwargs):
            raise AssertionError("An empty document scope must not query Qdrant")

    store = VectorStore.__new__(VectorStore)
    store.client = UnexpectedClient()
    store.collection_name = "insurance_contracts"

    assert store.search_by_vector([0.1], document_ids=[]) == []
