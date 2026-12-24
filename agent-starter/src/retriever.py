"""Retrieve relevant snippets from the configured Qdrant collections."""
import logging
from .structured_logging import event
import os
import json
from typing import List, Optional

from .embeddings import embedding_dimension, get_embedding
from .vector_store import VectorStore

class Retriever:
    def __init__(self, collection_name: Optional[str] = None):
        self.insurance_collection_name = os.getenv(
            "INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts"
        ).strip()
        self.enabled = os.getenv("RAG_ENABLED", "true").strip().lower() not in {
            "0", "false", "no", "off"
        }
        if not self.enabled:
            self.vector_stores = []
            self.vs = None
            return

        configured = os.getenv("QDRANT_COLLECTIONS", "")
        insurance_collection = self.insurance_collection_name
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
        for name in dict.fromkeys(collection_names):
            try:
                self.vector_stores.append(
                    VectorStore(collection_name=name, vector_size=embedding_dimension())
                )
            except Exception as exc:
                event(
                    logging.WARNING,
                    "agent.retriever.collection.unavailable",
                    "Agent retriever collection is unavailable",
                    error_type=type(exc).__name__,
                )
        self.vs = self.vector_stores[0] if self.vector_stores else None

    def retrieve(
        self,
        query: str,
        top_k: int = 3,
        document_ids: Optional[List[str]] = None,
    ) -> List[str]:
        """Return snippets with source metadata; empty when no matches exist."""
        if document_ids is not None:
            document_ids = list(dict.fromkeys(
                str(document_id).strip()
                for document_id in document_ids
                if str(document_id).strip()
            ))
            if not document_ids:
                return []
            vector_stores = [
                store for store in self.vector_stores
                if getattr(store, "collection_name", None) == self.insurance_collection_name
            ]
        else:
            vector_stores = self.vector_stores
        if not vector_stores:
            return []

        embedding = get_embedding(query)
        hits = []
        for vector_store in vector_stores:
            try:
                if document_ids is None:
                    hits.extend(vector_store.search_by_vector(embedding, top_k=top_k))
                else:
                    hits.extend(vector_store.search_by_vector(
                        embedding,
                        top_k=top_k,
                        document_ids=document_ids,
                    ))
            except Exception as exc:
                event(
                    logging.WARNING,
                    "agent.retriever.search.failed",
                    "Agent retriever search failed",
                    error_type=type(exc).__name__,
                )

        hits.sort(key=lambda hit: hit.get("score") if hit.get("score") is not None else -1, reverse=True)
        results = []
        allowed_document_ids = set(document_ids or [])
        for hit in hits:
            payload = hit.get("payload") or {}
            document_id = str(payload.get("document_id") or "")
            if document_ids is not None and document_id not in allowed_document_ids:
                continue
            if len(results) >= max(1, top_k):
                break
            text = payload.get("text") or json.dumps(payload, ensure_ascii=False)
            source = payload.get("source") or payload.get("path") or hit.get("id")
            if document_ids is not None:
                source = f"{source} [document_id: {document_id}]"
            page_number = payload.get("page_number")
            if page_number is not None:
                source = f"{source}, 第 {page_number} 页"
            results.append(f"Source: {source}\n{text}")
        return results
