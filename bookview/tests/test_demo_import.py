import sqlite3

from import_demo_book import main as import_demo_books
from src import store


def test_demo_import_adds_simplified_books_and_is_idempotent(monkeypatch, tmp_path):
    database_path = tmp_path / "demo.sqlite3"
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(database_path))

    import_demo_books()
    import_demo_books()

    books = store.list_books(database_path)
    assert {book["title"] for book in books} == {
        "吾辈如神：重构AI时代的生存力与胜任力",
        "你不必着急成为一个大人",
    }
    assert all(len(book["description"]) < 200 for book in books)
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM books").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM reading_footprints").fetchone()[0] == 0
