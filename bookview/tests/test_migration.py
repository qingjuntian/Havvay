import sqlite3

import pytest

from src import store


def test_fresh_catalog_schema_contains_only_current_bookview_data(tmp_path):
    database_path = tmp_path / "bookview-v3.sqlite3"
    store.initialize_store(database_path)
    book = store.create_book(
        database_path,
        {
            "title": "A New Book",
            "authors": ["A. Writer"],
            "categories": ["小说"],
            "description": "A short description.",
            "douban_url": "https://book.douban.com/subject/12345678/",
        },
    )
    footprint = store.create_reading_footprint(
        database_path,
        book["id"],
        "reader-1",
        "Reader",
        {
            "event_type": "purchase",
            "occurred_on": "2025-01-02",
            "purchase_story": "好奇，也想寻找灵感。",
        },
    )

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(books)")
        }
        footprint_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(reading_footprints)")
        }

    assert version == store.SCHEMA_VERSION
    assert tables == {
        "books",
        "catalog_categories",
        "reading_footprints",
        "members",
        "story_comments",
        "story_likes",
        "comment_likes",
        "notifications",
    }
    assert columns == {
        "id", "title", "authors", "categories", "description", "douban_url",
        "cover_image_url", "cover_image_file", "dedupe_key", "sharing_level",
        "created_at",
    }
    assert "purchase_story" in footprint_columns
    assert "purchase_mood" not in footprint_columns
    assert "problem_to_solve" not in footprint_columns
    assert store.get_book(database_path, book["id"])["authors"] == ["A. Writer"]
    assert book["sharing_level"] == "guest"
    assert footprint["sharing_level"] == "self"
    assert store.list_reading_footprints(
        database_path, book["id"], member_id="reader-1"
    )[0]["id"] == footprint["id"]


def test_schema_v1_data_migrates_with_legacy_visibility_defaults(tmp_path):
    database_path = tmp_path / "bookview-v1.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                authors TEXT NOT NULL DEFAULT '[]',
                categories TEXT NOT NULL DEFAULT '[]',
                description TEXT NOT NULL DEFAULT '',
                douban_url TEXT NOT NULL DEFAULT '',
                cover_image_url TEXT NOT NULL DEFAULT '',
                cover_image_file TEXT NOT NULL DEFAULT '',
                dedupe_key TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE TABLE catalog_categories (
                name TEXT PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE TABLE reading_footprints (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                member_name TEXT NOT NULL,
                event_type TEXT NOT NULL,
                occurred_on TEXT NOT NULL,
                purchase_mood TEXT NOT NULL DEFAULT '',
                problem_to_solve TEXT NOT NULL DEFAULT '',
                reflection TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            INSERT INTO books (id, title, dedupe_key)
            VALUES ('legacy-book', 'Old book', 'old-book-key');
            INSERT INTO reading_footprints (
                id, book_id, member_id, member_name, event_type, occurred_on, reflection
            ) VALUES (
                'legacy-story', 'legacy-book', 'legacy-reader', 'Legacy reader',
                'reflection', '2025-01-02', 'Existing text'
            );
            INSERT INTO reading_footprints (
                id, book_id, member_id, member_name, event_type, occurred_on,
                purchase_mood, problem_to_solve
            ) VALUES (
                'legacy-purchase', 'legacy-book', 'legacy-reader', 'Legacy reader',
                'purchase', '2025-01-03', '好奇', '寻找灵感'
            );
            PRAGMA user_version = 1;
            """
        )

    store.initialize_store(database_path)

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        book = connection.execute(
            "SELECT title, sharing_level FROM books WHERE id = 'legacy-book'"
        ).fetchone()
        story = connection.execute(
            "SELECT reflection, sharing_level FROM reading_footprints "
            "WHERE id = 'legacy-story'"
        ).fetchone()
        purchase_story = connection.execute(
            "SELECT purchase_story, sharing_level FROM reading_footprints "
            "WHERE id = 'legacy-purchase'"
        ).fetchone()
    assert book == ("Old book", "guest")
    assert story == ("Existing text", "family")
    assert purchase_story == (
        "买书时的心情：好奇\n当时想解决的问题：寻找灵感",
        "family",
    )
    assert store.list_books(database_path, is_guest=True)[0]["id"] == "legacy-book"
    assert store.list_reading_stories(database_path, is_guest=True)["total"] == 0


def test_schema_v2_migration_preserves_sharing_and_adds_finished_event(tmp_path):
    database_path = tmp_path / "bookview-v2.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            CREATE TABLE books (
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
            CREATE TABLE catalog_categories (name TEXT PRIMARY KEY);
            CREATE TABLE reading_footprints (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL,
                member_name TEXT NOT NULL,
                event_type TEXT NOT NULL
                    CHECK (event_type IN ('purchase', 'started', 'reflection')),
                occurred_on TEXT NOT NULL,
                purchase_mood TEXT NOT NULL DEFAULT '',
                problem_to_solve TEXT NOT NULL DEFAULT '',
                reflection TEXT NOT NULL DEFAULT '',
                sharing_level TEXT NOT NULL DEFAULT 'self'
                    CHECK (sharing_level IN ('self', 'family', 'guest')),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
            );
            CREATE INDEX reading_footprints_book
                ON reading_footprints(book_id, occurred_on DESC, created_at DESC);
            CREATE INDEX reading_footprints_visibility
                ON reading_footprints(book_id, sharing_level, member_id);
            INSERT INTO books (
                id, title, authors, categories, description, douban_url, dedupe_key,
                sharing_level
            ) VALUES (
                'v2-book', 'Schema 2 book', '[]', '[]', '', '', 'v2-key', 'family'
            );
            INSERT INTO reading_footprints (
                id, book_id, member_id, member_name, event_type, occurred_on,
                purchase_mood, problem_to_solve, sharing_level
            ) VALUES (
                'v2-purchase', 'v2-book', 'v2-reader', 'V2 Reader', 'purchase',
                '2025-01-03', 'Excited', 'Find a new hobby', 'guest'
            );
            INSERT INTO reading_footprints (
                id, book_id, member_id, member_name, event_type, occurred_on,
                purchase_mood, sharing_level
            ) VALUES (
                'v2-mood-only', 'v2-book', 'v2-reader', 'V2 Reader', 'purchase',
                '2025-01-02', 'Curious', 'family'
            );
            INSERT INTO reading_footprints (
                id, book_id, member_id, member_name, event_type, occurred_on,
                problem_to_solve, sharing_level
            ) VALUES (
                'v2-problem-only', 'v2-book', 'v2-reader', 'V2 Reader', 'purchase',
                '2025-01-01', 'Learn to cook', 'self'
            );
            PRAGMA user_version = 2;
            """
        )

    store.initialize_store(database_path)

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        book_level = connection.execute(
            "SELECT sharing_level FROM books WHERE id = 'v2-book'"
        ).fetchone()[0]
        purchase_story = connection.execute(
            "SELECT purchase_story, sharing_level FROM reading_footprints "
            "WHERE id = 'v2-purchase'"
        ).fetchone()
        partial_stories = connection.execute(
            """SELECT id, purchase_story FROM reading_footprints
               WHERE id IN ('v2-mood-only', 'v2-problem-only') ORDER BY id"""
        ).fetchall()
    finished = store.create_reading_footprint(
        database_path,
        "v2-book",
        "v2-reader",
        "V2 Reader",
        {"event_type": "finished", "occurred_on": "2025-01-04"},
    )
    assert version == store.SCHEMA_VERSION
    assert book_level == "family"
    assert purchase_story == (
        "买书时的心情：Excited\n当时想解决的问题：Find a new hobby",
        "guest",
    )
    assert partial_stories == [
        ("v2-mood-only", "买书时的心情：Curious"),
        ("v2-problem-only", "当时想解决的问题：Learn to cook"),
    ]
    assert finished["event_type"] == "finished"


def test_schema_v3_upgrade_adds_discussions_without_losing_stories(tmp_path):
    database_path = tmp_path / "bookview-v3.sqlite3"
    store.initialize_store(database_path)
    book = store.create_book(database_path, {"title": "Keep this story"})
    story = store.create_reading_footprint(
        database_path,
        book["id"],
        "reader-v3",
        "Reader",
        {"event_type": "started", "occurred_on": "2025-01-02"},
    )
    with sqlite3.connect(database_path) as connection:
        for table in (
            "notifications",
            "comment_likes",
            "story_likes",
            "story_comments",
            "members",
        ):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("PRAGMA user_version = 3")

    store.initialize_store(database_path)

    with sqlite3.connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        preserved_story = connection.execute(
            "SELECT id, event_type FROM reading_footprints"
        ).fetchone()
    assert version == store.SCHEMA_VERSION
    assert {"members", "story_comments", "story_likes", "comment_likes", "notifications"} <= tables
    assert preserved_story == (story["id"], "started")


def test_legacy_database_is_not_modified_or_used(tmp_path):
    database_path = tmp_path / "bookview.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.execute("CREATE TABLE books (id TEXT PRIMARY KEY, title TEXT)")
        connection.execute("INSERT INTO books VALUES ('legacy-1', 'Keep untouched')")
        connection.execute("PRAGMA user_version = 8")

    with pytest.raises(RuntimeError, match="configure a new database file"):
        store.initialize_store(database_path)

    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8
        assert connection.execute(
            "SELECT title FROM books WHERE id = 'legacy-1'"
        ).fetchone() == ("Keep untouched",)
