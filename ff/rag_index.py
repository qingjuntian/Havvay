"""Local SQLite-backed vector index for insurance contract text."""

import hashlib
import math
import re
import sqlite3
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence


VECTOR_SIZE = 1024
MAX_CHUNK_CHARS = 900
CHUNK_OVERLAP_CHARS = 100


def initialize_index(database_path: Path) -> None:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                filename TEXT PRIMARY KEY,
                content_hash TEXT NOT NULL,
                page_count INTEGER NOT NULL,
                chunk_count INTEGER NOT NULL,
                indexed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chunks (
                id INTEGER PRIMARY KEY,
                filename TEXT NOT NULL REFERENCES documents(filename) ON DELETE CASCADE,
                page_number INTEGER NOT NULL,
                chunk_number INTEGER NOT NULL,
                heading TEXT NOT NULL,
                content TEXT NOT NULL,
                vector BLOB NOT NULL,
                UNIQUE(filename, page_number, chunk_number)
            );
            CREATE INDEX IF NOT EXISTS chunks_filename_page
                ON chunks(filename, page_number);
            """
        )


def _terms(text: str) -> Iterable[tuple[str, float]]:
    for token in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.casefold()):
        if re.fullmatch(r"[\u3400-\u9fff]+", token):
            for index in range(len(token)):
                yield token[index:index + 1], 0.3
            for size, weight in ((2, 1.0), (3, 0.65)):
                for index in range(max(0, len(token) - size + 1)):
                    yield token[index:index + size], weight
        else:
            yield token, 1.0


def vectorize(text: str) -> bytes:
    values = [0.0] * VECTOR_SIZE
    for term, weight in _terms(text):
        digest = hashlib.blake2b(term.encode("utf-8"), digest_size=8).digest()
        number = int.from_bytes(digest, "little")
        bucket = number % VECTOR_SIZE
        sign = -1.0 if number & (1 << 63) else 1.0
        values[bucket] += sign * weight
    norm = math.sqrt(sum(value * value for value in values))
    if norm:
        values = [value / norm for value in values]
    return struct.pack("<" + "f" * VECTOR_SIZE, *values)


def _split_long_text(text: str, max_chars: int, overlap: int) -> list[str]:
    if len(text) <= max_chars:
        return [text] if text else []
    pieces = []
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        if end < len(text):
            boundary = max(text.rfind(mark, start, end) for mark in "。！？；\n")
            if boundary > start + max_chars // 2:
                end = boundary + 1
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(start + 1, end - overlap)
    return [piece for piece in pieces if piece]


def _redact_sensitive_values(text: str) -> str:
    text = re.sub(r"(?<!\d)(?:\d{17}[\dXx]|\d{15})(?!\d)", "[证件号码已隐去]", text)
    return re.sub(r"(?<!\d)1[3-9]\d{9}(?!\d)", "[手机号已隐去]", text)


def chunk_pages(
    pages: Sequence[str],
    max_chars: int = MAX_CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[dict[str, object]]:
    chunks = []
    for page_number, page_text in enumerate(pages, start=1):
        safe_page_text = _redact_sensitive_values(page_text)
        lines = [line.strip() for line in safe_page_text.splitlines() if line.strip()]
        if not lines:
            continue
        heading = lines[0][:100]
        text = "\n".join(lines)
        for chunk_number, content in enumerate(_split_long_text(text, max_chars, overlap), start=1):
            chunks.append({
                "page_number": page_number,
                "chunk_number": chunk_number,
                "heading": heading,
                "content": content,
                "vector": vectorize(content),
            })
    return chunks


def upsert_document(
    database_path: Path,
    filename: str,
    content_hash: str,
    pages: Sequence[str],
) -> int:
    initialize_index(database_path)
    chunks = chunk_pages(pages)
    indexed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DELETE FROM documents WHERE filename = ?", (filename,))
        connection.execute(
            "INSERT INTO documents(filename, content_hash, page_count, chunk_count, indexed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (filename, content_hash, len(pages), len(chunks), indexed_at),
        )
        connection.executemany(
            "INSERT INTO chunks(filename, page_number, chunk_number, heading, content, vector) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    filename,
                    chunk["page_number"],
                    chunk["chunk_number"],
                    chunk["heading"],
                    chunk["content"],
                    chunk["vector"],
                )
                for chunk in chunks
            ],
        )
    return len(chunks)


def list_documents(database_path: Path) -> list[dict[str, object]]:
    if not database_path.exists():
        return []
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(
            "SELECT filename, content_hash, page_count, chunk_count, indexed_at "
            "FROM documents ORDER BY filename COLLATE NOCASE"
        ).fetchall()
    return [
        {
            "filename": row[0],
            "content_hash": row[1],
            "page_count": row[2],
            "chunk_count": row[3],
            "indexed_at": row[4],
        }
        for row in rows
    ]


def search_index(
    database_path: Path,
    query: str,
    filename: str | None = None,
    limit: int = 8,
) -> list[dict[str, object]]:
    query_vector = vectorize(query)
    query_values = struct.unpack("<" + "f" * VECTOR_SIZE, query_vector)
    if not any(query_values):
        return []
    if not database_path.exists():
        return []
    sql = "SELECT filename, page_number, heading, content, vector FROM chunks"
    parameters: tuple[object, ...] = ()
    if filename:
        sql += " WHERE filename = ?"
        parameters = (filename,)
    with sqlite3.connect(database_path) as connection:
        rows = connection.execute(sql, parameters).fetchall()
    results = []
    for document_name, page_number, heading, content, vector in rows:
        values = struct.unpack("<" + "f" * VECTOR_SIZE, vector)
        score = sum(left * right for left, right in zip(query_values, values))
        if score > 0:
            results.append({
                "filename": document_name,
                "page_number": page_number,
                "heading": heading,
                "content": content,
                "score": round(score, 4),
            })
    results.sort(key=lambda result: result["score"], reverse=True)
    return results[:max(1, min(int(limit), 20))]