"""Index insurance PDFs into a dedicated Qdrant collection via FF's local extractor."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Iterator, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from dotenv import load_dotenv

load_dotenv()

from src.embeddings import embedding_dimension, get_embeddings
from src.vector_store import VectorStore

MAX_PDF_BYTES = 20 * 1024 * 1024
MAX_CHUNK_CHARS = 900
CHUNK_OVERLAP_CHARS = 100
EMBEDDING_BATCH_SIZE = 32
KNOWLEDGE_BASE_ID = "family-insurance"


def iter_pdf_files(directory: Path) -> Iterator[Path]:
    yield from sorted(
        (path for path in directory.rglob("*") if path.is_file() and path.suffix.lower() == ".pdf"),
        key=lambda path: path.as_posix().casefold(),
    )


def redact_sensitive_values(text: str) -> str:
    text = re.sub(r"(?<!\d)(?:\d{17}[\dXx]|\d{15})(?!\d)", "[证件号码已隐去]", text)
    return re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[手机号已隐去]", text)


def split_long_text(text: str, max_chars: int, overlap: int) -> list[str]:
    if max_chars < 1 or overlap < 0 or overlap >= max_chars:
        raise ValueError("max_chars must be positive and overlap must be smaller than max_chars")
    if len(text) <= max_chars:
        return [text] if text else []

    chunks = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            boundary = max(text.rfind(mark, start, end) for mark in "。！？；\n")
            if boundary > start + max_chars // 2:
                end = boundary + 1
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return [chunk for chunk in chunks if chunk]


def chunk_pages(
    pages: Sequence[str],
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[dict[str, object]]:
    chunks = []
    for page_number, page_text in enumerate(pages, start=1):
        safe_text = redact_sensitive_values(str(page_text))
        lines = [line.strip() for line in safe_text.splitlines() if line.strip()]
        if not lines:
            continue
        heading = lines[0][:100]
        text = "\n".join(lines)
        for chunk_number, content in enumerate(split_long_text(text, max_chars, overlap), start=1):
            chunks.append({
                "page_number": page_number,
                "chunk_number": chunk_number,
                "heading": heading,
                "text": content,
            })
    return chunks


def index_policy_pages(
    policy_id: str,
    filename: str,
    pages: Sequence[str],
    vector_store: VectorStore,
    batch_size: int = EMBEDDING_BATCH_SIZE,
) -> dict[str, object]:
    policy_id = str(policy_id).strip()
    filename = Path(str(filename)).name
    if not policy_id or len(policy_id) > 120:
        raise ValueError("Invalid policy ID.")
    if not filename or filename in {".", ".."} or len(filename) > 255:
        raise ValueError("Invalid policy document filename.")
    if batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    normalized_pages = [str(page or "") for page in pages]
    if len(normalized_pages) > 1000 or sum(map(len, normalized_pages)) > 2_000_000:
        raise ValueError("Policy document text exceeds the indexing limit.")
    chunks = chunk_pages(normalized_pages)
    if not chunks:
        raise ValueError("No searchable text found in policy document.")

    content = json.dumps(normalized_pages, ensure_ascii=False, separators=(",", ":"))
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    embeddings = []
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset:offset + batch_size]
        embeddings.extend(get_embeddings([str(chunk["text"]) for chunk in batch]))

    source = f"policy:{policy_id}"
    ids = [
        f"{source}:{content_hash}:{chunk['page_number']}:{chunk['chunk_number']}"
        for chunk in chunks
    ]
    payloads = [
        {
            **chunk,
            "source": filename,
            "filename": filename,
            "policy_id": policy_id,
            "content_hash": content_hash,
            "knowledge_base_id": KNOWLEDGE_BASE_ID,
            "source_type": "insurance_contract",
            "embedding_model": os.getenv("EMBEDDING_MODEL", "text-embedding-3-small"),
        }
        for chunk in chunks
    ]
    vector_store.upsert(ids=ids, embeddings=embeddings, payloads=payloads)
    vector_store.delete_by_metadata(
        "policy_id",
        policy_id,
        exclude_field="content_hash",
        exclude_value=content_hash,
    )
    return {"policy_id": policy_id, "content_hash": content_hash, "chunk_count": len(chunks)}


def delete_policy_document(policy_id: str, vector_store: VectorStore) -> None:
    policy_id = str(policy_id).strip()
    if not policy_id or len(policy_id) > 120:
        raise ValueError("Invalid policy ID.")
    vector_store.delete_by_metadata("policy_id", policy_id)


def extract_pdf_pages(
    pdf_data: bytes, ff_base_url: str, agent_token: str = ""
) -> list[str]:
    endpoint = (
        f"{ff_base_url.rstrip('/')}/api/internal/extract-pdf"
        if agent_token
        else f"{ff_base_url.rstrip('/')}/extract-pdf"
    )
    headers = {"Content-Type": "application/pdf"}
    if agent_token:
        headers["Authorization"] = f"Bearer {agent_token}"
    request = Request(
        endpoint,
        data=pdf_data,
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(request, timeout=180) as response:
            result = json.load(response)
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"FF PDF extraction failed with HTTP {exc.code}: {detail}") from exc
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot reach FF PDF extractor: {exc}") from exc

    pages = result.get("pages")
    if not isinstance(pages, list):
        raise RuntimeError("FF PDF extractor response does not contain page text.")
    return [str(page or "") for page in pages]


def index_contract_pages(
    document_id: str,
    filename: str,
    pages: Sequence[str],
    vector_store: VectorStore,
    batch_size: int = EMBEDDING_BATCH_SIZE,
    *,
    metadata: dict[str, object] | None = None,
    source_service: str = "baoview",
    source_hash: str = "",
) -> dict[str, object]:
    document_id = str(document_id).strip()
    filename = Path(str(filename)).name
    if not document_id or len(document_id) > 120:
        raise ValueError("Invalid contract document ID.")
    if not filename or filename in {".", ".."} or len(filename) > 255:
        raise ValueError("Invalid contract document filename.")
    if batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if not source_service.strip() or len(source_service) > 80:
        raise ValueError("Invalid contract document source service.")
    if metadata is not None and len(json.dumps(metadata, ensure_ascii=False)) > 65_536:
        raise ValueError("Contract document metadata exceeds the indexing limit.")

    normalized_pages = [str(page or "") for page in pages]
    if len(normalized_pages) > 1000 or sum(map(len, normalized_pages)) > 2_000_000:
        raise ValueError("Contract document text exceeds the indexing limit.")
    chunks = chunk_pages(normalized_pages)
    if not chunks:
        raise ValueError("No searchable text found in contract document.")

    content = json.dumps(normalized_pages, ensure_ascii=False, separators=(",", ":"))
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    embeddings = []
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset:offset + batch_size]
        embeddings.extend(get_embeddings([str(chunk["text"]) for chunk in batch]))

    source = f"contract:{document_id}"
    ids = [
        f"{source}:{content_hash}:{chunk['page_number']}:{chunk['chunk_number']}"
        for chunk in chunks
    ]
    payloads = [
        {
            **chunk,
            "source": filename,
            "filename": filename,
            "document_id": document_id,
            "content_hash": content_hash,
            "source_hash": source_hash,
            "source_service": source_service,
            "metadata": metadata or {},
            "knowledge_base_id": KNOWLEDGE_BASE_ID,
            "source_type": "insurance_contract",
            "embedding_model": os.getenv("EMBEDDING_MODEL", "text-embedding-3-small"),
        }
        for chunk in chunks
    ]
    vector_store.upsert(ids=ids, embeddings=embeddings, payloads=payloads)
    vector_store.delete_by_metadata(
        "document_id",
        document_id,
        exclude_field="content_hash",
        exclude_value=content_hash,
    )
    return {
        "document_id": document_id,
        "content_hash": content_hash,
        "chunk_count": len(chunks),
        "collection": getattr(vector_store, "collection_name", ""),
        "source_hash": source_hash,
    }


def index_document(
    pdf_path: Path,
    root: Path,
    vector_store: VectorStore,
    ff_base_url: str,
    batch_size: int = EMBEDDING_BATCH_SIZE,
) -> int:
    pdf_data = pdf_path.read_bytes()
    if not pdf_data or len(pdf_data) > MAX_PDF_BYTES:
        raise ValueError(f"PDF is empty or exceeds {MAX_PDF_BYTES // (1024 * 1024)} MB: {pdf_path}")
    if not pdf_data.startswith(b"%PDF-"):
        raise ValueError(f"File is not a valid PDF: {pdf_path}")
    if batch_size < 1:
        raise ValueError("batch_size must be a positive integer")

    source = pdf_path.relative_to(root).as_posix()
    content_hash = hashlib.sha256(pdf_data).hexdigest()
    pages = extract_pdf_pages(pdf_data, ff_base_url, os.getenv("FF_AGENT_TOKEN", ""))
    chunks = chunk_pages(pages)
    if not chunks:
        raise ValueError(f"No searchable text found in PDF: {pdf_path}")

    embeddings = []
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset:offset + batch_size]
        embeddings.extend(get_embeddings([str(chunk["text"]) for chunk in batch]))

    ids = [
        f"{source}:{content_hash}:{chunk['page_number']}:{chunk['chunk_number']}"
        for chunk in chunks
    ]
    payloads = [
        {
            **chunk,
            "source": source,
            "filename": pdf_path.name,
            "content_hash": content_hash,
            "knowledge_base_id": KNOWLEDGE_BASE_ID,
            "source_type": "insurance_contract",
            "embedding_model": os.getenv("EMBEDDING_MODEL", "text-embedding-3-small"),
        }
        for chunk in chunks
    ]
    vector_store.upsert(ids=ids, embeddings=embeddings, payloads=payloads)
    vector_store.delete_by_metadata(
        "source",
        source,
        exclude_field="content_hash",
        exclude_value=content_hash,
    )
    return len(chunks)


def index_directory(
    directory: Path,
    ff_base_url: str,
    collection_name: str = "insurance_contracts",
    batch_size: int = EMBEDDING_BATCH_SIZE,
) -> int:
    if not directory.is_dir():
        raise ValueError(f"PDF directory not found: {directory}")
    pdf_files = list(iter_pdf_files(directory))
    if not pdf_files:
        raise ValueError(f"No PDF files found under: {directory}")

    vector_store = VectorStore(
        collection_name=collection_name,
        vector_size=embedding_dimension(),
    )
    total_chunks = 0
    for pdf_path in pdf_files:
        chunk_count = index_document(pdf_path, directory, vector_store, ff_base_url, batch_size)
        total_chunks += chunk_count
        print(f"Indexed {pdf_path.name}: {chunk_count} chunks")
    print(f"Indexing complete: {len(pdf_files)} PDFs, {total_chunks} chunks in {collection_name}")
    return total_chunks


def main() -> None:
    parser = argparse.ArgumentParser(description="Index insurance contract PDFs into Qdrant.")
    parser.add_argument("--dir", type=Path, default=Path("../ff/data"), help="Directory containing PDF files")
    parser.add_argument(
        "--ff-url",
        default=os.getenv("FF_BASE_URL", "http://127.0.0.1:8765"),
        help="Base URL for FF's local PDFKit/Vision extractor",
    )
    parser.add_argument(
        "--collection",
        default=os.getenv("INSURANCE_CONTRACTS_COLLECTION", "insurance_contracts"),
        help="Dedicated Qdrant collection name",
    )
    parser.add_argument("--batch-size", type=int, default=EMBEDDING_BATCH_SIZE)
    args = parser.parse_args()
    try:
        index_directory(args.dir, args.ff_url, args.collection, args.batch_size)
    except Exception as exc:
        print(f"PDF indexing failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()