"""SQLite persistence for a household book catalog and reading footprints."""

import hashlib
import json
import logging
import re
import sqlite3
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Iterator

from .logging_config import log_event


SCHEMA_VERSION = 4
logger = logging.getLogger("bookview")
DEFAULT_CATEGORIES = ["历史", "心理学", "工具", "个人成长", "社会", "科技", "教育", "文学", "商业"]
BOOK_SHARING_LEVELS = {"family", "guest"}
STORY_SHARING_LEVELS = {"self", "family", "guest"}
COVER_MEDIA_TYPES = {
    ".gif": "image/gif",
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
CITATION_MARKER = re.compile(r"\[\s*citation\s*:\s*\d+\s*\]", re.IGNORECASE)


class BookNotFoundError(KeyError):
    pass


class DuplicateBookError(ValueError):
    pass


class ReadingStoryNotFoundError(KeyError):
    pass


class ReadingCommentNotFoundError(KeyError):
    pass


def _connect(database_path: Path) -> sqlite3.Connection:
    try:
        database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection
    except (OSError, sqlite3.Error) as exc:
        log_event(
            logger,
            logging.ERROR,
            "database.connection.failed",
            error_type=type(exc).__name__,
        )
        raise


@contextmanager
def _database(database_path: Path) -> Iterator[sqlite3.Connection]:
    connection = _connect(database_path)
    try:
        yield connection
        connection.commit()
    except sqlite3.Error as exc:
        log_event(
            logger,
            logging.ERROR,
            "database.transaction.failed",
            error_type=type(exc).__name__,
        )
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_store(database_path: Path) -> None:
    connection = _connect(database_path)
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        category_table_exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'catalog_categories'"
        ).fetchone() is not None
        if version not in (0, 1, 2, 3, SCHEMA_VERSION):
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
        if version == 1:
            connection.execute("BEGIN IMMEDIATE")
            book_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(books)")
            }
            footprint_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(reading_footprints)")
            }
            if "sharing_level" not in book_columns:
                connection.execute(
                    """ALTER TABLE books ADD COLUMN sharing_level TEXT NOT NULL
                       DEFAULT 'guest' CHECK (sharing_level IN ('family', 'guest'))"""
                )
            if "sharing_level" not in footprint_columns:
                connection.execute(
                    """ALTER TABLE reading_footprints ADD COLUMN sharing_level TEXT
                       NOT NULL DEFAULT 'family'
                       CHECK (sharing_level IN ('self', 'family', 'guest'))"""
                )
            connection.execute("PRAGMA user_version = 2")
            connection.commit()
        if version in (1, 2):
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                "ALTER TABLE reading_footprints RENAME TO reading_footprints_legacy"
            )
            connection.execute("DROP INDEX IF EXISTS reading_footprints_book")
            connection.execute("DROP INDEX IF EXISTS reading_footprints_visibility")
            connection.execute(
                """CREATE TABLE reading_footprints (
                    id TEXT PRIMARY KEY,
                    book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                    member_id TEXT NOT NULL,
                    member_name TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK (
                        event_type IN ('purchase', 'started', 'finished', 'reflection')
                    ),
                    occurred_on TEXT NOT NULL,
                    purchase_story TEXT NOT NULL DEFAULT '',
                    reflection TEXT NOT NULL DEFAULT '',
                    sharing_level TEXT NOT NULL DEFAULT 'self'
                        CHECK (sharing_level IN ('self', 'family', 'guest')),
                    created_at TEXT NOT NULL
                        DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                )"""
            )
            connection.execute(
                """INSERT INTO reading_footprints (
                       rowid, id, book_id, member_id, member_name, event_type,
                       occurred_on, purchase_story, reflection, sharing_level,
                       created_at
                   )
                   SELECT rowid, id, book_id, member_id, member_name, event_type,
                          occurred_on,
                          CASE
                            WHEN event_type != 'purchase' THEN ''
                            WHEN purchase_mood != '' AND problem_to_solve != ''
                              THEN '买书时的心情：' || purchase_mood ||
                                   char(10) || '当时想解决的问题：' || problem_to_solve
                            WHEN purchase_mood != ''
                              THEN '买书时的心情：' || purchase_mood
                            WHEN problem_to_solve != ''
                              THEN '当时想解决的问题：' || problem_to_solve
                            ELSE ''
                          END,
                          reflection, sharing_level, created_at
                   FROM reading_footprints_legacy
                   ORDER BY rowid"""
            )
            connection.execute("DROP TABLE reading_footprints_legacy")
            connection.execute(
                """CREATE INDEX reading_footprints_book
                   ON reading_footprints(book_id, occurred_on DESC, created_at DESC)"""
            )
            connection.execute(
                """CREATE INDEX reading_footprints_visibility
                   ON reading_footprints(book_id, sharing_level, member_id)"""
            )
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            connection.commit()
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
                sharing_level TEXT NOT NULL DEFAULT 'guest'
                    CHECK (sharing_level IN ('family', 'guest')),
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
                    event_type IN ('purchase', 'started', 'finished', 'reflection')
                ),
                occurred_on TEXT NOT NULL,
                purchase_story TEXT NOT NULL DEFAULT '',
                reflection TEXT NOT NULL DEFAULT '',
                sharing_level TEXT NOT NULL DEFAULT 'self'
                    CHECK (sharing_level IN ('self', 'family', 'guest')),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX IF NOT EXISTS reading_footprints_book
                ON reading_footprints(book_id, occurred_on DESC, created_at DESC);
            CREATE INDEX IF NOT EXISTS reading_footprints_visibility
                ON reading_footprints(book_id, sharing_level, member_id);
            CREATE TABLE IF NOT EXISTS members (
                member_id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE TABLE IF NOT EXISTS story_comments (
                id TEXT PRIMARY KEY,
                story_id TEXT NOT NULL REFERENCES reading_footprints(id) ON DELETE CASCADE,
                parent_comment_id TEXT REFERENCES story_comments(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                member_name TEXT NOT NULL,
                body TEXT NOT NULL CHECK (length(trim(body)) BETWEEN 1 AND 2000),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX IF NOT EXISTS story_comments_story
                ON story_comments(story_id, created_at);
            CREATE TABLE IF NOT EXISTS story_likes (
                story_id TEXT NOT NULL REFERENCES reading_footprints(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                PRIMARY KEY (story_id, member_id)
            );
            CREATE TABLE IF NOT EXISTS comment_likes (
                comment_id TEXT NOT NULL REFERENCES story_comments(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
                PRIMARY KEY (comment_id, member_id)
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                recipient_id TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                actor_name TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (event_type IN (
                    'story_shared', 'story_liked', 'story_commented',
                    'comment_liked', 'comment_replied'
                )),
                story_id TEXT NOT NULL REFERENCES reading_footprints(id) ON DELETE CASCADE,
                comment_id TEXT REFERENCES story_comments(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX IF NOT EXISTS notifications_recipient
                ON notifications(recipient_id, created_at, id);
            """
        )
        if not category_table_exists or version < SCHEMA_VERSION:
            for category in DEFAULT_CATEGORIES:
                connection.execute(
                    "INSERT OR IGNORE INTO catalog_categories (name) VALUES (?)",
                    (category,),
                )
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except sqlite3.Error as exc:
        log_event(
            logger,
            logging.ERROR,
            "database.transaction.failed",
            error_type=type(exc).__name__,
        )
        connection.rollback()
        raise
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
    result["description"] = clean_description(result["description"])
    return result


def clean_description(value: str) -> str:
    value = CITATION_MARKER.sub("", value)
    value = re.sub(r"[ \t]{2,}", " ", value)
    value = re.sub(r"[ \t]+([,，。.!！？?;；:：])", r"\1", value)
    return value.strip()


def create_book(database_path: Path, value: dict) -> dict:
    title = value["title"].strip()
    authors = _normalize_authors(value.get("authors"))
    categories = list(dict.fromkeys(value.get("categories", [])))
    sharing_level = value.get("sharing_level", "guest")
    if sharing_level not in BOOK_SHARING_LEVELS:
        raise ValueError("Invalid book sharing level.")
    book_id = f"book-{uuid.uuid4().hex}"
    key = book_dedupe_key(title, authors)
    try:
        with _database(database_path) as connection:
            connection.execute(
                """INSERT INTO books (
                       id, title, authors, categories, description, douban_url,
                           dedupe_key, sharing_level
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    book_id,
                    title,
                    json.dumps(authors, ensure_ascii=False),
                    json.dumps(categories, ensure_ascii=False),
                    clean_description(value.get("description", "")),
                    value.get("douban_url", ""),
                    key,
                    sharing_level,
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


def get_book(database_path: Path, book_id: str, is_guest: bool = False) -> dict:
    with _database(database_path) as connection:
        row = connection.execute(
            """SELECT * FROM books
               WHERE id = ? AND (? = 0 OR sharing_level = 'guest')""",
            (book_id, int(is_guest)),
        ).fetchone()
    if row is None:
        raise BookNotFoundError(book_id)
    return _book(row)


def delete_book(database_path: Path, book_id: str) -> None:
    with _database(database_path) as connection:
        row = connection.execute(
            "SELECT cover_image_file FROM books WHERE id = ?", (book_id,)
        ).fetchone()
        if row is None:
            raise BookNotFoundError(book_id)
        cover_filename = row["cover_image_file"]
        connection.execute("DELETE FROM books WHERE id = ?", (book_id,))
    if cover_filename:
        cover_path = _cover_file_path(database_path, cover_filename)
        if cover_path is not None:
            cover_path.unlink(missing_ok=True)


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
        current["description"]
        if description_value is None
        else clean_description(description_value)
    )
    douban_url = current["douban_url"] if douban_url_value is None else douban_url_value
    sharing_level = values.get("sharing_level", current["sharing_level"])
    if sharing_level not in BOOK_SHARING_LEVELS:
        raise ValueError("Invalid book sharing level.")
    key = book_dedupe_key(title, authors)
    try:
        with _database(database_path) as connection:
            cursor = connection.execute(
                """UPDATE books SET
                       title = ?, authors = ?, categories = ?, description = ?,
                       douban_url = ?, dedupe_key = ?, sharing_level = ?
                   WHERE id = ?""",
                (
                    title,
                    json.dumps(authors, ensure_ascii=False),
                    json.dumps(categories, ensure_ascii=False),
                    description,
                    douban_url,
                    key,
                    sharing_level,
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
    is_guest: bool = False,
    member_id: str | None = None,
) -> list[dict]:
    pattern = f"%{query.strip()}%"
    with _database(database_path) as connection:
        rows = connection.execute(
            """SELECT * FROM books
               WHERE (? = '' OR title LIKE ? COLLATE NOCASE
                      OR description LIKE ? COLLATE NOCASE
                      OR authors LIKE ? COLLATE NOCASE)
                 AND (
                     ? IS NULL
                     OR EXISTS (
                         SELECT 1
                         FROM json_each(books.categories) AS book_category
                         WHERE book_category.value = ? COLLATE NOCASE
                     )
                 )
                 AND (? = 0 OR sharing_level = 'guest')
               ORDER BY CASE WHEN (
                   SELECT rf.event_type
                   FROM reading_footprints AS rf
                   WHERE rf.book_id = books.id
                     AND rf.member_id = ?
                     AND rf.event_type IN ('started', 'finished')
                   ORDER BY rf.occurred_on DESC, rf.created_at DESC, rf.rowid DESC
                   LIMIT 1
               ) = 'started' THEN 0 ELSE 1 END,
               books.created_at DESC, books.id
               LIMIT ? OFFSET ?""",
            (
                query.strip(),
                pattern,
                pattern,
                pattern,
                category,
                category,
                int(is_guest),
                member_id if member_id and not is_guest else "",
                limit,
                offset,
            ),
        ).fetchall()
        books = [_book(row) for row in rows]
        if include_readers and books:
            placeholders = ",".join("?" for _ in books)
            if is_guest:
                reader_filter = "rf.sharing_level = 'guest'"
                reader_parameters: tuple = ()
            elif member_id:
                reader_filter = """(
                    rf.sharing_level IN ('family', 'guest')
                    OR (rf.sharing_level = 'self' AND rf.member_id = ?)
                )"""
                reader_parameters = (member_id,)
            else:
                reader_filter = "rf.sharing_level IN ('family', 'guest')"
                reader_parameters = ()
            reader_rows = connection.execute(
                f"""SELECT rf.book_id, rf.member_id, rf.member_name
                    FROM reading_footprints AS rf
                    JOIN books AS b ON b.id = rf.book_id
                    WHERE rf.book_id IN ({placeholders})
                      AND rf.event_type IN ('started', 'finished', 'reflection')
                      AND {reader_filter}
                      AND (? = 0 OR b.sharing_level = 'guest')
                    ORDER BY rf.occurred_on DESC, rf.created_at DESC, rf.id""",
                (
                    *(book["id"] for book in books),
                    *reader_parameters,
                    int(is_guest),
                ),
            ).fetchall()
            readers_by_book: dict[str, dict[str, str]] = {}
            for reader in reader_rows:
                readers_by_book.setdefault(reader["book_id"], {}).setdefault(
                    reader["member_id"], reader["member_name"]
                )
            for book in books:
                book["read_by"] = list(readers_by_book.get(book["id"], {}).values())
    return books


def list_member_reading_history(
    database_path: Path,
    member_id: str | None,
    limit: int = 20,
) -> dict:
    """Return only the requesting member's own reading entries."""
    limit = min(max(int(limit), 1), 20)
    if not member_id:
        return {"items": [], "total": 0}
    with _database(database_path) as connection:
        rows = connection.execute(
            """SELECT rf.id, rf.book_id, rf.event_type, rf.occurred_on,
                       rf.purchase_story, rf.reflection, rf.created_at,
                       b.title AS book_title, b.categories AS book_categories
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE rf.member_id = ?
                ORDER BY rf.occurred_on DESC, rf.created_at DESC, rf.rowid DESC
                LIMIT ?""",
            (member_id, limit),
        ).fetchall()
        total = connection.execute(
            "SELECT COUNT(*) FROM reading_footprints WHERE member_id = ?",
            (member_id,),
        ).fetchone()[0]
    return {
        "items": [
            {
                "id": row["id"],
                "book_id": row["book_id"],
                "book_title": row["book_title"],
                "categories": json.loads(row["book_categories"]),
                "event_type": row["event_type"],
                "occurred_on": row["occurred_on"],
                "purchase_story": (row["purchase_story"] or "")[:600],
                "reflection": (row["reflection"] or "")[:600],
            }
            for row in rows
        ],
        "total": total,
    }


def recommendation_candidates(
    database_path: Path,
    limit: int = 20,
    is_guest: bool = False,
    member_id: str | None = None,
) -> dict:
    """Rank visible, not-yet-read books by overlap with the reader's categories."""
    limit = min(max(int(limit), 1), 20)
    visible_filter = "sharing_level = 'guest'" if is_guest else "1 = 1"
    with _database(database_path) as connection:
        books = connection.execute(
            f"""SELECT id, title, authors, categories, description, sharing_level
                FROM books
                WHERE {visible_filter}
                ORDER BY created_at DESC, id"""
        ).fetchall()
        if member_id and not is_guest:
            history = connection.execute(
                """SELECT b.categories, rf.event_type
                   FROM reading_footprints AS rf
                   JOIN books AS b ON b.id = rf.book_id
                   WHERE rf.member_id = ?
                     AND rf.event_type IN ('started', 'finished', 'reflection')""",
                (member_id,),
            ).fetchall()
            read_ids = {
                row["book_id"]
                for row in connection.execute(
                    """SELECT DISTINCT book_id FROM reading_footprints
                       WHERE member_id = ?
                         AND event_type IN ('started', 'finished', 'reflection')""",
                    (member_id,),
                )
            }
        else:
            history = []
            read_ids = set()

    category_weights: dict[str, int] = {}
    for row in history:
        weight = 2 if row["event_type"] == "finished" else 1
        for category in set(json.loads(row["categories"])):
            if isinstance(category, str) and category:
                category_weights[category] = category_weights.get(category, 0) + weight

    if not category_weights:
        for row in books:
            for category in set(json.loads(row["categories"])):
                if isinstance(category, str) and category:
                    category_weights[category] = category_weights.get(category, 0) + 1

    basis = [
        category
        for category, _ in sorted(
            category_weights.items(), key=lambda item: (-item[1], item[0])
        )[:5]
    ]
    candidates = []
    for row in books:
        if row["id"] in read_ids:
            continue
        categories = json.loads(row["categories"])
        matches = sorted(
            {category for category in categories if category in category_weights},
            key=lambda category: (-category_weights[category], category),
        )
        candidates.append(
            {
                "id": row["id"],
                "title": row["title"],
                "authors": json.loads(row["authors"]),
                "categories": categories,
                "description": row["description"],
                "matching_categories": matches,
            }
        )
    candidates.sort(
        key=lambda book: (
            -sum(category_weights[category] for category in book["matching_categories"]),
            -len(book["matching_categories"]),
            book["title"].casefold(),
            book["id"],
        )
    )
    return {"basis": basis, "items": candidates[:limit]}


def category_distribution(
    database_path: Path,
    is_guest: bool = False,
    member_id: str | None = None,
    include_activity: bool = True,
) -> dict:
    sharing_filter = "sharing_level = 'guest'" if is_guest else "1 = 1"
    if is_guest:
        story_visibility_filter = (
            "rf.sharing_level = 'guest' AND b.sharing_level = 'guest'"
        )
        story_visibility_parameters: tuple = ()
    else:
        story_visibility_filter = """(
            rf.sharing_level IN ('family', 'guest')
            OR (rf.sharing_level = 'self' AND rf.member_id = ?)
        )"""
        story_visibility_parameters = (member_id or "",)
    with _database(database_path) as connection:
        rows = connection.execute(
            f"SELECT categories FROM books WHERE {sharing_filter}"
        ).fetchall()
        if include_activity:
            most_stories = connection.execute(
                f"""
            WITH visible_stories AS (
                SELECT rf.id, rf.book_id
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE {story_visibility_filter}
            )
            SELECT b.id, b.title, COUNT(vs.id) AS count
            FROM visible_stories AS vs
            JOIN books AS b ON b.id = vs.book_id
            GROUP BY b.id, b.title
            ORDER BY count DESC, b.title COLLATE NOCASE, b.id
            LIMIT 5
            """,
                story_visibility_parameters,
            ).fetchall()
            most_readers = connection.execute(
                f"""
            WITH visible_stories AS (
                SELECT rf.id, rf.book_id, rf.member_id, rf.event_type
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE {story_visibility_filter}
                  AND rf.event_type IN ('started', 'finished', 'reflection')
            )
            SELECT b.id, b.title, COUNT(DISTINCT vs.member_id) AS count
            FROM visible_stories AS vs
            JOIN books AS b ON b.id = vs.book_id
            GROUP BY b.id, b.title
            ORDER BY count DESC, b.title COLLATE NOCASE, b.id
            LIMIT 5
            """,
                story_visibility_parameters,
            ).fetchall()
        else:
            most_stories = []
            most_readers = []

    counts: dict[str, int] = {}
    uncategorized = 0
    for row in rows:
        categories = json.loads(row["categories"])
        names = {name for name in categories if isinstance(name, str) and name}
        if not names:
            uncategorized += 1
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    if uncategorized:
        counts["未分类书籍"] = uncategorized
    return {
        "total_books": len(rows),
        "categories": [
            {"name": name, "count": count}
            for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ],
        "most_stories": [dict(row) for row in most_stories],
        "most_readers": [dict(row) for row in most_readers],
    }


def annual_statistics(
    database_path: Path, year: int, viewer_member_id: str
) -> dict:
    start_date = f"{year:04d}-01-01"
    end_date = f"{year + 1:04d}-01-01"
    parameters = {
        "viewer_id": viewer_member_id,
        "start_date": start_date,
        "end_date": end_date,
    }
    with _database(database_path) as connection:
        rows = connection.execute(
            """
            WITH visible_stories AS (
                SELECT id, book_id, member_id, event_type, occurred_on, created_at
                FROM reading_footprints
                WHERE sharing_level IN ('family', 'guest')
                   OR (sharing_level = 'self' AND member_id = :viewer_id)
            )
            SELECT m.member_id, m.name,
                (SELECT COUNT(DISTINCT vs.book_id)
                 FROM visible_stories AS vs
                 WHERE vs.member_id = m.member_id
                   AND vs.event_type = 'finished'
                   AND vs.occurred_on >= :start_date
                   AND vs.occurred_on < :end_date) AS books_read,
                (SELECT COUNT(*)
                 FROM visible_stories AS vs
                 WHERE vs.member_id = m.member_id
                   AND vs.created_at >= :start_date
                   AND vs.created_at < :end_date) AS stories_published,
                (SELECT COUNT(*)
                 FROM story_likes AS sl
                 JOIN visible_stories AS vs ON vs.id = sl.story_id
                 WHERE sl.member_id = m.member_id
                   AND sl.created_at >= :start_date
                   AND sl.created_at < :end_date)
                +
                (SELECT COUNT(*)
                 FROM comment_likes AS cl
                 JOIN story_comments AS sc ON sc.id = cl.comment_id
                 JOIN visible_stories AS vs ON vs.id = sc.story_id
                 WHERE cl.member_id = m.member_id
                   AND cl.created_at >= :start_date
                   AND cl.created_at < :end_date) AS likes_given,
                (SELECT COUNT(*)
                 FROM story_comments AS sc
                 JOIN visible_stories AS vs ON vs.id = sc.story_id
                 WHERE sc.member_id = m.member_id
                   AND vs.member_id != m.member_id
                   AND sc.created_at >= :start_date
                   AND sc.created_at < :end_date) AS comments_on_others,
                (SELECT COUNT(DISTINCT vs.id)
                 FROM visible_stories AS vs
                 JOIN story_likes AS sl ON sl.story_id = vs.id
                 WHERE vs.member_id = m.member_id
                   AND sl.member_id != m.member_id
                   AND sl.created_at >= :start_date
                   AND sl.created_at < :end_date) AS stories_liked,
                (SELECT COUNT(DISTINCT vs.id)
                 FROM visible_stories AS vs
                 JOIN story_comments AS sc ON sc.story_id = vs.id
                 WHERE vs.member_id = m.member_id
                   AND sc.member_id != m.member_id
                   AND sc.created_at >= :start_date
                   AND sc.created_at < :end_date) AS stories_commented
            FROM members AS m
            ORDER BY m.name COLLATE NOCASE, m.member_id
            """,
            parameters,
        ).fetchall()
        activity_dates = connection.execute(
            """
            WITH visible_stories AS (
                SELECT id, member_id, event_type, occurred_on, created_at
                FROM reading_footprints
                WHERE sharing_level IN ('family', 'guest')
                   OR (sharing_level = 'self' AND member_id = :viewer_id)
            ),
            activity_dates AS (
                SELECT occurred_on AS activity_date
                FROM visible_stories
                WHERE event_type = 'finished'
                UNION ALL
                SELECT created_at FROM visible_stories
                UNION ALL
                SELECT sc.created_at
                FROM story_comments AS sc
                JOIN visible_stories AS vs ON vs.id = sc.story_id
                UNION ALL
                SELECT sl.created_at
                FROM story_likes AS sl
                JOIN visible_stories AS vs ON vs.id = sl.story_id
                UNION ALL
                SELECT cl.created_at
                FROM comment_likes AS cl
                JOIN story_comments AS sc ON sc.id = cl.comment_id
                JOIN visible_stories AS vs ON vs.id = sc.story_id
            )
            SELECT activity_date FROM activity_dates
            WHERE activity_date IS NOT NULL
            """,
            {"viewer_id": viewer_member_id},
        ).fetchall()

    current_year = date.today().year
    years = {
        int(value[:4])
        for row in activity_dates
        if (value := str(row["activity_date"]))[:4].isdigit()
        and int(value[:4]) <= current_year
    }
    years.add(current_year)
    return {
        "year": year,
        "years": sorted(years, reverse=True),
        "members": [dict(row) for row in rows],
    }


def list_categories(database_path: Path, is_guest: bool = False) -> list[str]:
    categories = []
    with _database(database_path) as connection:
        if is_guest:
            rows = connection.execute(
                "SELECT categories FROM books WHERE sharing_level = 'guest'"
            )
        else:
            existing = [
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM catalog_categories ORDER BY name COLLATE NOCASE"
                )
            ]
            categories.extend(
                name for name in DEFAULT_CATEGORIES if name in existing
            )
            categories.extend(
                name for name in existing if name not in categories
            )
            rows = connection.execute("SELECT categories FROM books")
        for row in rows:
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


def delete_category(
    database_path: Path, name: str, replacement: str
) -> list[str]:
    name = name.strip()
    replacement = replacement.strip()
    if not name or len(name) > 60:
        raise ValueError("Category name must contain 1 to 60 characters.")
    if not replacement or len(replacement) > 60:
        raise ValueError("Replacement category must contain 1 to 60 characters.")
    if name == replacement:
        raise ValueError("A category cannot replace itself.")

    with _database(database_path) as connection:
        category_names = {
            row["name"]
            for row in connection.execute("SELECT name FROM catalog_categories")
        }
        books = connection.execute("SELECT id, categories FROM books").fetchall()
        book_categories = {
            category
            for book in books
            for category in json.loads(book["categories"])
        }
        available = category_names | book_categories
        if name not in available:
            raise ValueError("Category does not exist.")
        if replacement not in available:
            raise ValueError("Replacement category does not exist.")

        for book in books:
            current = json.loads(book["categories"])
            updated = list(
                dict.fromkeys(
                    replacement if category == name else category
                    for category in current
                )
            )
            if updated != current:
                connection.execute(
                    "UPDATE books SET categories = ? WHERE id = ?",
                    (json.dumps(updated, ensure_ascii=False), book["id"]),
                )
        connection.execute("DELETE FROM catalog_categories WHERE name = ?", (name,))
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
                (
                    f"/api/books/{book_id}/cover/image?v={filename}",
                    filename,
                    book_id,
                ),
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


def get_book_cover(
    database_path: Path, book_id: str, is_guest: bool = False
) -> tuple[Path, str]:
    with _database(database_path) as connection:
        row = connection.execute(
            """SELECT cover_image_file FROM books
               WHERE id = ? AND (? = 0 OR sharing_level = 'guest')""",
            (book_id, int(is_guest)),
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
    recipient_emails: set[str] | None = None,
) -> dict:
    footprint_id = f"footprint-{uuid.uuid4().hex}"
    sharing_level = values.get("sharing_level", "self")
    if sharing_level not in STORY_SHARING_LEVELS:
        raise ValueError("Invalid story sharing level.")
    with _database(database_path) as connection:
        if connection.execute(
            "SELECT 1 FROM books WHERE id = ?", (book_id,)
        ).fetchone() is None:
            raise BookNotFoundError(book_id)
        connection.execute(
            """INSERT INTO reading_footprints (
                   id, book_id, member_id, member_name, event_type, occurred_on,
                   purchase_story, reflection, sharing_level
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                footprint_id,
                book_id,
                member_id,
                member_name,
                values["event_type"],
                values["occurred_on"],
                values.get("purchase_story", ""),
                values.get("reflection", ""),
                sharing_level,
            ),
        )
        row = connection.execute(
            "SELECT * FROM reading_footprints WHERE id = ?", (footprint_id,)
        ).fetchone()
        if sharing_level != "self":
            registered_recipients = {
                row["email"]
                for row in connection.execute(
                    "SELECT email FROM members WHERE member_id != ?",
                    (member_id,),
                ).fetchall()
            }
            for recipient_id in registered_recipients | (recipient_emails or set()):
                _insert_notification(
                    connection,
                    recipient_id,
                    member_id,
                    member_name,
                    "story_shared",
                    footprint_id,
                )
    return dict(row)


def register_member(
    database_path: Path, member_id: str, email: str, name: str
) -> None:
    normalized_email = email.strip().lower()
    normalized_name = name.strip()[:120] or normalized_email
    with _database(database_path) as connection:
        connection.execute(
            """INSERT INTO members (member_id, email, name)
               VALUES (?, ?, ?)
               ON CONFLICT(member_id) DO UPDATE SET
                   email = excluded.email,
                   name = excluded.name,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
            (member_id, normalized_email, normalized_name),
        )


def _insert_notification(
    connection: sqlite3.Connection,
    recipient_id: str,
    actor_id: str,
    actor_name: str,
    event_type: str,
    story_id: str,
    comment_id: str | None = None,
) -> None:
    recipient = connection.execute(
        "SELECT email FROM members WHERE member_id = ?", (recipient_id,)
    ).fetchone()
    actor = connection.execute(
        "SELECT email FROM members WHERE member_id = ?", (actor_id,)
    ).fetchone()
    recipient_key = recipient["email"] if recipient else recipient_id
    actor_key = actor["email"] if actor else actor_id
    if recipient_key == actor_key:
        return
    connection.execute(
        """INSERT INTO notifications (
               id, recipient_id, actor_id, actor_name, event_type, story_id, comment_id
           ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            f"notification-{uuid.uuid4().hex}",
            recipient_key,
            actor_id,
            actor_name,
            event_type,
            story_id,
            comment_id,
        ),
    )


def _visible_story(
    connection: sqlite3.Connection,
    story_id: str,
    member_id: str,
    is_guest: bool = False,
) -> sqlite3.Row | None:
    if is_guest:
        visibility = "rf.sharing_level = 'guest' AND b.sharing_level = 'guest'"
        parameters: tuple = (story_id,)
    else:
        visibility = "(rf.sharing_level IN ('family', 'guest') OR rf.member_id = ?)"
        parameters = (story_id, member_id)
    return connection.execute(
        f"""SELECT rf.*, b.title AS book_title, b.id AS visible_book_id
            FROM reading_footprints AS rf
            JOIN books AS b ON b.id = rf.book_id
            WHERE rf.id = ? AND {visibility}""",
        parameters,
    ).fetchone()


def update_reading_footprint_sharing_level(
    database_path: Path,
    book_id: str,
    footprint_id: str,
    sharing_level: str,
    member_id: str,
    member_name: str,
    recipient_emails: set[str] | None = None,
) -> dict:
    if sharing_level not in STORY_SHARING_LEVELS:
        raise ValueError("Invalid story sharing level.")
    with _database(database_path) as connection:
        row = connection.execute(
            """SELECT id, member_id, sharing_level FROM reading_footprints
               WHERE id = ? AND book_id = ?""",
            (footprint_id, book_id),
        ).fetchone()
        if row is None:
            raise BookNotFoundError(book_id)
        connection.execute(
            """UPDATE reading_footprints SET sharing_level = ?
               WHERE id = ? AND book_id = ?""",
            (sharing_level, footprint_id, book_id),
        )
        if row["sharing_level"] == "self" and sharing_level != "self":
            registered_recipients = {
                recipient["email"]
                for recipient in connection.execute(
                    "SELECT email FROM members WHERE member_id != ?",
                    (member_id,),
                ).fetchall()
            }
            for recipient_id in registered_recipients | (recipient_emails or set()):
                _insert_notification(
                    connection,
                    recipient_id,
                    member_id,
                    member_name,
                    "story_shared",
                    footprint_id,
                )
        updated = connection.execute(
            "SELECT * FROM reading_footprints WHERE id = ?", (footprint_id,)
        ).fetchone()
        if sharing_level == "self":
            owner = connection.execute(
                "SELECT email FROM members WHERE member_id = ?",
                (row["member_id"],),
            ).fetchone()
            connection.execute(
                """DELETE FROM notifications
                   WHERE story_id = ? AND recipient_id != ?""",
                (
                    footprint_id,
                    owner["email"] if owner else row["member_id"],
                ),
            )
    return dict(updated)


def list_reading_footprints(
    database_path: Path,
    book_id: str,
    is_guest: bool = False,
    member_id: str | None = None,
) -> list[dict]:
    with _database(database_path) as connection:
        if connection.execute(
            """SELECT 1 FROM books
               WHERE id = ? AND (? = 0 OR sharing_level = 'guest')""",
            (book_id, int(is_guest)),
        ).fetchone() is None:
            raise BookNotFoundError(book_id)
        if is_guest:
            sharing_filter = "sharing_level = 'guest'"
            parameters: tuple = (book_id,)
        elif member_id:
            sharing_filter = """(
                sharing_level IN ('family', 'guest')
                OR (sharing_level = 'self' AND member_id = ?)
            )"""
            parameters = (book_id, member_id)
        else:
            sharing_filter = "sharing_level IN ('family', 'guest')"
            parameters = (book_id,)
        rows = connection.execute(
            f"""SELECT reading_footprints.*,
                       (SELECT COUNT(*) FROM story_likes AS sl
                        WHERE sl.story_id = reading_footprints.id) AS like_count,
                       (SELECT COUNT(*) FROM story_comments AS sc
                        WHERE sc.story_id = reading_footprints.id) AS comment_count,
                       EXISTS (
                           SELECT 1 FROM story_likes AS sl
                           WHERE sl.story_id = reading_footprints.id
                             AND sl.member_id = ?
                       ) AS liked_by_me
               FROM reading_footprints
               WHERE book_id = ? AND {sharing_filter}
               ORDER BY occurred_on DESC, created_at DESC, id""",
            (member_id or "", *parameters),
        ).fetchall()
    return [
        {**dict(row), "liked_by_me": bool(row["liked_by_me"])}
        for row in rows
    ]


def list_reading_stories(
    database_path: Path,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
    is_guest: bool = False,
    member_id: str | None = None,
) -> dict:
    query = query.strip()
    pattern = f"%{query}%"
    if is_guest:
        visibility_filter = """rf.sharing_level = 'guest'
                               AND b.sharing_level = 'guest'"""
        visibility_parameters: tuple = ()
    elif member_id:
        visibility_filter = """(
            rf.sharing_level IN ('family', 'guest')
            OR (rf.sharing_level = 'self' AND rf.member_id = ?)
        )"""
        visibility_parameters = (member_id,)
    else:
        visibility_filter = "rf.sharing_level IN ('family', 'guest')"
        visibility_parameters = ()
    filters = f"""({visibility_filter})
                  AND (? = '' OR rf.member_name LIKE ? COLLATE NOCASE
                  OR rf.reflection LIKE ? COLLATE NOCASE
                  OR rf.purchase_story LIKE ? COLLATE NOCASE
                  OR b.title LIKE ? COLLATE NOCASE
                  OR b.authors LIKE ? COLLATE NOCASE)"""
    parameters = (*visibility_parameters, query, pattern, pattern, pattern, pattern, pattern)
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
                       rf.occurred_on, rf.purchase_story,
                       rf.reflection, rf.created_at,
                       b.title AS book_title, b.authors AS book_authors,
                       b.cover_image_url AS book_cover_image_url,
                       (SELECT COUNT(*) FROM story_likes AS sl
                        WHERE sl.story_id = rf.id) AS like_count,
                       (SELECT COUNT(*) FROM story_comments AS sc
                        WHERE sc.story_id = rf.id) AS comment_count,
                       EXISTS (
                           SELECT 1 FROM story_likes AS sl
                           WHERE sl.story_id = rf.id AND sl.member_id = ?
                       ) AS liked_by_me
                FROM reading_footprints AS rf
                JOIN books AS b ON b.id = rf.book_id
                WHERE {filters}
                ORDER BY rf.created_at DESC, rf.rowid DESC
                LIMIT ? OFFSET ?""",
            (member_id or "", *parameters, limit, offset),
        ).fetchall()
    items = []
    for row in rows:
        story = dict(row)
        story["book_authors"] = json.loads(story["book_authors"])
        story["liked_by_me"] = bool(story["liked_by_me"])
        items.append(story)
    return {"items": items, "total": total}


def list_story_comments(
    database_path: Path,
    story_id: str,
    member_id: str,
    is_guest: bool = False,
) -> list[dict]:
    with _database(database_path) as connection:
        if _visible_story(connection, story_id, member_id, is_guest) is None:
            raise ReadingStoryNotFoundError(story_id)
        rows = connection.execute(
            """SELECT sc.*,
                      (SELECT COUNT(*) FROM comment_likes AS cl
                       WHERE cl.comment_id = sc.id) AS like_count,
                      EXISTS (
                          SELECT 1 FROM comment_likes AS cl
                          WHERE cl.comment_id = sc.id AND cl.member_id = ?
                      ) AS liked_by_me
               FROM story_comments AS sc
               WHERE sc.story_id = ?
               ORDER BY sc.created_at, sc.rowid""",
            (member_id if not is_guest else "", story_id),
        ).fetchall()
    comments = {
        row["id"]: {
            **dict(row),
            "liked_by_me": bool(row["liked_by_me"]),
            "replies": [],
        }
        for row in rows
    }
    roots = []
    for comment in comments.values():
        parent_id = comment["parent_comment_id"]
        parent = comments.get(parent_id)
        if parent is None:
            roots.append(comment)
        else:
            parent["replies"].append(comment)
    return roots


def create_story_comment(
    database_path: Path,
    story_id: str,
    member_id: str,
    member_name: str,
    body: str,
    parent_comment_id: str | None = None,
) -> dict:
    comment_id = f"comment-{uuid.uuid4().hex}"
    with _database(database_path) as connection:
        story = _visible_story(connection, story_id, member_id)
        if story is None:
            raise ReadingStoryNotFoundError(story_id)
        parent = None
        if parent_comment_id:
            parent = connection.execute(
                """SELECT id, member_id FROM story_comments
                   WHERE id = ? AND story_id = ?""",
                (parent_comment_id, story_id),
            ).fetchone()
            if parent is None:
                raise ReadingCommentNotFoundError(parent_comment_id)
        connection.execute(
            """INSERT INTO story_comments (
                   id, story_id, parent_comment_id, member_id, member_name, body
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                comment_id,
                story_id,
                parent_comment_id,
                member_id,
                member_name,
                body.strip(),
            ),
        )
        notification_targets = {
            story["member_id"]: ("story_commented", None),
        }
        if parent is not None:
            notification_targets[parent["member_id"]] = (
                "comment_replied",
                parent_comment_id,
            )
        for recipient_id, (event_type, notification_comment_id) in notification_targets.items():
            _insert_notification(
                connection,
                recipient_id,
                member_id,
                member_name,
                event_type,
                story_id,
                notification_comment_id,
            )
        row = connection.execute(
            "SELECT * FROM story_comments WHERE id = ?", (comment_id,)
        ).fetchone()
    return {**dict(row), "like_count": 0, "liked_by_me": False, "replies": []}


def set_story_like(
    database_path: Path,
    story_id: str,
    member_id: str,
    member_name: str,
    liked: bool,
) -> bool:
    with _database(database_path) as connection:
        story = _visible_story(connection, story_id, member_id)
        if story is None:
            raise ReadingStoryNotFoundError(story_id)
        if liked:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO story_likes (story_id, member_id)
                   VALUES (?, ?)""",
                (story_id, member_id),
            )
            if cursor.rowcount:
                _insert_notification(
                    connection,
                    story["member_id"],
                    member_id,
                    member_name,
                    "story_liked",
                    story_id,
                )
        else:
            connection.execute(
                "DELETE FROM story_likes WHERE story_id = ? AND member_id = ?",
                (story_id, member_id),
            )
        return liked


def set_comment_like(
    database_path: Path,
    comment_id: str,
    member_id: str,
    member_name: str,
    liked: bool,
) -> bool:
    with _database(database_path) as connection:
        comment = connection.execute(
            """SELECT sc.id, sc.story_id, sc.member_id
               FROM story_comments AS sc
               WHERE sc.id = ?""",
            (comment_id,),
        ).fetchone()
        if comment is None or _visible_story(
            connection, comment["story_id"], member_id
        ) is None:
            raise ReadingCommentNotFoundError(comment_id)
        if liked:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO comment_likes (comment_id, member_id)
                   VALUES (?, ?)""",
                (comment_id, member_id),
            )
            if cursor.rowcount:
                _insert_notification(
                    connection,
                    comment["member_id"],
                    member_id,
                    member_name,
                    "comment_liked",
                    comment["story_id"],
                    comment_id,
                )
        else:
            connection.execute(
                "DELETE FROM comment_likes WHERE comment_id = ? AND member_id = ?",
                (comment_id, member_id),
            )
        return liked


def count_notifications(database_path: Path, recipient_id: str) -> int:
    with _database(database_path) as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM notifications WHERE recipient_id = ?",
            (recipient_id,),
        ).fetchone()[0]


def list_notifications(database_path: Path, recipient_id: str) -> list[dict]:
    with _database(database_path) as connection:
        rows = connection.execute(
            """SELECT n.id, n.event_type, n.actor_name, n.story_id, n.comment_id,
                      n.created_at, rf.book_id, b.title AS book_title,
                      CASE rf.event_type
                          WHEN 'purchase' THEN rf.purchase_story
                          WHEN 'reflection' THEN rf.reflection
                          WHEN 'started' THEN '开始阅读这本书。'
                          ELSE '读完了这本书。'
                      END AS story_text
               FROM notifications AS n
               JOIN reading_footprints AS rf ON rf.id = n.story_id
               JOIN books AS b ON b.id = rf.book_id
               WHERE n.recipient_id = ?
               ORDER BY n.created_at, n.rowid
               LIMIT 500""",
            (recipient_id,),
        ).fetchall()
    messages = []
    for row in rows:
        message = dict(row)
        story_text = re.sub(r"\s+", " ", message.pop("story_text")).strip()
        message["story_preview"] = (
            story_text[:48] + ("…" if len(story_text) > 48 else "")
        )
        messages.append(message)
    return messages


def clear_notifications(
    database_path: Path, recipient_id: str, notification_ids: list[str]
) -> int:
    if not notification_ids:
        return 0
    placeholders = ",".join("?" for _ in notification_ids)
    with _database(database_path) as connection:
        cursor = connection.execute(
            f"""DELETE FROM notifications
                WHERE recipient_id = ? AND id IN ({placeholders})""",
            (recipient_id, *notification_ids),
        )
    return cursor.rowcount
