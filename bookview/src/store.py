"""SQLite persistence for a household book catalog and reading footprints."""

import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


SCHEMA_VERSION = 1
DEFAULT_CATEGORIES = ["历史", "心理学", "小说", "经济学", "散文", "自传", "工具", "百科", "科普"]
COVER_MEDIA_TYPES = {
    ".gif": "image/gif",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


class BookNotFoundError(KeyError):
    pass


class DuplicateBookError(ValueError):
    pass


def _connect(database_path: Path) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def _database(database_path: Path) -> Iterator[sqlite3.Connection]:
    connection = _connect(database_path)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_store(database_path: Path) -> None:
    connection = _connect(database_path)
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version not in (0, SCHEMA_VERSION):
            raise RuntimeError(
                f"Bookview database schema {version} is incompatible with "
                f"schema {SCHEMA_VERSION}; configure a new database file."
            )
        if version == 0:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if tables:
                raise RuntimeError(
                    "The configured Bookview database is not empty. "
                    "Configure a new database file for the simplified catalog."
                )
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL,
                categories TEXT NOT NULL,
                description TEXT NOT NULL,
                douban_url TEXT NOT NULL,
                cover_image_url TEXT NOT NULL DEFAULT '',
                cover_image_file TEXT NOT NULL DEFAULT '',
                dedupe_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX IF NOT EXISTS books_title ON books(title COLLATE NOCASE);
            CREATE TABLE IF NOT EXISTS catalog_categories (
                name TEXT PRIMARY KEY CHECK (length(trim(name)) BETWEEN 1 AND 60)
            );
            CREATE TABLE IF NOT EXISTS reading_footprints (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                member_name TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (
                    event_type IN ('purchase', 'started', 'reflection')
                ),
                occurred_on TEXT NOT NULL,
                purchase_mood TEXT NOT NULL DEFAULT '',
                problem_to_solve TEXT NOT NULL DEFAULT '',
                reflection TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX IF NOT EXISTS reading_footprints_book
                ON reading_footprints(book_id, occurred_on DESC, created_at DESC);
            """
        )
        for category in DEFAULT_CATEGORIES:
            connection.execute(
                "INSERT OR IGNORE INTO catalog_categories (name) VALUES (?)",
                (category,),
            )
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _normalize_authors(values: list[str] | None) -> list[str]:
    authors = []
    seen = set()
    for value in values or []:
        name = " ".join(unicodedata.normalize("NFKC", str(value)).split())
        key = name.casefold()
        if name and key not in seen:
            authors.append(name)
            seen.add(key)
    return authors


def book_dedupe_key(title: str, authors: list[str] | None) -> str:
    parts = [_normalize_text(title)]
    parts.extend(sorted(_normalize_text(name) for name in _normalize_authors(authors)))
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _book(row: sqlite3.Row) -> dict:
    result = dict(row)
    result.pop("dedupe_key", None)
    result.pop("cover_image_file", None)
    result["authors"] = json.loads(result["authors"])
    result["categories"] = json.loads(result["categories"])
    return result


def create_book(database_path: Path, value: dict) -> dict:
    title = value["title"].strip()
    authors = _normalize_authors(value.get("authors"))
    categories = list(dict.fromkeys(value.get("categories", [])))
    book_id = f"book-{uuid.uuid4().hex}"
    key = book_dedupe_key(title, authors)
    try:
        with _database(database_path) as connection:
            connection.execute(
                """INSERT INTO books (
                       id, title, authors, categories, description, douban_url,
                       dedupe_key
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    book_id,
                    title,
                    json.dumps(authors, ensure_ascii=False),
                    json.dumps(categories, ensure_ascii=False),
                    value.get("description", "").strip(),
                    value.get("douban_url", ""),
                    key,
                ),
            )
            row = connection.execute(
                "SELECT * FROM books WHERE id = ?", (book_id,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        if "books.dedupe_key" in str(exc):
            raise DuplicateBookError(title) from exc
        raise
    return _book(row)


def find_duplicate_book(
    database_path: Path, title: str, authors: list[str] | None
) -> dict | None:
    key = book_dedupe_key(title, authors)
    with _database(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM books WHERE dedupe_key = ?", (key,)
        ).fetchone()
    return _book(row) if row is not None else None


def get_book(database_path: Path, book_id: str) -> dict:
    with _database(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM books WHERE id = ?", (book_id,)
        ).fetchone()
    if row is None:
        raise BookNotFoundError(book_id)
    return _book(row)


def update_book(database_path: Path, book_id: str, values: dict) -> dict:
    current = get_book(database_path, book_id)
    title = values.get("title", current["title"])
    authors_value = values.get("authors")
    categories_value = values.get("categories")
    description_value = values.get("description")
    douban_url_value = values.get("douban_url")
    authors = _normalize_authors(
        current["authors"] if authors_value is None else authors_value
    )
    categories = current["categories"] if categories_value is None else categories_value
    description = (
        current["description"] if description_value is None else description_value
    )
    douban_url = current["douban_url"] if douban_url_value is None else douban_url_value
    key = book_dedupe_key(title, authors)
    try:
        with _database(database_path) as connection:
            cursor = connection.execute(
                """UPDATE books SET
                       title = ?, authors = ?, categories = ?, description = ?,
                       douban_url = ?, dedupe_key = ?
                   WHERE id = ?""",
                (
                    title,
                    json.dumps(authors, ensure_ascii=False),
                    json.dumps(categories, ensure_ascii=False),
                    description,
                    douban_url,
                    key,
                    book_id,
                ),
            )
            if cursor.rowcount == 0:
                raise BookNotFoundError(book_id)
            row = connection.execute(
                "SELECT * FROM books WHERE id = ?", (book_id,)
            ).fetchone()
    except sqlite3.IntegrityError as exc:
        if "books.dedupe_key" in str(exc):
            raise DuplicateBookError(title) from exc
        raise
    return _book(row)


def list_books(
    database_path: Path,
    query: str = "",
    category: str | None = None,
    limit: int = 50,
    offset: int = 0,
    include_readers: bool = False,
) -> list[dict]:
    pattern = f"%{query.strip()}%"
    category_pattern = f'%"{category}"%'
    with _database(database_path) as connection:
        rows = connection.execute(
            """SELECT * FROM books
               WHERE (? = '' OR title LIKE ? COLLATE NOCASE
                      OR description LIKE ? COLLATE NOCASE
                      OR authors LIKE ? COLLATE NOCASE)
                 AND (? IS NULL OR categories LIKE ? COLLATE NOCASE)
               ORDER BY title COLLATE NOCASE, id
               LIMIT ? OFFSET ?""",
            (
                query.strip(),
                pattern,
                pattern,
                pattern,
                category,
                category_pattern,
                limit,
                offset,
            ),
        ).fetchall()
        books = [_book(row) for row in rows]
        if include_readers and books:
            placeholders = ",".join("?" for _ in books)
            reader_rows = connection.execute(
                f"""SELECT book_id, member_id, member_name
                    FROM reading_footprints
                    WHERE book_id IN ({placeholders})
                      AND event_type IN ('started', 'reflection')
                    ORDER BY occurred_on DESC, created_at DESC, id""",
                tuple(book["id"] for book in books),
            ).fetchall()
            readers_by_book: dict[str, dict[str, str]] = {}
            for reader in reader_rows:
                readers_by_book.setdefault(reader["book_id"], {}).setdefault(
                    reader["member_id"], reader["member_name"]
                )
            for book in books:
                book["read_by"] = list(readers_by_book.get(book["id"], {}).values())
    return books


def list_categories(database_path: Path) -> list[str]:
    categories = list(DEFAULT_CATEGORIES)
    with _database(database_path) as connection:
        for row in connection.execute(
            "SELECT name FROM catalog_categories ORDER BY name COLLATE NOCASE"
        ):
            if row["name"] not in categories:
                categories.append(row["name"])
        for row in connection.execute("SELECT categories FROM books"):
            for category in json.loads(row["categories"]):
                if category not in categories:
                    categories.append(category)
    return categories


def add_category(database_path: Path, name: str) -> list[str]:
    name = name.strip()
    if not name or len(name) > 60:
        raise ValueError("Category name must contain 1 to 60 characters.")
    with _database(database_path) as connection:
        connection.execute(
            "INSERT OR IGNORE INTO catalog_categories (name) VALUES (?)", (name,)
        )
    return list_categories(database_path)


def _cover_file_path(database_path: Path, filename: str) -> Path | None:
    if Path(filename).name != filename or Path(filename).suffix not in COVER_MEDIA_TYPES:
        return None
    if not re.fullmatch(r"[0-9a-f]{32}", Path(filename).stem):
        return None
    return database_path.parent / "covers" / filename


def save_book_cover(
    database_path: Path, book_id: str, content: bytes, suffix: str
) -> dict:
    if suffix not in COVER_MEDIA_TYPES:
        raise ValueError("Unsupported cover image type.")
    filename = f"{uuid.uuid4().hex}{suffix}"
    cover_directory = database_path.parent / "covers"
    cover_directory.mkdir(parents=True, exist_ok=True)
    path = cover_directory / filename
    old_cover_file = ""
    try:
        with _database(database_path) as connection:
            existing = connection.execute(
                "SELECT cover_image_file FROM books WHERE id = ?", (book_id,)
            ).fetchone()
            if existing is None:
                raise BookNotFoundError(book_id)
            old_cover_file = existing["cover_image_file"]
            path.write_bytes(content)
            connection.execute(
                """UPDATE books SET cover_image_url = ?, cover_image_file = ?
                   WHERE id = ?""",
                (f"/api/books/{book_id}/cover/image", filename, book_id),
            )
            row = connection.execute(
                "SELECT * FROM books WHERE id = ?", (book_id,)
            ).fetchone()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    if old_cover_file:
        old_path = _cover_file_path(database_path, old_cover_file)
        if old_path is not None:
            old_path.unlink(missing_ok=True)
    return _book(row)


def get_book_cover(database_path: Path, book_id: str) -> tuple[Path, str]:
    with _database(database_path) as connection:
        row = connection.execute(
            "SELECT cover_image_file FROM books WHERE id = ?", (book_id,)
        ).fetchone()
    if row is None:
        raise BookNotFoundError(book_id)
    path = _cover_file_path(database_path, row["cover_image_file"])
    if path is None or not path.is_file():
        raise FileNotFoundError(book_id)
    return path, COVER_MEDIA_TYPES[path.suffix]


def remove_book_cover(database_path: Path, book_id: str) -> dict:
    with _database(database_path) as connection:
        row = connection.execute(
            "SELECT cover_image_file FROM books WHERE id = ?", (book_id,)
        ).fetchone()
        if row is None:
            raise BookNotFoundError(book_id)
        old_cover_file = row["cover_image_file"]
        connection.execute(
            """UPDATE books SET cover_image_url = '', cover_image_file = ''
               WHERE id = ?""",
            (book_id,),
        )
        updated = connection.execute(
            "SELECT * FROM books WHERE id = ?", (book_id,)
        ).fetchone()
    if old_cover_file:
        old_path = _cover_file_path(database_path, old_cover_file)
        if old_path is not None:
            old_path.unlink(missing_ok=True)
    return _book(updated)


def create_reading_footprint(
    database_path: Path,
    book_id: str,
    member_id: str,
    member_name: str,
    values: dict,
) -> dict:
    footprint_id = f"footprint-{uuid.uuid4().hex}"
    with _database(database_path) as connection:
        if connection.execute(
            "SELECT 1 FROM books WHERE id = ?", (book_id,)
        ).fetchone() is None:
            raise BookNotFoundError(book_id)
        connection.execute(
            """INSERT INTO reading_footprints (
                   id, book_id, member_id, member_name, event_type, occurred_on,
                   purchase_mood, problem_to_solve, reflection
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                footprint_id,
                book_id,
                member_id,
                member_name,
                values["event_type"],
                values["occurred_on"],
                values.get("purchase_mood", ""),
                values.get("problem_to_solve", ""),
                values.get("reflection", ""),
            ),
        )
        row = connection.execute(
            "SELECT * FROM reading_footprints WHERE id = ?", (footprint_id,)
        ).fetchone()
    return dict(row)


def list_reading_footprints(database_path: Path, book_id: str) -> list[dict]:
    with _database(database_path) as connection:
        if connection.execute(
            "SELECT 1 FROM books WHERE id = ?", (book_id,)
        ).fetchone() is None:
            raise BookNotFoundError(book_id)
        rows = connection.execute(
            """SELECT * FROM reading_footprints
               WHERE book_id = ?
               ORDER BY occurred_on DESC, created_at DESC, id""",
            (book_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_reading_stories(
    database_path: Path,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
) -> dict:
    query = query.strip()
    pattern = f"%{query}%"
    filters = """(? = '' OR rf.member_name LIKE ? COLLATE NOCASE
                  OR rf.reflection LIKE ? COLLATE NOCASE
                  OR rf.purchase_mood LIKE ? COLLATE NOCASE
                  OR rf.problem_to_solve LIKE ? COLLATE NOCASE
                  OR b.title LIKE ? COLLATE NOCASE
                  OR b.authors LIKE ? COLLATE NOCASE)"""
    parameters = (query, pattern, pattern, pattern, pattern, pattern, pattern)
    with _database(database_path) as connection:
        total = connection.execute(
            f"""SELECT COUNT(*)
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE {filters}""",
            parameters,
        ).fetchone()[0]
        rows = connection.execute(
            f"""SELECT rf.id, rf.book_id, rf.member_name, rf.event_type,
                       rf.occurred_on, rf.purchase_mood, rf.problem_to_solve,
                       rf.reflection, rf.created_at,
                       b.title AS book_title, b.authors AS book_authors,
                       b.cover_image_url AS book_cover_image_url
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE {filters}
                ORDER BY rf.created_at DESC, rf.rowid DESC
                LIMIT ? OFFSET ?""",
            (*parameters, limit, offset),
        ).fetchall()
    items = []
    for row in rows:
        story = dict(row)
        story["book_authors"] = json.loads(story["book_authors"])
        items.append(story)
    return {"items": items, "total": total}
