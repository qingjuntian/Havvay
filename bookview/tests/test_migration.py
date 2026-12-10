import sqlite3

import pytest

from src import store


def test_fresh_catalog_schema_contains_only_current_bookview_data(tmp_path):
    database_path = tmp_path / "bookview-v2.sqlite3"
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
            "purchase_mood": "好奇",
            "problem_to_solve": "寻找灵感",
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

    assert version == store.SCHEMA_VERSION
    assert tables == {"books", "catalog_categories", "reading_footprints"}
    assert columns == {
        "id", "title", "authors", "categories", "description", "douban_url",
        "cover_image_url", "cover_image_file", "dedupe_key", "created_at",
    }
    assert store.get_book(database_path, book["id"])["authors"] == ["A. Writer"]
    assert store.list_reading_footprints(database_path, book["id"])[0]["id"] == footprint["id"]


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
