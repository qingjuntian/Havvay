"""
Index local text/markdown files into Qdrant via src.vector_store.VectorStore.

Usage:
    python scripts/index_docs.py --dir data/docs --batch-size 64
    python scripts/index_docs.py --dir data/docs --recreate

Behavior:
- Walks the directory for .txt and .md files
- Splits files into overlapping chunks (by characters)
- Uses the separately configured EMBEDDING_* provider settings
- Fails rather than creating fake vectors when the embedding provider is unavailable
- Upserts vectors and payloads into the configured Qdrant collection

Note: set QDRANT_HOST/PORT or QDRANT_URL environment variables to connect to Qdrant.
"""

import os
import sys
import argparse
import glob
from typing import Iterator

from dotenv import load_dotenv

load_dotenv()

from src.embeddings import embedding_dimension, get_embeddings
from src.vector_store import VectorStore


def chunk_text(text: str, chunk_size: int = 1000, overlap: int = 200) -> list[str]:
    """Simple character-based chunking with overlap."""
    if len(text) <= chunk_size:
        return [text]
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        chunk = text[start:end]
        chunks.append(chunk)
        if end == len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def iter_files(doc_dir: str) -> Iterator[str]:
    patterns = ["**/*.txt", "**/*.md"]
    for pat in patterns:
        for path in glob.glob(os.path.join(doc_dir, pat), recursive=True):
            yield path


def read_file(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except Exception:
        # try latin-1 as fallback
        with open(path, "r", encoding="latin-1") as fh:
            return fh.read()


def index_directory(doc_dir: str, batch_size: int = 64):
    if batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    collection_name = os.getenv("QDRANT_COLLECTION", "agent_docs")
    vs = VectorStore(collection_name=collection_name, vector_size=embedding_dimension())

    docs_indexed = 0

    for file_path in iter_files(doc_dir):
        text = read_file(file_path)
        chunks = chunk_text(text)
        for offset in range(0, len(chunks), batch_size):
            batch = chunks[offset:offset + batch_size]
            embeddings = get_embeddings(batch)
            ids = [f"{os.path.basename(file_path)}::{offset + index}" for index in range(len(batch))]
            payloads = [{"text": chunk, "source": file_path} for chunk in batch]
            vs.upsert(ids=ids, embeddings=embeddings, payloads=payloads)
            docs_indexed += len(batch)
            print(f"Upserted {len(batch)} chunks, total indexed: {docs_indexed}")

    print(f"Indexing complete. Total chunks indexed: {docs_indexed}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default="data/docs", help="Directory containing docs to index (default: data/docs)")
    parser.add_argument("--batch-size", type=int, default=64, help="Batch size for upserts")
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="Delete the target collection before indexing its documents",
    )
    args = parser.parse_args()

    if not os.path.isdir(args.dir):
        print(f"Docs directory not found: {args.dir}", file=sys.stderr)
        sys.exit(2)

    if args.recreate:
        collection_name = os.getenv("QDRANT_COLLECTION", "agent_docs")
        qdrant_url = os.getenv("QDRANT_URL")
        if not qdrant_url:
            host = os.getenv("QDRANT_HOST", "127.0.0.1")
            port = int(os.getenv("QDRANT_PORT", 6333))
            qdrant_url = f"http://{host}:{port}"
        try:
            import httpx

            response = httpx.delete(
                f"{qdrant_url.rstrip('/')}/collections/{collection_name}",
                timeout=10.0,
                trust_env=False,
            )
            if response.status_code not in (200, 404):
                response.raise_for_status()
            print(f"Recreated collection target: {collection_name}")
        except Exception as exc:
            print(f"Failed to recreate collection {collection_name}: {exc}", file=sys.stderr)
            sys.exit(1)

    index_directory(args.dir, batch_size=args.batch_size)


if __name__ == "__main__":
    main()
