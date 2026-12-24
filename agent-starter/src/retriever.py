"""Retrieve relevant snippets from the configured Qdrant collections."""
import json
import logging
import os
import time
from typing import List, Optional

from .embeddings import embedding_dimension, get_embedding
from .structured_logging import content_fields, log_event
from .vector_store import VectorStore


class Retriever:
    def __init__(self, collection_name: Optional[str] = None):
        self.enabled = os.getenv("RAG_ENABLED", "true").strip().lower() not in {
            "0", "false", "no", "off"
        }
        if not self.enabled:
            self.vector_stores = []
            self.unavailable_collections = []
            self.unavailable_collection_errors = {}
            self.vs = None
            return

        configured = os.getenv("QDRANT_COLLECTIONS", "")
        insurance_collection = os.getenv(
            "INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts"
        ).strip()
        if collection_name:
            collection_names = [collection_name]
        elif configured.strip():
            collection_names = [name.strip() for name in configured.split(",") if name.strip()]
            if insurance_collection and insurance_collection not in collection_names:
                collection_names.append(insurance_collection)
        else:
            primary = os.getenv("QDRANT_COLLECTION", "agent_docs")
            collection_names = [primary]
            if insurance_collection and primary != insurance_collection:
                collection_names.append(insurance_collection)

        self.vector_stores = []
        self.unavailable_collections = []
        self.unavailable_collection_errors = {}
        for name in dict.fromkeys(collection_names):
            try:
                self.vector_stores.append(
                    VectorStore(collection_name=name, vector_size=embedding_dimension())
                )
            except Exception as exc:
                self.unavailable_collections.append(name)
                self.unavailable_collection_errors[name] = type(exc).__name__
                log_event(
                    logging.WARNING,
                    "agent.retriever.collection.unavailable",
                    collection=name,
                    error_type=type(exc).__name__,
                    **content_fields("error", str(exc)),
                )
        self.vs = self.vector_stores[0] if self.vector_stores else None

    def retrieve(self, query: str, top_k: int = 3) -> List[str]:
        """Return snippets with source metadata; empty when no matches exist."""
        started = time.perf_counter()
        query_fields = content_fields("query", query)
        log_event(
            logging.INFO,
            "agent.retriever.started",
            top_k=top_k,
            configured_collections=[
                getattr(store, "collection_name", "unavailable")
                for store in self.vector_stores
            ],
            unavailable_collections=self.unavailable_collections,
            unavailable_collection_errors=self.unavailable_collection_errors,
            filters="not_applied",
            **query_fields,
        )
        if not self.vector_stores:
            log_event(
                logging.WARNING,
                "agent.retriever.unavailable",
                status="unavailable",
                reason="rag_disabled" if not self.enabled else "no_available_collections",
                collection_names=self.unavailable_collections,
                collection_errors=self.unavailable_collection_errors,
                top_k=top_k,
                filters="not_applied",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **query_fields,
            )
            return []

        try:
            embedding = get_embedding(query)
        except Exception as exc:
            log_event(
                logging.ERROR,
                "agent.retriever.failed",
                status="failed",
                stage="embedding",
                error_type=type(exc).__name__,
                top_k=top_k,
                filters="not_applied",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **query_fields,
                **content_fields("error", str(exc)),
            )
            raise

        collection_hits = []
        successful_collections = 0
        failed_collections = []
        for vector_store in self.vector_stores:
            collection = getattr(vector_store, "collection_name", "unavailable")
            collection_started = time.perf_counter()
            log_event(
                logging.INFO,
                "agent.retriever.collection.started",
                collection=collection,
                top_k=top_k,
                filters="not_applied",
                **query_fields,
            )
            try:
                hits = vector_store.search_by_vector(embedding, top_k=top_k)
            except Exception as exc:
                failed_collections.append(collection)
                log_event(
                    logging.ERROR,
                    "agent.retriever.collection.failed",
                    collection=collection,
                    status="failed",
                    error_type=type(exc).__name__,
                    top_k=top_k,
                    filters="not_applied",
                    duration_ms=round((time.perf_counter() - collection_started) * 1000, 2),
                    **query_fields,
                    **content_fields("error", str(exc)),
                )
                continue
            successful_collections += 1
            collection_hits.extend((collection, hit) for hit in hits)
            log_event(
                logging.INFO,
                "agent.retriever.collection.completed",
                collection=collection,
                status="completed",
                candidate_count=len(hits),
                candidate_documents=[
                    {
                        "collection_rank": rank,
                        "document_id": (hit.get("payload") or {}).get(
                            "document_id"
                        ) or "unavailable",
                        "document_id_available": bool(
                            (hit.get("payload") or {}).get("document_id")
                        ),
                        "source": (hit.get("payload") or {}).get("source")
                        or (hit.get("payload") or {}).get("path")
                        or "unavailable",
                        "source_available": bool(
                            (hit.get("payload") or {}).get("source")
                            or (hit.get("payload") or {}).get("path")
                        ),
                        "score": hit.get("score"),
                        "score_available": hit.get("score") is not None,
                        **content_fields("point_id", hit.get("id")),
                    }
                    for rank, hit in enumerate(hits, start=1)
                ],
                top_k=top_k,
                filters="not_applied",
                duration_ms=round((time.perf_counter() - collection_started) * 1000, 2),
                **query_fields,
            )

        if successful_collections == 0:
            log_event(
                logging.ERROR,
                "agent.retriever.failed",
                status="failed",
                stage="collection_search",
                error_type="AllCollectionsFailed",
                failed_collections=failed_collections,
                top_k=top_k,
                filters="not_applied",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **query_fields,
                **content_fields("errors", failed_collections),
            )
            raise RuntimeError("All configured vector collection searches failed.")

        collection_hits.sort(
            key=lambda item: item[1].get("score")
            if item[1].get("score") is not None else -1,
            reverse=True,
        )
        results = []
        selected_documents = []
        for rank, (collection, hit) in enumerate(
            collection_hits[:max(1, top_k)], start=1
        ):
            payload = hit.get("payload") or {}
            text = payload.get("text") or json.dumps(payload, ensure_ascii=False)
            source_metadata = payload.get("source") or payload.get("path")
            source = source_metadata or hit.get("id")
            page_number = payload.get("page_number")
            if page_number is not None:
                source = f"{source}, 第 {page_number} 页"
            source = source or "unavailable"
            logged_source = (
                f"{source_metadata}, 第 {page_number} 页"
                if source_metadata and page_number is not None
                else source_metadata or "unavailable"
            )
            results.append(f"Source: {source}\n{text}")
            selected_documents.append({
                "rank": rank,
                "collection": collection,
                "document_id": payload.get("document_id") or "unavailable",
                "document_id_available": bool(payload.get("document_id")),
                "source": logged_source,
                "source_available": source_metadata is not None,
                "score": hit.get("score"),
                "score_available": hit.get("score") is not None,
                **content_fields("point_id", hit.get("id")),
                **content_fields("document", text),
            })
        log_event(
            logging.INFO,
            "agent.retriever.completed",
            status="partial" if failed_collections else "completed",
            failed_collections=failed_collections,
            unavailable_collections=self.unavailable_collections,
            unavailable_collection_errors=self.unavailable_collection_errors,
            candidate_count=len(collection_hits),
            returned_count=len(results),
            selected_documents=selected_documents,
            top_k=top_k,
            filters="not_applied",
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **query_fields,
        )
        return results
