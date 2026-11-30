"""Shared, explicitly configured embedding client for indexing and retrieval."""

import os
from typing import List

from openai import OpenAI


def embedding_dimension() -> int:
    try:
        dimension = int(
            os.getenv("EMBEDDING_DIMENSION", os.getenv("EMBEDDING_DIMENSIONS", "1536"))
        )
    except ValueError as exc:
        raise RuntimeError("EMBEDDING_DIMENSION must be a positive integer.") from exc
    if dimension < 1:
        raise RuntimeError("EMBEDDING_DIMENSION must be a positive integer.")
    return dimension


def get_embedding(text: str) -> List[float]:
    """Return a real provider embedding; never substitute a pseudo-vector."""
    return get_embeddings([text])[0]


def get_embeddings(texts: List[str]) -> List[List[float]]:
    """Embed a batch of non-empty texts using the configured provider."""
    if not texts:
        return []
    if any(not text.strip() for text in texts):
        raise ValueError("Embedding inputs cannot be empty.")

    api_key = os.getenv("EMBEDDING_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Set EMBEDDING_API_KEY to enable document embeddings.")

    client_options = {"api_key": api_key}
    provider = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()
    base_url = os.getenv(
        "EMBEDDING_API_BASE", os.getenv("EMBEDDING_BASE_URL", "")
    ).strip()
    if not base_url and provider == "siliconflow":
        base_url = "https://api.siliconflow.cn/v1"
    if base_url:
        client_options["base_url"] = base_url

    model = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small").strip()
    if not model:
        raise RuntimeError("EMBEDDING_MODEL cannot be empty.")

    response = OpenAI(**client_options).embeddings.create(model=model, input=texts)
    data = list(response.data)
    if len(data) != len(texts):
        raise RuntimeError(
            f"Embedding provider returned {len(data)} vectors for {len(texts)} inputs."
        )
    if all(getattr(item, "index", None) is not None for item in data):
        data.sort(key=lambda item: item.index)

    expected_dimension = embedding_dimension()
    vectors = []
    for item in data:
        vector = [float(value) for value in item.embedding]
        if len(vector) != expected_dimension:
            raise RuntimeError(
                f"Embedding model returned {len(vector)} values; "
                f"EMBEDDING_DIMENSION is {expected_dimension}."
            )
        vectors.append(vector)
    return vectors