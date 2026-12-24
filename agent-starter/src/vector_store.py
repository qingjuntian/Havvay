"""
Minimal VectorStore wrapper for Qdrant.
- Upsert documents with precomputed embeddings
- Search by embedding

This is intentionally small and defensive: if Qdrant is not reachable, it raises clear errors and the retriever falls back to the sample docs.
"""
import os
from typing import List, Dict, Optional

import numpy as np

try:
    from qdrant_client import QdrantClient
    from qdrant_client.http import models as rest
except Exception:  # pragma: no cover - dependency/runtime
    QdrantClient = None
    rest = None


class VectorStore:
    def __init__(self, collection_name: str = "agent_docs", vector_size: Optional[int] = None):
        if QdrantClient is None:
            raise RuntimeError("qdrant-client is not installed in the environment")
        self.vector_size = vector_size or int(
            os.getenv("EMBEDDING_DIMENSION", os.getenv("EMBEDDING_DIMENSIONS", "1536"))
        )
        if self.vector_size < 1:
            raise ValueError("vector_size must be a positive integer")

        qdrant_url = os.getenv("QDRANT_URL")
        if qdrant_url:
            # expect form http(s)://host:port
            # qdrant-client accepts host/port or url depending on version; fall back to simple ctor
            client_args = {"url": qdrant_url}
        else:
            # Use the numeric loopback address to avoid local DNS/proxy issues.
            client_args = {"host": os.getenv("QDRANT_HOST", "127.0.0.1"), "port": int(os.getenv("QDRANT_PORT", 6333))}

        # Create QdrantClient while disabling httpx trust_env to avoid system proxy interference when possible
        try:
            self.client = QdrantClient(**{**client_args, "check_compatibility": False, "httpx_client_params": {"trust_env": False}})
        except TypeError:
            # older qdrant-client versions may not accept httpx_client_params
            self.client = QdrantClient(**{**client_args, "check_compatibility": False})
        self.collection_name = collection_name

        # create collection if not exists
        try:
            existing = []
            try:
                # Some qdrant server responses can be transiently unavailable; retry a few times
                cols = None
                for attempt in range(3):
                    try:
                        cols = self.client.get_collections()
                        break
                    except Exception as exec:
                        import time
                        time.sleep(0.5 * (attempt + 1))
                existing = [c.name for c in getattr(cols, "collections", [])] if cols is not None else []
            except Exception as exec:
                existing = []

            if collection_name not in existing:
                # Prefer client APIs when available. Some qdrant-client versions accept
                # `vectors_config` rather than the older `vector_size` / `distance` kwargs.
                try:
                    if hasattr(self.client, "recreate_collection"):
                        try:
                            self.client.recreate_collection(
                                collection_name=collection_name,
                                vectors_config=rest.VectorParams(size=self.vector_size, distance=rest.Distance.COSINE),
                            )
                        except TypeError:
                            self.client.recreate_collection(
                                collection_name=collection_name,
                                vector_size=self.vector_size,
                                distance=rest.Distance.COSINE,
                            )
                    else:
                            self.client.create_collection(collection_name=collection_name, vectors_config=rest.VectorParams(size=self.vector_size, distance=rest.Distance.COSINE))
                except Exception as exc:
                    # Some client-server combinations may cause httpx/httpcore RemoteProtocolError.
                    # Fall back to a plain HTTP PUT to /collections/{name} and use a consistent loopback host.
                    try:
                        import httpx
                        qdrant_url = os.getenv("QDRANT_URL")
                        if not qdrant_url:
                            host = os.getenv("QDRANT_HOST", "127.0.0.1")
                            port = int(os.getenv("QDRANT_PORT", 6333))
                            qdrant_url = f"http://{host}:{port}"
                        url = f"{qdrant_url.rstrip('/')}/collections/{collection_name}"
                        payload = {"vectors": {"size": self.vector_size, "distance": "Cosine"}}
                        r = httpx.put(url, json=payload, timeout=10.0, trust_env=False)
                        if r.status_code not in (200, 201):
                            raise RuntimeError(f"HTTP create collection failed: {r.status_code} {r.text}")
                    except Exception as exc:  # pragma: no cover
                        raise RuntimeError(f"Failed to create or access qdrant collection: {exc}") from exc
        except Exception as exc:
            raise RuntimeError(f"Failed to create or access qdrant collection: {exc}") from exc

    def upsert(self, ids: List[str], embeddings: List[List[float]], metadatas: Optional[List[Dict]] = None, payloads: Optional[List[Dict]] = None):
        # embeddings: list of lists (floats)
        if len(ids) != len(embeddings):
            raise ValueError("ids and embeddings length mismatch")
        payloads = payloads or [{} for _ in ids]
        try:
            # Qdrant requires point IDs to be unsigned integers or UUID strings.
            # Convert any non-integer-like id to a stable UUID using uuid5.
            import uuid

            converted_ids = []
            for orig_id in ids:
                # If it's an int string, keep as int
                try:
                    int_id = int(orig_id)
                    if int_id >= 0:
                        converted_ids.append(int_id)
                        continue
                except Exception:
                    pass
                # If it's a valid UUID, keep the string
                try:
                    uuid_obj = uuid.UUID(str(orig_id))
                    converted_ids.append(str(uuid_obj))
                    continue
                except Exception:
                    pass
                # Otherwise, create a stable UUID5 from the string
                uuid_obj = uuid.uuid5(uuid.NAMESPACE_URL, str(orig_id))
                converted_ids.append(str(uuid_obj))

            points = [rest.PointStruct(id=i, vector=list(vec), payload=payload or {}) for i, vec, payload in zip(converted_ids, embeddings, payloads)]
            self.client.upsert(collection_name=self.collection_name, points=points)
        except Exception as exc:
            raise RuntimeError(f"Qdrant upsert failed: {exc}") from exc

    def delete_by_metadata(
        self,
        field: str,
        value: str,
        exclude_field: Optional[str] = None,
        exclude_value: Optional[str] = None,
    ) -> None:
        """Delete points matching metadata, optionally excluding a current version."""
        must = [rest.FieldCondition(key=field, match=rest.MatchValue(value=value))]
        must_not = []
        if exclude_field is not None and exclude_value is not None:
            must_not.append(
                rest.FieldCondition(
                    key=exclude_field,
                    match=rest.MatchValue(value=exclude_value),
                )
            )
        selector = rest.FilterSelector(
            filter=rest.Filter(must=must, must_not=must_not or None)
        )
        try:
            self.client.delete(collection_name=self.collection_name, points_selector=selector)
        except Exception as exc:
            raise RuntimeError(f"Qdrant delete failed: {exc}") from exc

    def search_by_vector(
        self,
        embedding: List[float],
        top_k: int = 3,
        *,
        document_ids: Optional[List[str]] = None,
    ) -> List[Dict]:
        query_filter = None
        if document_ids is not None:
            normalized_ids = list(dict.fromkeys(
                str(document_id).strip()
                for document_id in document_ids
                if str(document_id).strip()
            ))
            if not normalized_ids:
                return []
            query_filter = rest.Filter(should=[
                rest.FieldCondition(
                    key="document_id",
                    match=rest.MatchValue(value=document_id),
                )
                for document_id in normalized_ids
            ])
        try:
            if hasattr(self.client, "search"):
                search_args = {
                    "collection_name": self.collection_name,
                    "query_vector": embedding,
                    "limit": top_k,
                }
                if query_filter is not None:
                    search_args["query_filter"] = query_filter
                hits = self.client.search(**search_args)
            else:
                query_args = {
                    "collection_name": self.collection_name,
                    "query": embedding,
                    "limit": top_k,
                    "with_payload": True,
                }
                if query_filter is not None:
                    query_args["query_filter"] = query_filter
                response = self.client.query_points(**query_args)
                hits = response.points
        except Exception as exc:
            # qdrant-client 1.19 uses /points/query, which older servers do not expose.
            try:
                import httpx

                qdrant_url = os.getenv("QDRANT_URL")
                if not qdrant_url:
                    host = os.getenv("QDRANT_HOST", "127.0.0.1")
                    port = int(os.getenv("QDRANT_PORT", 6333))
                    qdrant_url = f"http://{host}:{port}"
                payload = {"vector": embedding, "limit": top_k, "with_payload": True}
                if document_ids is not None:
                    payload["filter"] = {
                        "should": [
                            {
                                "key": "document_id",
                                "match": {"value": document_id},
                            }
                            for document_id in normalized_ids
                        ]
                    }
                response = httpx.post(
                    f"{qdrant_url.rstrip('/')}/collections/{self.collection_name}/points/search",
                    json=payload,
                    timeout=10.0,
                    trust_env=False,
                )
                response.raise_for_status()
                hits = [type("Hit", (), item) for item in response.json()["result"]]
            except Exception as fallback_exc:
                raise RuntimeError(f"Qdrant search failed: {exc}") from fallback_exc
        # hits are PointStruct objects or compatible response objects.
        return [
            {
                "id": str(h.id),
                "score": float(h.score) if hasattr(h, "score") else None,
                "payload": getattr(h, "payload", {})
                if not isinstance(h, dict)
                else h.get("payload", {}),
            }
            for h in hits
        ]
