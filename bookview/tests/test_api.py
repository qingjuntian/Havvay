import asyncio
import base64
import logging
import sqlite3
import xml.etree.ElementTree as ET
from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from src.main import app, require_reader, require_user
from src import store
from src.agent_security import (
    AGENT_READ_SCOPES,
    DelegationError,
    issue_principal_capability,
    verify_principal_capability,
)
import src.main as main_module
from src.logging_config import JsonLogFormatter


def _authenticated_client(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "agent-secret-" + "x" * 32)
    user = {
        "sub": "authentik-user",
        "email": "reader@example.com",
        "name": "Reader",
    }
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[require_reader] = lambda: {**user, "guest": False}
    return TestClient(app, base_url="https://testserver")


def _agent_read_headers(monkeypatch, request_id="agent-request-123", member_id="reader-1", is_guest=False):
    monkeypatch.setenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32)
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "agent-secret-" + "x" * 32)
    token = issue_principal_capability(member_id, is_guest, request_id)
    return {
        "Authorization": "Bearer " + "agent-secret-" + "x" * 32,
        "X-Bookview-Delegation": token,
        "X-Request-ID": request_id,
    }


def test_request_logs_include_request_id_without_logging_query_values(
    monkeypatch, tmp_path, caplog
):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")

    response = client.get("/api/me?private_filter=do-not-log-this")

    assert response.status_code == 200
    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 32
    request_log = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "http.request.completed"
    )
    assert request_log.fields["request_id"] == request_id
    assert request_log.fields["route"] == "/api/me"
    assert request_log.fields["method"] == "GET"
    assert request_log.fields["status_code"] == 200
    app_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name == "bookview"
    )
    assert "do-not-log-this" not in app_logs


def test_valid_incoming_request_id_is_propagated(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    request_id = "edge-proxy-request-123"

    response = client.get(
        "/api/me",
        headers={"X-Request-ID": request_id},
    )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == request_id


def test_agent_principal_capability_is_signed_scoped_and_request_bound(monkeypatch):
    monkeypatch.setenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32)
    token = issue_principal_capability("reader-1", False, "request-1")

    principal = verify_principal_capability(token, "request-1", "catalog:search")

    assert principal["member_id"] == "reader-1"
    assert principal["is_guest"] is False
    with pytest.raises(DelegationError):
        verify_principal_capability(token, "request-2", "catalog:search")
    with pytest.raises(DelegationError):
        verify_principal_capability(token, "request-1", "books:write")
    with pytest.raises(DelegationError):
        verify_principal_capability(token[:-1] + ("A" if token[-1] != "A" else "B"), "request-1", "catalog:search")


def test_health_check_returns_request_id_without_request_log(
    monkeypatch, tmp_path, caplog
):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")

    with client:
        response = client.get("/health")

    assert response.status_code == 200
    assert len(response.headers["X-Request-ID"]) == 32
    assert not any(
        getattr(record, "event", None) == "http.request.completed"
        and record.fields.get("route") == "/health"
        for record in caplog.records
        if record.name == "bookview"
    )


def test_unhandled_exception_returns_correlatable_generic_error(
    monkeypatch, tmp_path, caplog, capsys
):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")
    path = "/_test/logging-failure"

    def fail_request():
        sensitive_value = "private failure payload"
        raise RuntimeError(sensitive_value)

    app.add_api_route(path, fail_request, methods=["GET"], include_in_schema=False)
    test_route = next(
        route for route in app.router.routes if getattr(route, "path", None) == path
    )
    try:
        with TestClient(
            app,
            base_url="https://testserver",
            raise_server_exceptions=False,
        ) as failing_client:
            response = failing_client.get(path)
    finally:
        app.router.routes.remove(test_route)

    assert response.status_code == 500
    request_id = response.headers["X-Request-ID"]
    assert len(request_id) == 32
    exception_log = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "http.request.exception"
    )
    assert exception_log.fields["request_id"] == request_id
    assert exception_log.fields["exception_type"] == "RuntimeError"
    assert "private failure payload" not in capsys.readouterr().out


def test_book_creation_log_omits_book_metadata(monkeypatch, tmp_path, caplog):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")

    with client:
        response = client.post(
            "/api/books",
            json={
                "title": "Private family book title",
                "authors": ["Private family author"],
                "categories": ["Family"],
            },
        )

    assert response.status_code == 201
    created_log = next(
        record for record in caplog.records
        if getattr(record, "event", None) == "book.created"
    )
    assert created_log.fields["resource_id"] == response.json()["id"]
    assert created_log.fields["actor_id"] == "authentik-user"
    assert "title" not in created_log.fields
    app_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name == "bookview"
    )
    assert "Private family book title" not in app_logs
    assert "Private family author" not in app_logs


def test_app_startup_creates_missing_database_parent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    database_path = tmp_path / "not-created-yet" / "nested" / "bookview.sqlite3"
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", "not-created-yet/nested/bookview.sqlite3")
    assert not database_path.parent.exists()

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert database_path.is_file()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == store.SCHEMA_VERSION
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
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


def test_demo_ui_and_current_user(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        page = client.get("/")
        prompt = client.get("/book-import-prompt")
        current_user = client.get("/api/me")

    assert page.status_code == 200
    assert "记录家里的每一本书，每一次阅读，和故事" in page.text
    assert "把喜欢的书" not in page.text
    assert "我们的书架" not in page.text
    assert 'id="category-pills"' not in page.text
    assert 'id="add-category-nav"' in page.text
    assert 'id="book-pagination"' in page.text
    assert 'id="books-view-toggle"' in page.text
    assert 'id="stories-view-toggle"' in page.text
    assert 'id="story-feed"' in page.text
    assert "/api/reading-stories" in page.text
    assert 'id="account-menu"' in page.text
    assert 'id="theme-menu"' in page.text
    assert 'href="/auth/logout"' in page.text
    assert 'data-theme-option="sage"' in page.text
    assert 'data-theme-option="lamp"' in page.text
    assert ">豆沙</button>" in page.text
    assert ">台灯</button>" in page.text
    assert 'id="theme-toggle"' not in page.text
    assert prompt.status_code == 200
    assert '"books"' in prompt.text
    assert '"authors"' in prompt.text
    assert '"douban_url"' in prompt.text
    assert '"cover_image_url"' in prompt.text
    assert "少于 200 字" in prompt.text
    assert "先逐本转录封面，再搜索" in prompt.text
    assert "实际打开豆瓣页面" in prompt.text
    assert "严禁根据记忆、搜索摘要或猜测的 subject 号填写链接" in prompt.text
    assert "现存分类" in prompt.text
    assert '"历史"' in prompt.text
    assert "{{AVAILABLE_CATEGORIES_JSON}}" not in prompt.text
    assert '"isbn"' in prompt.text
    assert '"sharing_level"' in prompt.text
    assert '"guest"' in prompt.text
    assert '"series_name"' not in prompt.text
    assert 'id="book-detail-view"' in page.text
    assert 'id="back-to-shelf"' in page.text
    assert 'id="delete-book" class="delete-book-button" data-family-only' in page.text
    assert 'id="delete-book-dialog" class="delete-book-dialog" data-family-only' in page.text
    assert "家人阅读故事" in page.text
    assert '<dialog id="detail-dialog">' not in page.text
    assert 'id="batch-import"' not in page.text
    assert 'id="single-entry-tab"' in page.text
    assert 'id="batch-entry-tab"' in page.text
    assert 'id="batch-entry-panel"' in page.text
    assert 'id="book-motion"' in page.text
    assert 'id="book-motion"' in page.text
    assert "book-motion-hand" not in page.text
    assert "prefers-reduced-motion: reduce" in page.text
    assert 'id="batch-import-dialog"' not in page.text
    assert "家人阅读故事" in page.text
    assert "买书故事" in page.text
    assert "阅读完毕" in page.text
    assert 'id="reading-footprint-form"' in page.text
    assert 'id="isbn"' not in page.text
    assert "权威书评" not in page.text
    assert current_user.json() == {
        "sub": "authentik-user",
        "name": "Reader",
        "email": "reader@example.com",
        "guest": False,
    }
    app.dependency_overrides.clear()


def test_book_metadata_is_minimal_and_deduplicated_by_title_and_authors(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    description = "书" * 199
    with client:
        created = client.post(
            "/api/books",
            json={
                "title": "The Hobbit",
                "authors": ["J. R. R. Tolkien"],
                "categories": ["小说", "奇幻文学"],
                "description": description,
                "douban_url": "https://book.douban.com/subject/12345678/",
            },
        )
        assert created.status_code == 201
        book = created.json()
        assert book["authors"] == ["J. R. R. Tolkien"]
        assert book["categories"] == ["小说", "奇幻文学"]
        assert book["description"] == description
        assert book["douban_url"] == "https://book.douban.com/subject/12345678/"
        assert set(book) == {
            "id", "title", "authors", "categories", "description", "douban_url",
            "cover_image_url", "sharing_level", "created_at",
        }
        assert book["sharing_level"] == "guest"
        assert client.get("/api/categories").json() == [
            "历史", "心理学", "小说", "经济学", "散文", "自传", "工具", "百科", "科普", "奇幻文学"
        ]
        assert client.get("/api/books", params={"category": "奇幻文学"}).json()[0]["id"] == book["id"]
        updated = client.patch(
            f"/api/books/{book['id']}",
            json={"categories": ["小说", "奇幻文学", "历史"]},
        )
        assert updated.status_code == 200
        assert updated.json()["categories"] == ["小说", "奇幻文学", "历史"]
        douban_updated = client.patch(
            f"/api/books/{book['id']}",
            json={"douban_url": "https://book.douban.com/subject/23456789/"},
        )
        assert douban_updated.status_code == 200
        assert douban_updated.json()["douban_url"] == "https://book.douban.com/subject/23456789/"
        douban_cleared = client.patch(
            f"/api/books/{book['id']}",
            json={"douban_url": ""},
        )
        assert douban_cleared.status_code == 200
        assert douban_cleared.json()["douban_url"] == ""
        duplicate = client.post(
            "/api/books",
            json={"title": "The Hobbit", "authors": ["J. R. R. Tolkien"]},
        )
        too_long = client.post(
            "/api/books",
            json={"title": "Too long", "description": "书" * 200},
        )
        obsolete = client.post(
            "/api/books",
            json={"title": "Obsolete", "isbn": "9780306406157"},
        )
        invalid_douban = client.post(
            "/api/books",
            json={"title": "Invalid Douban", "douban_url": "https://example.org/book"},
        )
    assert duplicate.status_code == 409
    assert too_long.status_code == 422
    assert obsolete.status_code == 422
    assert invalid_douban.status_code == 422
    app.dependency_overrides.clear()


def test_delete_book_removes_footprints_and_managed_cover(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    with client:
        book = client.post("/api/books", json={"title": "Wrong import"}).json()
        footprint = client.post(
            f"/api/books/{book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "A story to cascade with the book",
            },
        )
        assert footprint.status_code == 201
        store.save_book_cover(database_path, book["id"], b"cover bytes", ".png")
        cover_path, _ = store.get_book_cover(database_path, book["id"])
        assert cover_path.is_file()

        deleted = client.delete(f"/api/books/{book['id']}")
        missing_book = client.get(f"/api/books/{book['id']}")
        missing_stories = client.get(f"/api/books/{book['id']}/reading-footprints")
        repeated_delete = client.delete(f"/api/books/{book['id']}")

    assert deleted.status_code == 200
    assert deleted.json() == {"id": book["id"], "deleted": True}
    assert missing_book.status_code == 404
    assert missing_stories.status_code == 404
    assert repeated_delete.status_code == 404
    assert not cover_path.exists()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM books").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM reading_footprints").fetchone()[0] == 0
    app.dependency_overrides.clear()



def test_custom_categories_can_be_added_and_are_persistent(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        created = client.post("/api/categories", json={"name": "  奇幻文学 "})
        duplicate = client.post("/api/categories", json={"name": "奇幻文学"})
        categories = client.get("/api/categories")
        prompt = client.get("/book-import-prompt")
        blank = client.post("/api/categories", json={"name": "   "})

    assert created.status_code == 201
    assert created.json()[-1] == "奇幻文学"
    assert duplicate.status_code == 201
    assert duplicate.json().count("奇幻文学") == 1
    assert categories.json().count("奇幻文学") == 1
    assert '"奇幻文学"' in prompt.text
    assert blank.status_code == 422
    with sqlite3.connect(tmp_path / "bookview.sqlite3") as connection:
        assert connection.execute(
            "SELECT name FROM catalog_categories WHERE name = ?", ("奇幻文学",)
        ).fetchone() == ("奇幻文学",)
    app.dependency_overrides.clear()


def test_category_delete_replaces_book_categories_and_stays_deleted(
    monkeypatch, tmp_path
):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        first = client.post(
            "/api/books",
            json={"title": "Category merge one", "categories": ["历史", "小说"]},
        ).json()
        second = client.post(
            "/api/books",
            json={"title": "Category merge two", "categories": ["历史", "自传"]},
        ).json()
        deleted = client.request(
            "DELETE",
            "/api/categories",
            json={"name": "历史", "replacement": "小说"},
        )
        first_after = client.get(f"/api/books/{first['id']}")
        second_after = client.get(f"/api/books/{second['id']}")
        categories = client.get("/api/categories")
        same_category = client.request(
            "DELETE",
            "/api/categories",
            json={"name": "小说", "replacement": "小说"},
        )
        unknown_replacement = client.request(
            "DELETE",
            "/api/categories",
            json={"name": "自传", "replacement": "不存在"},
        )

    assert deleted.status_code == 200
    assert "历史" not in deleted.json()
    assert first_after.json()["categories"] == ["小说"]
    assert second_after.json()["categories"] == ["小说", "自传"]
    assert "历史" not in categories.json()
    assert same_category.status_code == 422
    assert unknown_replacement.status_code == 422
    store.initialize_store(tmp_path / "bookview.sqlite3")
    assert "历史" not in store.list_categories(tmp_path / "bookview.sqlite3")
    app.dependency_overrides.clear()


def test_book_list_supports_offset_for_shelf_pagination(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    books = {}
    with client:
        for title in ("A Book", "B Book", "C Book"):
            response = client.post("/api/books", json={"title": title})
            assert response.status_code == 201
            books[title] = response.json()
        with sqlite3.connect(tmp_path / "bookview.sqlite3") as connection:
            for title, created_at in (
                ("A Book", "2024-01-01T00:00:00Z"),
                ("B Book", "2024-01-02T00:00:00Z"),
                ("C Book", "2024-01-03T00:00:00Z"),
            ):
                connection.execute(
                    "UPDATE books SET created_at = ? WHERE id = ?",
                    (created_at, books[title]["id"]),
                )
        first_page = client.get("/api/books", params={"limit": 2, "offset": 0})
        second_page = client.get("/api/books", params={"limit": 2, "offset": 2})
        invalid_offset = client.get("/api/books", params={"offset": -1})

    assert [book["title"] for book in first_page.json()] == ["C Book", "B Book"]
    assert [book["title"] for book in second_page.json()] == ["A Book"]
    assert invalid_offset.status_code == 422
    app.dependency_overrides.clear()


def test_book_list_prioritizes_member_reading_then_recent_shelf_time(
    monkeypatch, tmp_path
):
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    with client:
        books = {
            title: client.post("/api/books", json={"title": title}).json()
            for title in (
                "Reading older",
                "Reading newer",
                "Finished",
                "Other member reading",
                "Unread",
            )
        }
        with sqlite3.connect(database_path) as connection:
            for title, created_at in (
                ("Reading older", "2024-01-01T00:00:00Z"),
                ("Reading newer", "2024-01-03T00:00:00Z"),
                ("Finished", "2024-01-05T00:00:00Z"),
                ("Other member reading", "2024-01-06T00:00:00Z"),
                ("Unread", "2024-01-04T00:00:00Z"),
            ):
                connection.execute(
                    "UPDATE books SET created_at = ? WHERE id = ?",
                    (created_at, books[title]["id"]),
                )

        for event_type, occurred_on in (
            ("started", "2024-01-01"),
            ("finished", "2024-01-02"),
        ):
            store.create_reading_footprint(
                database_path,
                books["Finished"]["id"],
                "authentik-user",
                "Reader",
                {"event_type": event_type, "occurred_on": occurred_on},
            )
        store.create_reading_footprint(
            database_path,
            books["Reading older"]["id"],
            "authentik-user",
            "Reader",
            {"event_type": "started", "occurred_on": "2024-01-03"},
        )
        store.create_reading_footprint(
            database_path,
            books["Reading newer"]["id"],
            "authentik-user",
            "Reader",
            {"event_type": "started", "occurred_on": "2024-01-04"},
        )
        store.create_reading_footprint(
            database_path,
            books["Other member reading"]["id"],
            "another-member",
            "Another reader",
            {"event_type": "started", "occurred_on": "2024-01-05"},
        )
        response = client.get("/api/books")

    assert response.status_code == 200
    assert [book["title"] for book in response.json()] == [
        "Reading newer",
        "Reading older",
        "Other member reading",
        "Finished",
        "Unread",
    ]
    app.dependency_overrides.clear()


def test_book_update_enforces_duplicate_identity(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        first = client.post("/api/books", json={"title": "First", "authors": ["Author"]})
        second = client.post("/api/books", json={"title": "Second"})
        conflict = client.patch(
            f"/api/books/{second.json()['id']}",
            json={"title": "First", "authors": ["Author"]},
        )
        updated = client.patch(
            f"/api/books/{second.json()['id']}",
            json={"description": "A concise description."},
        )
    assert first.status_code == 201
    assert second.status_code == 201
    assert conflict.status_code == 409
    assert updated.status_code == 200
    assert updated.json()["description"] == "A concise description."
    app.dependency_overrides.clear()


def test_batch_book_import_downloads_cover_and_skips_duplicates(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    png_data = b"\x89PNG\r\n\x1a\nbookview-test-image"
    monkeypatch.setattr(
        main_module, "_download_cover_image", lambda url: (png_data, ".png")
    )
    batch = {
        "books": [
            {
                "book_payload": {
                    "title": "Batch Import Book",
                    "categories": ["历史"],
                    "authors": ["Batch Author"],
                    "description": "A concise [citation:11] description.",
                    "douban_url": "https://book.douban.com/subject/12345678/",
                    "cover_image_url": "https://img1.doubanio.com/view/subject/l/public/example.jpg",
                },
            },
            {
                "book_payload": {
                    "title": "Batch Import Book",
                    "authors": ["Batch Author"],
                },
            },
        ]
    }

    with client:
        preview = client.post("/api/books/import/preview", json=batch)
        imported = client.post("/api/books/import", json=batch)
        repeated = client.post("/api/books/import", json=batch)
        invalid = client.post(
            "/api/books/import/preview",
            json={"books": [{
                "title": "Invalid cover",
                "cover_image_url": "https://example.org/cover.jpg",
            }]},
        )

    assert preview.status_code == 200
    assert preview.json()["results"][0]["already_exists"] is False
    assert preview.json()["results"][0]["has_cover"] is True
    assert preview.json()["results"][1]["duplicate_in_file"] is True
    assert imported.status_code == 200
    result = imported.json()
    assert (result["total"], result["imported"], result["skipped"]) == (2, 1, 1)
    assert [item["status"] for item in result["results"]] == ["imported", "skipped"]
    assert result["results"][0]["cover_warning"] == ""
    imported_book = store.get_book(
        tmp_path / "bookview.sqlite3", result["results"][0]["book_id"]
    )
    assert imported_book["authors"] == ["Batch Author"]
    assert imported_book["description"] == "A concise description."
    assert imported_book["douban_url"] == "https://book.douban.com/subject/12345678/"
    assert imported_book["sharing_level"] == "guest"
    with sqlite3.connect(tmp_path / "bookview.sqlite3") as connection:
        stored_description = connection.execute(
            "SELECT description FROM books WHERE id = ?", (imported_book["id"],)
        ).fetchone()[0]
        connection.execute(
            "UPDATE books SET description = ? WHERE id = ?",
            ("Legacy description [citation: 11].", imported_book["id"]),
        )
    assert stored_description == "A concise description."
    legacy_book_response = client.get(f"/api/books/{imported_book['id']}")
    assert legacy_book_response.json()["description"] == "Legacy description."
    cover = client.get(imported_book["cover_image_url"])
    assert cover.status_code == 200
    assert cover.content == png_data
    assert repeated.json()["imported"] == 0
    assert repeated.json()["skipped"] == 2
    assert invalid.status_code == 422
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "book_title,tanshu_title",
    [
        (
            "The Hobbit: An Unexpected Journey",
            "ＴＨＥ　ＨＯＢＢＩＴ — an unexpected journey",
        ),
        ("三体（第一部）", "三体 - 第一部"),
    ],
)
def test_batch_book_import_uses_isbn_api_and_keeps_isbn_transient(
    monkeypatch, tmp_path, caplog, book_title, tanshu_title
):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")
    monkeypatch.setenv("BOOKVIEW_TANSHU_API_KEY", "test-api-key")
    requests = []
    image = b"\xff\xd8\xffbookview-test-image"

    def respond(request):
        requests.append(request)
        if request.url.host == "api.tanshuapi.com":
            assert request.url.params["key"] == "test-api-key"
            assert request.url.params["isbn"] == "9780306406157"
            return httpx.Response(
                200,
                json={
                    "code": 1,
                    "data": {
                        "title": tanshu_title,
                        "isbn": "9780306406157",
                        "img": "http://static.tanshuapi.com/isbn/202210/cover.jpg",
                    },
                },
            )
        assert request.url.host == "static.tanshuapi.com"
        assert request.url.scheme == "https"
        assert request.headers["referer"] == main_module.TANSHU_IMAGE_REFERER
        return httpx.Response(
            200, headers={"content-type": "image/jpeg"}, content=image
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(respond), **kwargs
        ),
    )
    batch = {
        "books": [{
            "title": book_title,
            "authors": ["Cover Author"],
            "isbn": "0-306-40615-2",
        }]
    }

    with client:
        preview = client.post("/api/books/import/preview", json=batch)
        assert requests == []
        imported = client.post("/api/books/import", json=batch)
        repeated = client.post("/api/books/import", json=batch)
        book = store.get_book(
            tmp_path / "bookview.sqlite3", imported.json()["results"][0]["book_id"]
        )
        downloaded = client.get(book["cover_image_url"])

    assert preview.status_code == 200
    assert preview.json()["results"][0]["cover_lookup_pending"] is True
    assert imported.status_code == 200
    result = imported.json()["results"][0]
    assert result["cover_warning"] == ""
    assert result["title"] == book_title
    assert repeated.json()["skipped"] == 1
    assert len(requests) == 2
    assert "isbn" not in book
    assert book["cover_image_url"].startswith("/api/books/")
    assert downloaded.status_code == 200
    assert downloaded.content == image
    assert "tanshu_cover_lookup_start" in caplog.text
    assert "cover_download_success source=探数图片服务" in caplog.text
    assert "test-api-key" not in caplog.text
    assert "9780306406157" not in caplog.text
    with sqlite3.connect(tmp_path / "bookview.sqlite3") as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(books)")
        }
    assert "isbn" not in columns
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "tanshu_title,expected_warning",
    [
        ("1984", "探数返回的书名与导入书名不一致，已跳过封面。"),
        (None, "探数未返回可核对的书名，已跳过封面。"),
        ("  \t　 ", "探数未返回可核对的书名，已跳过封面。"),
    ],
)
def test_batch_book_import_skips_tanshu_cover_when_title_is_unverified(
    monkeypatch, tmp_path, tanshu_title, expected_warning
):
    client = _authenticated_client(monkeypatch, tmp_path)
    monkeypatch.setenv("BOOKVIEW_TANSHU_API_KEY", "test-api-key")
    requests = []
    real_client = httpx.Client

    def respond(request):
        requests.append(request)
        if request.url.host == "api.tanshuapi.com":
            return httpx.Response(
                200,
                json={
                    "code": 1,
                    "data": {
                        "title": tanshu_title,
                        "isbn": "9780306406157",
                        "img": "http://static1.showapi.com/app2/isbn/43/cover.jpg",
                    },
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "image/jpeg"},
            content=b"\xff\xd8\xffbookview-test-image",
        )

    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(respond), **kwargs
        ),
    )
    deepseek_title = "动物农场"
    batch = {
        "books": [{
            "title": deepseek_title,
            "authors": ["George Orwell"],
            "categories": ["小说"],
            "description": "保留导入时提供的简介。",
            "douban_url": "https://book.douban.com/subject/12345678/",
            "isbn": "9780306406157",
        }]
    }

    with client:
        imported = client.post("/api/books/import", json=batch)

    assert imported.status_code == 200
    result = imported.json()["results"][0]
    assert result["status"] == "imported"
    assert result["title"] == deepseek_title
    assert result["cover_warning"] == expected_warning
    assert len(requests) == 1
    book = store.get_book(
        tmp_path / "bookview.sqlite3", result["book_id"]
    )
    assert book["title"] == deepseek_title
    assert book["authors"] == ["George Orwell"]
    assert book["categories"] == ["小说"]
    assert book["description"] == "保留导入时提供的简介。"
    assert book["douban_url"] == "https://book.douban.com/subject/12345678/"
    assert book["cover_image_url"] == ""
    app.dependency_overrides.clear()


def test_batch_book_import_keeps_empty_cover_when_isbn_lookup_fails(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    monkeypatch.setenv("BOOKVIEW_TANSHU_API_KEY", "test-api-key")
    real_client = httpx.Client
    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(
                    200,
                    json={
                        "code": 1,
                        "data": {
                            "title": "Book Without Provider Cover",
                            "isbn": "9780306406157",
                            "img": "",
                        },
                    },
                )
            ),
            **kwargs,
        ),
    )
    with client:
        imported = client.post(
            "/api/books/import",
            json={
                "books": [{
                    "title": "Book Without Provider Cover",
                    "isbn": "9780306406157",
                }]
            },
        )

    assert imported.status_code == 200
    result = imported.json()["results"][0]
    assert result["status"] == "imported"
    assert result["cover_warning"] == "ISBN 服务没有返回封面图片。"
    book = store.get_book(tmp_path / "bookview.sqlite3", result["book_id"])
    assert book["cover_image_url"] == ""
    app.dependency_overrides.clear()


def test_batch_book_import_keeps_empty_cover_when_isbn_api_fails(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    monkeypatch.setenv("BOOKVIEW_TANSHU_API_KEY", "test-api-key")
    real_client = httpx.Client
    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(503, text="service unavailable")
            ),
            **kwargs,
        ),
    )
    with client:
        imported = client.post(
            "/api/books/import",
            json={
                "books": [{
                    "title": "Book with ISBN API Error",
                    "isbn": "9780306406157",
                }]
            },
        )

    assert imported.status_code == 200
    result = imported.json()["results"][0]
    assert result["status"] == "imported"
    assert result["cover_warning"] == "ISBN 封面查询失败。"
    book = store.get_book(tmp_path / "bookview.sqlite3", result["book_id"])
    assert book["cover_image_url"] == ""
    app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/isbn/cover.jpg",
        "https://static1.showapi.com/not-isbn/cover.jpg",
        "https://static2.showapi.com/app2/isbn/cover.jpg",
    ],
)
def test_tanshu_cover_download_rejects_untrusted_hosts(url):
    with pytest.raises(main_module.CoverDownloadError, match="不属于允许的探数图片服务"):
        main_module._download_tanshu_cover_image(url)


def test_tanshu_cover_download_accepts_showapi_cdn_urls(monkeypatch):
    real_client = httpx.Client
    requests = []
    image = b"\x89PNG\r\n\x1a\nvalid-image"

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200, headers={"content-type": "image/png"}, content=image
        )

    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(respond), **kwargs
        ),
    )
    content, suffix = main_module._download_tanshu_cover_image(
        "http://static1.showapi.com/app2/isbn/43/cover.png"
    )

    assert (content, suffix) == (image, ".png")
    assert len(requests) == 1
    assert requests[0].url.scheme == "https"
    assert requests[0].url.host == "static1.showapi.com"
    assert "referer" not in requests[0].headers


@pytest.mark.parametrize(
    "image_bytes,expected_cover_type,expected_warning",
    [
        (
            base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j42kAAAAASUVORK5CYII="
            ),
            "image/png",
            "",
        ),
        (
            b"<html>not an image</html>",
            "",
            "封面图片格式不受支持。",
        ),
    ],
)
def test_tanshu_import_uses_image_signature_when_content_type_disagrees(
    monkeypatch, tmp_path, image_bytes, expected_cover_type, expected_warning
):
    client = _authenticated_client(monkeypatch, tmp_path)
    monkeypatch.setenv("BOOKVIEW_TANSHU_API_KEY", "test-api-key")
    image_requests = []
    real_client = httpx.Client

    def respond(request):
        if request.url.host == "api.tanshuapi.com":
            return httpx.Response(
                200,
                json={
                    "code": 1,
                    "data": {
                        "title": "Signature Test Book",
                        "isbn": "9780306406157",
                        "img": "http://static1.showapi.com/app2/isbn/43/cover.jpg",
                    },
                },
            )
        assert request.url.host == "static1.showapi.com"
        image_requests.append(request)
        return httpx.Response(
            200, headers={"content-type": "image/jpeg"}, content=image_bytes
        )

    monkeypatch.setattr(
        main_module.httpx,
        "Client",
        lambda *args, **kwargs: real_client(
            transport=httpx.MockTransport(respond), **kwargs
        ),
    )
    with client:
        imported = client.post(
            "/api/books/import",
            json={
                "books": [{
                    "title": "Signature Test Book",
                    "authors": ["Cover Author"],
                    "isbn": "9780306406157",
                }]
            },
        )
        result = imported.json()["results"][0]
        book = store.get_book(
            tmp_path / "bookview.sqlite3", result["book_id"]
        )
        cover = (
            client.get(book["cover_image_url"])
            if book["cover_image_url"]
            else None
        )

    assert imported.status_code == 200
    assert result["status"] == "imported"
    assert result["cover_warning"] == expected_warning
    assert len(image_requests) == 1
    if expected_cover_type:
        assert book["cover_image_url"].startswith("/api/books/")
        assert cover is not None
        assert cover.status_code == 200
        assert cover.headers["content-type"] == expected_cover_type
        assert cover.content == image_bytes
        cover_files = list((tmp_path / "covers").iterdir())
        assert len(cover_files) == 1
        assert cover_files[0].suffix == ".png"
    else:
        assert book["cover_image_url"] == ""
        assert cover is None
        cover_directory = tmp_path / "covers"
        assert not cover_directory.exists() or not list(cover_directory.iterdir())
    app.dependency_overrides.clear()


def test_cover_download_validates_redirect_and_image_response(monkeypatch):
    real_client = httpx.Client
    image = b"\x89PNG\r\n\x1a\nvalid-image"
    image_url = "https://img1.doubanio.com/view/subject/l/public/example.png"

    with monkeypatch.context() as patch:
        patch.setattr(
            main_module.httpx,
            "Client",
            lambda *args, **kwargs: real_client(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200, headers={"content-type": "image/png"}, content=image
                    )
                ),
                **kwargs,
            ),
        )
        content, suffix = main_module._download_cover_image(image_url)
    assert (content, suffix) == (image, ".png")

    requests = []

    def redirect_outside_allowlist(request):
        requests.append(str(request.url))
        return httpx.Response(
            302, headers={"location": "https://example.org/cover.png"}
        )

    with monkeypatch.context() as patch:
        patch.setattr(
            main_module.httpx,
            "Client",
            lambda *args, **kwargs: real_client(
                transport=httpx.MockTransport(redirect_outside_allowlist), **kwargs
            ),
        )
        with pytest.raises(main_module.CoverDownloadError, match="跳转到了不允许"):
            main_module._download_cover_image(image_url)
    assert requests == [image_url]

    with monkeypatch.context() as patch:
        patch.setattr(
            main_module.httpx,
            "Client",
            lambda *args, **kwargs: real_client(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200,
                        headers={"content-type": "image/png"},
                        content=b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024),
                    )
                ),
                **kwargs,
            ),
        )
        with pytest.raises(main_module.CoverDownloadError, match="超过 5 MiB"):
            main_module._download_cover_image(image_url)


def test_batch_import_reports_cover_download_failure(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)

    def fail_download(url):
        raise main_module.CoverDownloadError("封面图片下载超时。")

    monkeypatch.setattr(main_module, "_download_cover_image", fail_download)
    with client:
        response = client.post(
            "/api/books/import",
            json={
                "books": [{
                    "title": "Book with unavailable cover",
                    "cover_image_url": "https://img1.doubanio.com/view/subject/l/public/example.jpg",
                }]
            },
        )

    assert response.status_code == 200
    result = response.json()["results"][0]
    assert result["status"] == "imported"
    assert result["cover_warning"] == "封面图片下载超时。"
    assert result["message"] == "已导入。封面图片下载超时。"
    assert result["book_id"]
    app.dependency_overrides.clear()


def test_book_cover_upload_and_removal(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        created = client.post("/api/books", json={"title": "Cover Book"})
        assert created.status_code == 201
        book_id = created.json()["id"]
        assert created.json()["cover_image_url"] == ""

        invalid_link = client.patch(
            f"/api/books/{book_id}",
            json={"cover_image_url": "javascript:alert(1)"},
        )
        assert invalid_link.status_code == 422

        oversized = client.post(
            f"/api/books/{book_id}/cover",
            files={
                "file": (
                    "large.png",
                    b"\x89PNG\r\n\x1a\n" + b"x" * (5 * 1024 * 1024),
                    "image/png",
                )
            },
        )
        assert oversized.status_code == 413

        png_data = b"\x89PNG\r\n\x1a\n" + b"bookview-test-image"
        uploaded = client.post(
            f"/api/books/{book_id}/cover",
            files={"file": ("cover.png", png_data, "image/png")},
        )
        refreshed_book = client.get(f"/api/books/{book_id}")
        assert uploaded.status_code == 200
        local_url = uploaded.json()["cover_image_url"]
        assert local_url.startswith(f"/api/books/{book_id}/cover/image?v=")
        assert "cover_image_file" not in uploaded.json()
        assert refreshed_book.json()["cover_image_url"] == local_url

        image = client.get(local_url)
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"
        assert image.headers["x-content-type-options"] == "nosniff"
        assert image.content == png_data

        cover_files = list((tmp_path / "covers").iterdir())
        assert len(cover_files) == 1

        unsupported = client.post(
            f"/api/books/{book_id}/cover",
            files={"file": ("cover.txt", b"not an image", "text/plain")},
        )
        assert unsupported.status_code == 415

        uploaded_again = client.post(
            f"/api/books/{book_id}/cover",
            files={
                "file": (
                    "replacement.png",
                    b"\x89PNG\r\n\x1a\nreplacement-cover",
                    "image/png",
                )
            },
        )
        assert uploaded_again.status_code == 200
        replacement_url = uploaded_again.json()["cover_image_url"]
        assert replacement_url != local_url
        refreshed_replacement = client.get(f"/api/books/{book_id}")
        assert refreshed_replacement.json()["cover_image_url"] == replacement_url
        replacement_image = client.get(replacement_url)
        assert replacement_image.content == b"\x89PNG\r\n\x1a\nreplacement-cover"
        deleted = client.delete(f"/api/books/{book_id}/cover")
        assert deleted.status_code == 200
        assert deleted.json()["cover_image_url"] == ""
        assert cover_files[0].exists() is False
        assert list((tmp_path / "covers").iterdir()) == []

    app.dependency_overrides.clear()


def test_cover_upload_logs_metadata_only(monkeypatch, tmp_path, caplog):
    client = _authenticated_client(monkeypatch, tmp_path)
    caplog.set_level(logging.INFO, logger="bookview")
    image = b"\x89PNG\r\n\x1a\nPRIVATE_IMAGE_CONTENT"

    with client:
        book = client.post("/api/books", json={"title": "Secret book title"}).json()
        response = client.post(
            f"/api/books/{book['id']}/cover",
            files={"file": ("family-private-name.png", image, "image/png")},
        )

    assert response.status_code == 200
    events = [
        record.event
        for record in caplog.records
        if record.name == "bookview" and hasattr(record, "event")
    ]
    assert "book.cover.upload.started" in events
    assert "book.cover.upload.completed" in events
    completed = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "book.cover.upload.completed"
    )
    assert completed.fields["resource_id"] == book["id"]
    assert completed.fields["byte_count"] == len(image)
    logged_json = "\n".join(
        JsonLogFormatter().format(record)
        for record in caplog.records
        if record.name == "bookview"
    )
    assert "Secret book title" not in logged_json
    assert "family-private-name.png" not in logged_json
    assert "PRIVATE_IMAGE_CONTENT" not in logged_json


def test_reading_footprints_capture_purchase_start_and_reflection(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        created = client.post("/api/books", json={"title": "Example Book"})
        book_id = created.json()["id"]
        purchase = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "purchase",
                "occurred_on": "2024-01-02",
                "purchase_story": "想找些灵感，也不知道怎么开始写作。",
                "sharing_level": "family",
            },
        )
        purchase_without_context = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "purchase",
                "occurred_on": "2024-01-03",
                "sharing_level": "family",
            },
        )
        started = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "started",
                "occurred_on": "2024-01-10",
                "sharing_level": "family",
            },
        )
        finished = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "finished",
                "occurred_on": "2024-01-20",
                "sharing_level": "family",
            },
        )
        finished_only_book = client.post(
            "/api/books", json={"title": "Finished-only book"}
        ).json()
        finished_only_story = client.post(
            f"/api/books/{finished_only_book['id']}/reading-footprints",
            json={
                "event_type": "finished",
                "occurred_on": "2024-01-21",
                "sharing_level": "family",
            },
        )
        reflection = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2024-02-01",
                "reflection": "把复杂的事情拆开之后，似乎就没那么难了。",
                "sharing_level": "family",
            },
        )
        invalid_reflection = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={"event_type": "reflection", "occurred_on": "2024-02-02"},
        )

        buyer = {
            "sub": "purchase-only-member",
            "email": "buyer@example.com",
            "name": "Purchase Only",
        }
        app.dependency_overrides[require_user] = lambda: buyer
        app.dependency_overrides[require_reader] = lambda: {**buyer, "guest": False}
        buyer_purchase = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "purchase",
                "occurred_on": "2024-02-02",
                "sharing_level": "family",
            },
        )
        another_member = {
            "sub": "another-family-member",
            "email": "another@example.com",
            "name": "Another Reader",
        }
        app.dependency_overrides[require_user] = lambda: another_member
        app.dependency_overrides[require_reader] = lambda: {
            **another_member, "guest": False
        }
        theirs = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2024-02-03",
                "reflection": "换个角度看问题。",
                "sharing_level": "family",
            },
        )
        catalog_books = client.get("/api/books")
        footprints = client.get(f"/api/books/{book_id}/reading-footprints")
        missing = client.get("/api/books/unknown/reading-footprints")

    assert purchase.status_code == 201
    assert purchase.json()["member_id"] == "authentik-user"
    assert purchase.json()["purchase_story"] == "想找些灵感，也不知道怎么开始写作。"
    assert purchase_without_context.status_code == 201
    assert started.status_code == 201
    assert finished.status_code == 201
    assert reflection.status_code == 201
    assert invalid_reflection.status_code == 422
    assert buyer_purchase.status_code == 201
    assert theirs.status_code == 201
    assert {item["event_type"] for item in footprints.json()} == {
        "purchase", "started", "finished", "reflection",
    }
    assert {item["member_id"] for item in footprints.json()} == {
        "authentik-user", "another-family-member", "purchase-only-member",
    }
    listed_book = next(book for book in catalog_books.json() if book["id"] == book_id)
    assert set(listed_book["read_by"]) == {"Reader", "Another Reader"}
    assert finished_only_story.status_code == 201
    finished_only_listed = next(
        book for book in catalog_books.json() if book["id"] == finished_only_book["id"]
    )
    assert finished_only_listed["read_by"] == ["Reader"]
    assert missing.status_code == 404

    app.dependency_overrides.clear()


def test_reading_story_feed_is_newest_first_searchable_and_links_books(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        first_book = client.post(
            "/api/books",
            json={"title": "First Book", "authors": ["Author One"]},
        ).json()
        second_book = client.post(
            "/api/books",
            json={"title": "Second Book", "authors": ["Author Two"]},
        ).json()
        reflection = client.post(
            f"/api/books/{first_book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "把生活里的小事也当作故事。",
            },
        ).json()
        started = client.post(
            f"/api/books/{second_book['id']}/reading-footprints",
            json={"event_type": "started", "occurred_on": "2025-01-04"},
        ).json()
        purchase = client.post(
            f"/api/books/{second_book['id']}/reading-footprints",
            json={
                "event_type": "purchase",
                "occurred_on": "2025-01-02",
                "purchase_story": "想找点灵感",
            },
        ).json()
        feed = client.get("/api/reading-stories", params={"limit": 2})
        remaining = client.get("/api/reading-stories", params={"limit": 2, "offset": 2})
        matching = client.get("/api/reading-stories", params={"query": "灵感"})

    assert feed.status_code == 200
    assert feed.json()["total"] == 3
    assert [item["id"] for item in feed.json()["items"]] == [
        purchase["id"], started["id"],
    ]
    assert feed.json()["items"][0]["book_title"] == "Second Book"
    assert feed.json()["items"][0]["book_authors"] == ["Author Two"]
    assert remaining.json()["items"][0]["id"] == reflection["id"]
    assert matching.json()["total"] == 1
    assert matching.json()["items"][0]["id"] == purchase["id"]
    app.dependency_overrides.clear()


def test_story_discussions_likes_and_burn_after_read_notifications(monkeypatch, tmp_path):
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ALLOWED_USERS",
        "reader@example.com,other@example.com,new@example.com",
    )
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    other_member = {
        "sub": "other-member",
        "email": "other@example.com",
        "name": "Other Reader",
    }
    new_member = {
        "sub": "new-member",
        "email": "new@example.com",
        "name": "New Reader",
    }
    store.initialize_store(database_path)
    store.register_member(database_path, "authentik-user", "reader@example.com", "Reader")
    store.register_member(database_path, "other-member", "other@example.com", "Other Reader")
    store.register_member(database_path, "third-member", "third@example.com", "Third Reader")
    with client:
        book = client.post("/api/books", json={"title": "Shared story"}).json()
        story = client.post(
            f"/api/books/{book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "A story for the family.",
                "sharing_level": "family",
            },
        ).json()
        assert client.get("/api/messages/count").json() == {"count": 0}

        app.dependency_overrides[require_user] = lambda: new_member
        app.dependency_overrides[require_reader] = lambda: {
            **new_member,
            "guest": False,
        }
        new_member_message = client.get("/api/messages")
        assert client.get("/api/messages/count").json() == {"count": 1}
        new_member_clear = client.post(
            "/api/messages/clear",
            json={"notification_ids": [item["id"] for item in new_member_message.json()]},
        )
        app.dependency_overrides[require_user] = lambda: other_member
        app.dependency_overrides[require_reader] = lambda: {
            **other_member,
            "guest": False,
        }
        assert client.get("/api/messages/count").json() == {"count": 1}
        shared_message = client.get("/api/messages")
        assert client.get("/api/messages/count").json() == {"count": 1}
        shared_clear = client.post(
            "/api/messages/clear",
            json={"notification_ids": [item["id"] for item in shared_message.json()]},
        )
        assert client.get("/api/messages/count").json() == {"count": 0}
        story_like = client.put(f"/api/reading-stories/{story['id']}/like")
        duplicate_like = client.put(f"/api/reading-stories/{story['id']}/like")
        comment = client.post(
            f"/api/reading-stories/{story['id']}/comments",
            json={"body": "I enjoyed this story."},
        )

        app.dependency_overrides[require_user] = lambda: {
            "sub": "authentik-user",
            "email": "reader@example.com",
            "name": "Reader",
        }
        app.dependency_overrides[require_reader] = lambda: {
            "sub": "authentik-user",
            "email": "reader@example.com",
            "name": "Reader",
            "guest": False,
        }
        author_messages = client.get("/api/messages")
        author_clear = client.post(
            "/api/messages/clear",
            json={"notification_ids": [item["id"] for item in author_messages.json()]},
        )
        reply = client.post(
            f"/api/reading-stories/{story['id']}/comments",
            json={
                "body": "Thanks for reading!",
                "parent_comment_id": comment.json()["id"],
            },
        )
        comment_like = client.put(
            f"/api/reading-comments/{comment.json()['id']}/like"
        )

        app.dependency_overrides[require_user] = lambda: other_member
        app.dependency_overrides[require_reader] = lambda: {
            **other_member,
            "guest": False,
        }
        discussion = client.get(
            f"/api/reading-stories/{story['id']}/comments"
        )
        commenter_messages = client.get("/api/messages")
        commenter_clear = client.post(
            "/api/messages/clear",
            json={"notification_ids": [item["id"] for item in commenter_messages.json()]},
        )
        burned_messages = client.get("/api/messages")

    assert shared_message.status_code == 200
    assert [item["event_type"] for item in shared_message.json()] == ["story_shared"]
    assert [item["event_type"] for item in new_member_message.json()] == ["story_shared"]
    assert new_member_clear.json() == {"deleted": 1}
    assert shared_clear.json() == {"deleted": 1}
    assert shared_message.json()[0]["story_preview"] == "A story for the family."
    assert story_like.json() == duplicate_like.json() == {"liked": True}
    assert comment.status_code == 201
    assert [item["event_type"] for item in author_messages.json()] == [
        "story_liked",
        "story_commented",
    ]
    assert author_messages.json()[0]["book_title"] == "Shared story"
    assert author_messages.json()[0]["story_preview"] == "A story for the family."
    assert author_clear.json() == {"deleted": 2}
    assert reply.status_code == 201
    assert comment_like.json() == {"liked": True}
    assert discussion.status_code == 200
    assert discussion.json()[0]["body"] == "I enjoyed this story."
    assert discussion.json()[0]["like_count"] == 1
    assert discussion.json()[0]["replies"][0]["body"] == "Thanks for reading!"
    assert [item["event_type"] for item in commenter_messages.json()] == [
        "comment_replied",
        "comment_liked",
    ]
    assert commenter_clear.json() == {"deleted": 2}
    assert burned_messages.json() == []
    assert store.count_notifications(database_path, "other@example.com") == 0
    app.dependency_overrides.clear()


def test_annual_statistics_and_category_distribution_respect_visibility(
    monkeypatch, tmp_path
):
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    store.initialize_store(database_path)
    store.register_member(database_path, "authentik-user", "reader@example.com", "Reader")
    store.register_member(database_path, "other-member", "other@example.com", "Other Reader")
    family_book = store.create_book(
        database_path,
        {
            "title": "Family book",
            "authors": [],
            "categories": ["历史", "小说"],
            "sharing_level": "family",
        },
    )
    second_family_book = store.create_book(
        database_path,
        {
            "title": "Second family book",
            "authors": [],
            "categories": ["小说"],
            "sharing_level": "family",
        },
    )
    guest_book = store.create_book(
        database_path,
        {
            "title": "Guest book",
            "authors": [],
            "categories": ["访客分类"],
            "sharing_level": "guest",
        },
    )
    own_story = store.create_reading_footprint(
        database_path,
        family_book["id"],
        "authentik-user",
        "Reader",
        {"event_type": "finished", "occurred_on": "2025-02-01", "sharing_level": "family"},
    )
    duplicate_book_read = store.create_reading_footprint(
        database_path,
        family_book["id"],
        "authentik-user",
        "Reader",
        {"event_type": "finished", "occurred_on": "2025-03-01", "sharing_level": "family"},
    )
    third_own_story = store.create_reading_footprint(
        database_path,
        family_book["id"],
        "authentik-user",
        "Reader",
        {"event_type": "reflection", "occurred_on": "2025-03-02", "sharing_level": "family"},
    )
    other_story = store.create_reading_footprint(
        database_path,
        second_family_book["id"],
        "other-member",
        "Other Reader",
        {"event_type": "reflection", "occurred_on": "2025-03-03", "sharing_level": "family"},
    )
    second_other_story = store.create_reading_footprint(
        database_path,
        second_family_book["id"],
        "other-member",
        "Other Reader",
        {"event_type": "reflection", "occurred_on": "2025-03-04", "sharing_level": "family"},
    )
    third_other_story = store.create_reading_footprint(
        database_path,
        second_family_book["id"],
        "other-member",
        "Other Reader",
        {"event_type": "reflection", "occurred_on": "2025-03-05", "sharing_level": "family"},
    )
    other_private_story = store.create_reading_footprint(
        database_path,
        guest_book["id"],
        "other-member",
        "Other Reader",
        {"event_type": "finished", "occurred_on": "2025-03-03", "sharing_level": "self"},
    )
    other_comment = store.create_story_comment(
        database_path, own_story["id"], "other-member", "Other Reader", "A comment."
    )
    own_reply = store.create_story_comment(
        database_path,
        own_story["id"],
        "authentik-user",
        "Reader",
        "A reply.",
        other_comment["id"],
    )
    own_comment_on_other_story = store.create_story_comment(
        database_path,
        other_story["id"],
        "authentik-user",
        "Reader",
        "A comment on another member's story.",
    )
    store.set_story_like(
        database_path, own_story["id"], "other-member", "Other Reader", True
    )
    store.set_story_like(
        database_path, duplicate_book_read["id"], "other-member", "Other Reader", True
    )
    store.set_story_like(
        database_path, third_own_story["id"], "other-member", "Other Reader", True
    )
    store.set_story_like(
        database_path, own_story["id"], "third-member", "Third Reader", True
    )
    store.set_story_like(
        database_path, other_story["id"], "authentik-user", "Reader", True
    )
    store.set_story_like(
        database_path, second_other_story["id"], "authentik-user", "Reader", True
    )
    store.set_story_like(
        database_path, third_other_story["id"], "authentik-user", "Reader", True
    )
    store.set_comment_like(
        database_path, other_comment["id"], "authentik-user", "Reader", True
    )
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE reading_footprints SET created_at = '2025-04-01T00:00:00Z'"
        )
        connection.execute(
            "UPDATE story_comments SET created_at = '2025-04-02T00:00:00Z'"
        )
        connection.execute(
            "UPDATE story_likes SET created_at = '2025-04-03T00:00:00Z'"
        )
        connection.execute(
            "UPDATE comment_likes SET created_at = '2025-04-04T00:00:00Z'"
        )

    with client:
        annual = client.get("/api/statistics/annual", params={"year": 2025})
        future = client.get(
            "/api/statistics/annual", params={"year": date.today().year + 1}
        )
        family_distribution = client.get("/api/statistics/categories")
        app.dependency_overrides[require_reader] = lambda: {
            "sub": "guest",
            "email": "guest@example.com",
            "name": "Guest",
            "guest": True,
        }
        guest_distribution = client.get("/api/statistics/categories")

    by_member = {item["member_id"]: item for item in annual.json()["members"]}
    assert annual.status_code == 200
    assert annual.json()["year"] == 2025
    assert by_member["authentik-user"]["books_read"] == 1
    assert by_member["authentik-user"]["stories_published"] == 3
    assert by_member["authentik-user"]["likes_given"] == 4
    assert by_member["authentik-user"]["comments_on_others"] == 1
    assert by_member["authentik-user"]["stories_liked"] == 3
    assert by_member["authentik-user"]["stories_commented"] == 1
    assert by_member["other-member"]["books_read"] == 0
    assert by_member["other-member"]["stories_published"] == 3
    assert by_member["other-member"]["stories_liked"] == 3
    assert by_member["other-member"]["comments_on_others"] == 1
    with sqlite3.connect(database_path) as connection:
        received_story_likes = connection.execute(
            """SELECT COUNT(*)
               FROM story_likes AS sl
               JOIN reading_footprints AS rf ON rf.id = sl.story_id
               WHERE rf.member_id = 'authentik-user'"""
        ).fetchone()[0]
    assert received_story_likes == 4
    assert future.status_code == 422
    assert family_distribution.json() == {
        "total_books": 3,
        "categories": [
            {"name": "小说", "count": 2},
            {"name": "历史", "count": 1},
            {"name": "访客分类", "count": 1},
        ],
        "most_stories": [
            {"id": family_book["id"], "title": "Family book", "count": 3},
            {"id": second_family_book["id"], "title": "Second family book", "count": 3},
        ],
        "most_readers": [
            {"id": family_book["id"], "title": "Family book", "count": 1},
            {"id": second_family_book["id"], "title": "Second family book", "count": 1},
        ],
    }
    assert guest_distribution.json() == {
        "total_books": 1,
        "categories": [{"name": "访客分类", "count": 1}],
        "most_stories": [],
        "most_readers": [],
    }
    assert other_private_story["id"] not in {
        item["id"] for item in store.list_reading_stories(
            database_path, member_id="authentik-user"
        )["items"]
    }
    assert own_reply["parent_comment_id"] == other_comment["id"]
    assert own_comment_on_other_story["parent_comment_id"] is None
    app.dependency_overrides.clear()


def test_private_story_discussion_is_not_visible_to_other_members(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        book = client.post("/api/books", json={"title": "Private story"}).json()
        story = client.post(
            f"/api/books/{book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "Only for me.",
            },
        ).json()
        app.dependency_overrides[require_user] = lambda: {
            "sub": "other-member",
            "email": "other@example.com",
            "name": "Other Reader",
        }
        app.dependency_overrides[require_reader] = lambda: {
            "sub": "other-member",
            "email": "other@example.com",
            "name": "Other Reader",
            "guest": False,
        }
        comments = client.get(f"/api/reading-stories/{story['id']}/comments")
        comment = client.post(
            f"/api/reading-stories/{story['id']}/comments",
            json={"body": "Can I see this?"},
        )
        like = client.put(f"/api/reading-stories/{story['id']}/like")

    assert comments.status_code == 404
    assert comment.status_code == 404
    assert like.status_code == 404
    app.dependency_overrides.clear()


def test_guest_mode_filters_books_stories_search_and_associated_metadata(
    monkeypatch, tmp_path
):
    family = _authenticated_client(monkeypatch, tmp_path)
    with family:
        guest_book = family.post(
            "/api/books",
            json={"title": "Shared title", "categories": ["Guest category"]},
        ).json()
        family_book = family.post(
            "/api/books",
            json={
                "title": "Private title",
                "categories": ["Private category"],
                "sharing_level": "family",
            },
        ).json()
        guest_story = family.post(
            f"/api/books/{guest_book['id']}/reading-footprints",
            json={
                "event_type": "started",
                "occurred_on": "2025-01-03",
                "sharing_level": "guest",
            },
        ).json()
        family.post(
            f"/api/books/{family_book['id']}/reading-footprints",
            json={
                "event_type": "started",
                "occurred_on": "2025-01-04",
                "sharing_level": "guest",
            },
        )
        store.create_reading_footprint(
            tmp_path / "bookview.sqlite3",
            guest_book["id"],
            "private-reader",
            "Private Reader",
            {
                "event_type": "reflection",
                "occurred_on": "2025-01-05",
                "reflection": "Family-only story",
                "sharing_level": "family",
            },
        )
        guest_story_on_private_book = family.post(
            f"/api/books/{family_book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-06",
                "reflection": "Guest-level story on a private book",
                "sharing_level": "guest",
            },
        ).json()

    app.dependency_overrides.clear()
    guest = TestClient(app, base_url="https://testserver")
    with guest:
        entry = guest.get("/?guest=true", follow_redirects=False)
        current_user = guest.get("/api/me")
        books = guest.get("/api/books")
        categories = guest.get("/api/categories")
        search = guest.get("/api/catalog/search", params={"query": "Private title"})
        shared_detail = guest.get(f"/api/books/{guest_book['id']}")
        private_detail = guest.get(f"/api/books/{family_book['id']}")
        private_cover = guest.get(f"/api/books/{family_book['id']}/cover/image")
        footprints = guest.get(
            f"/api/books/{guest_book['id']}/reading-footprints"
        )
        stories = guest.get("/api/reading-stories")

    assert entry.status_code == 200
    assert entry.history == []
    assert current_user.json() == {
        "sub": "guest",
        "name": "访客",
        "email": "",
        "guest": True,
    }
    assert [book["id"] for book in books.json()] == [guest_book["id"]]
    assert books.json()[0]["read_by"] == ["Reader"]
    assert "Guest category" in categories.json()
    assert "Private category" not in categories.json()
    assert search.json() == []
    assert shared_detail.status_code == 200
    assert private_detail.status_code == 404
    assert private_cover.status_code == 404
    assert [item["id"] for item in footprints.json()] == [guest_story["id"]]
    assert stories.json()["total"] == 1
    assert [item["id"] for item in stories.json()["items"]] == [guest_story["id"]]
    assert stories.json()["items"][0]["book_title"] == "Shared title"
    assert guest_story_on_private_book["id"] not in {
        item["id"] for item in stories.json()["items"]
    }


def test_guest_mode_rejects_every_catalog_mutation_route(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        book = client.post("/api/books", json={"title": "Shared book"}).json()
        footprint = client.post(
            f"/api/books/{book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "Shared story",
            },
        ).json()

    app.dependency_overrides.clear()
    guest = TestClient(app, base_url="https://testserver")
    with guest:
        guest.get("/?guest=true")
        mutations = [
            guest.post("/api/books", json={"title": "No"}),
            guest.post("/api/books/import", json={"books": [{"title": "No"}]}),
            guest.post(
                "/api/books/import/preview", json={"books": [{"title": "No"}]}
            ),
            guest.post("/api/categories", json={"name": "No"}),
            guest.request(
                "DELETE",
                "/api/categories",
                json={"name": "历史", "replacement": "小说"},
            ),
            guest.get("/book-import-prompt"),
            guest.post(
                f"/api/books/{book['id']}/cover",
                files={"file": ("cover.png", b"\x89PNG\r\n\x1a\n", "image/png")},
            ),
            guest.delete(f"/api/books/{book['id']}/cover"),
            guest.delete(f"/api/books/{book['id']}"),
            guest.post(
                f"/api/books/{book['id']}/reading-footprints",
                json={
                    "event_type": "started",
                    "occurred_on": "2025-01-04",
                },
            ),
            guest.patch(
                f"/api/books/{book['id']}/reading-footprints/{footprint['id']}",
                json={"sharing_level": "guest"},
            ),
            guest.patch(
                f"/api/books/{book['id']}",
                json={"sharing_level": "family"},
            ),
        ]

    assert [response.status_code for response in mutations] == [403] * len(mutations)


def test_family_members_can_change_book_and_story_sharing_levels(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    first_member = {
        "sub": "first-member",
        "email": "first@example.com",
        "name": "First",
    }
    second_member = {
        "sub": "second-member",
        "email": "second@example.com",
        "name": "Second",
    }
    with client:
        book = client.post("/api/books", json={"title": "Shared controls"}).json()
        story = client.post(
            f"/api/books/{book['id']}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2025-01-03",
                "reflection": "Private by default",
            },
        ).json()
        assert book["sharing_level"] == "guest"
        assert story["sharing_level"] == "self"

        app.dependency_overrides[require_user] = lambda: second_member
        app.dependency_overrides[require_reader] = lambda: {
            **second_member,
            "guest": False,
        }
        hidden_stories = client.get(
            f"/api/books/{book['id']}/reading-footprints"
        )
        hidden_story_feed = client.get("/api/reading-stories")
        updated_book = client.patch(
            f"/api/books/{book['id']}",
            json={"sharing_level": "family"},
        )
        updated_story = client.patch(
            f"/api/books/{book['id']}/reading-footprints/{story['id']}",
            json={"sharing_level": "family"},
        )
        visible_stories = client.get(
            f"/api/books/{book['id']}/reading-footprints"
        )
    assert hidden_stories.json() == []
    assert story["id"] not in {
        item["id"] for item in hidden_story_feed.json()["items"]
    }
    assert updated_book.status_code == 200
    assert updated_book.json()["sharing_level"] == "family"
    assert updated_story.json() == {"id": story["id"], "sharing_level": "family"}
    assert [item["id"] for item in visible_stories.json()] == [story["id"]]
    app.dependency_overrides.clear()


def test_api_requires_authentik_session(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    app.dependency_overrides.pop(require_user, None)

    with TestClient(app) as client:
        response = client.get("/api/books")
        import_response = client.post(
            "/api/books/import",
            json={"books": [{"title": "Unauthorized"}]},
        )

    assert response.status_code == 401
    assert import_response.status_code == 401


def test_agent_search_requires_configured_bearer_token(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    token = "agent-secret-" + "x" * 32
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", token)
    monkeypatch.setenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32)
    request_id = "agent-search-test"
    delegation = issue_principal_capability("reader-1", False, request_id)
    with TestClient(app) as client:
        unauthorized = client.get("/api/internal/catalog/search")
        missing_delegation = client.get(
            "/api/internal/catalog/search",
            headers={"Authorization": f"Bearer {token}"},
        )
        authorized = client.get(
            "/api/internal/catalog/search",
            headers={
                "Authorization": f"Bearer {token}",
                "X-Bookview-Delegation": delegation,
                "X-Request-ID": request_id,
            },
        )

    assert unauthorized.status_code == 401
    assert missing_delegation.status_code == 401
    assert authorized.status_code == 200


def test_agent_search_uses_signed_guest_visibility_and_ignores_member_header(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    guest = {
        "title": "Shared Guest Book",
        "authors": ["Author"],
        "categories": ["Fiction"],
        "description": "",
        "sharing_level": "guest",
    }
    family = {**guest, "title": "Family Only Book", "sharing_level": "family"}
    with TestClient(app) as client:
        visible_book = store.create_book(main_module._database_path(), guest)
        store.create_book(main_module._database_path(), family)
        headers = _agent_read_headers(
            monkeypatch,
            request_id="guest-search-request",
            member_id="guest",
            is_guest=True,
        )
        response = client.get(
            "/api/internal/catalog/search",
            headers={**headers, "X-Member-ID": "attacker-selected-member"},
        )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [visible_book["id"]]


def test_agent_category_search_matches_exact_categories_only(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    books = [
        {
            "title": "身边的科学",
            "categories": ["科普"],
            "description": "给孩子的自然科学读物。",
        },
        {
            "title": "科技与社会",
            "categories": ["科技"],
            "description": "科技发展史。",
        },
        {
            "title": "百科全书",
            "categories": ["百科"],
            "description": "百科工具书。",
        },
        {
            "title": "命悬一线：ICU生死录",
            "categories": ["自传"],
            "description": "医疗纪实。",
        },
    ]
    with TestClient(app) as client:
        expected = store.create_book(
            main_module._database_path(),
            {
                **books[0],
                "authors": ["科学编辑部"],
                "sharing_level": "family",
            },
        )
        for book in books[1:]:
            store.create_book(
                main_module._database_path(),
                {**book, "authors": ["作者"], "sharing_level": "family"},
            )
        response = client.get(
            "/api/internal/catalog/search",
            params={"category": "科普"},
            headers=_agent_read_headers(monkeypatch),
        )

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == [expected["id"]]
    assert response.json()[0]["categories"] == ["科普"]


def test_internal_agent_categories_respect_guest_visibility(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    store.initialize_store(database_path)
    guest_book = store.create_book(
        database_path,
        {
            "title": "Shared history",
            "authors": [],
            "categories": ["访客可见历史"],
            "sharing_level": "guest",
        },
    )
    store.create_book(
        database_path,
        {
            "title": "Private history",
            "authors": [],
            "categories": ["家庭私有分类"],
            "sharing_level": "family",
        },
    )

    with client:
        response = client.get(
            "/api/internal/agent/categories",
            headers=_agent_read_headers(
                monkeypatch,
                request_id="guest-category-request",
                member_id="guest",
                is_guest=True,
            ),
        )

    assert response.status_code == 200
    assert response.json() == ["访客可见历史"]
    assert guest_book["categories"] == ["访客可见历史"]


def test_internal_agent_collections_omit_activity_rankings_by_default(
    monkeypatch, tmp_path
):
    client = _authenticated_client(monkeypatch, tmp_path)
    database_path = tmp_path / "bookview.sqlite3"
    store.initialize_store(database_path)
    book = store.create_book(
        database_path,
        {
            "title": "History with stories",
            "authors": [],
            "categories": ["历史"],
            "sharing_level": "family",
        },
    )
    store.create_reading_footprint(
        database_path,
        book["id"],
        "authentik-user",
        "Reader",
        {
            "event_type": "finished",
            "occurred_on": "2025-01-01",
            "sharing_level": "family",
        },
    )

    with client:
        headers = _agent_read_headers(monkeypatch, member_id="authentik-user")
        categories_only = client.get(
            "/api/internal/agent/collections",
            headers=headers,
        )
        with_activity = client.get(
            "/api/internal/agent/collections",
            params={"include_activity": "true"},
            headers=headers,
        )

    assert categories_only.status_code == with_activity.status_code == 200
    assert categories_only.json()["categories"] == [{"name": "历史", "count": 1}]
    assert categories_only.json()["most_stories"] == []
    assert categories_only.json()["most_readers"] == []
    assert with_activity.json()["most_stories"] == [
        {"id": book["id"], "title": "History with stories", "count": 1}
    ]
    assert with_activity.json()["most_readers"] == [
        {"id": book["id"], "title": "History with stories", "count": 1}
    ]


def test_agent_reading_history_is_self_only_and_recommendations_are_visible(
    monkeypatch, tmp_path
):
    database_path = tmp_path / "bookview.sqlite3"
    store.initialize_store(database_path)
    own_book = store.create_book(
        database_path,
        {
            "title": "Member's own book",
            "authors": ["Author"],
            "categories": ["Science"],
            "description": "",
            "sharing_level": "family",
        },
    )
    guest_candidate = store.create_book(
        database_path,
        {
            "title": "Guest science book",
            "authors": ["Author"],
            "categories": ["Science"],
            "description": "",
            "sharing_level": "guest",
        },
    )
    family_candidate = store.create_book(
        database_path,
        {
            "title": "Family science book",
            "authors": ["Author"],
            "categories": ["Science"],
            "description": "",
            "sharing_level": "family",
        },
    )
    store.create_reading_footprint(
        database_path,
        own_book["id"],
        "member-1",
        "Reader",
        {
            "event_type": "finished",
            "occurred_on": "2026-01-01",
            "reflection": "Private reading note",
            "sharing_level": "self",
        },
    )
    store.create_reading_footprint(
        database_path,
        guest_candidate["id"],
        "member-2",
        "Other Reader",
        {
            "event_type": "finished",
            "occurred_on": "2026-01-02",
            "reflection": "Other member note",
            "sharing_level": "family",
        },
    )

    history = store.list_member_reading_history(database_path, "member-1")
    member_recommendations = store.recommendation_candidates(
        database_path, member_id="member-1"
    )
    guest_recommendations = store.recommendation_candidates(
        database_path, is_guest=True
    )

    assert history["total"] == 1
    assert history["items"][0]["reflection"] == "Private reading note"
    assert {item["id"] for item in member_recommendations["items"]} == {
        guest_candidate["id"],
        family_candidate["id"],
    }
    assert [item["id"] for item in guest_recommendations["items"]] == [
        guest_candidate["id"]
    ]
    assert store.list_member_reading_history(database_path, "guest") == {
        "items": [],
        "total": 0,
    }


def test_bookview_query_uses_session_principal_and_revalidates_sources(
    monkeypatch, tmp_path, caplog
):
    client = _authenticated_client(monkeypatch, tmp_path)
    member = {
        "sub": "authentik-user",
        "email": "reader@example.com",
        "name": "Reader",
        "guest": False,
    }
    monkeypatch.setitem(
        app.dependency_overrides,
        main_module.require_agent_query_reader,
        lambda: member,
    )
    monkeypatch.setattr(
        store,
        "register_member",
        lambda *_args, **_kwargs: pytest.fail(
            "The Bookview Agent query path must not write member records."
        ),
    )
    monkeypatch.setenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32)
    monkeypatch.setenv("BOOKVIEW_ENVIRONMENT", "development")
    caplog.set_level(logging.INFO, logger="bookview")
    captured = {}
    answer = "A grounded answer. " + ("x" * 160) + "private-answer-tail"

    async def fake_agent(prompt, request_id, delegation):
        captured.update(
            prompt=prompt,
            request_id=request_id,
            principal=verify_principal_capability(
                delegation, request_id, "catalog:search"
            ),
        )
        return {
            "response": answer,
            "book_ids": [captured["book_id"], "book-missing", "invalid-id"],
        }

    with client:
        book = store.create_book(
            main_module._database_path(),
            {
                "title": "Authorized source",
                "authors": ["Author"],
                "categories": [],
                "description": "",
                "sharing_level": "family",
            },
        )
        captured["book_id"] = book["id"]
        monkeypatch.setattr(main_module, "_call_agent_service", fake_agent)
        response = client.post(
            "/api/agent/query",
            json={"prompt": "Analyze private reflection do-not-log-this"},
            headers={
                "X-Request-ID": "bookview-agent-request",
                "X-Member-ID": "untrusted-member",
            },
        )
        spoofed_body = client.post(
            "/api/agent/query",
            json={
                "prompt": "Analyze private reflection do-not-log-this",
                "member_id": "untrusted-member",
            },
        )

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "bookview-agent-request"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "response": answer,
        "sources": [{"id": book["id"], "title": "Authorized source", "authors": ["Author"]}],
        "request_id": "bookview-agent-request",
    }
    assert captured["principal"] == {
        "member_id": "authentik-user",
        "is_guest": False,
        "scope": list(AGENT_READ_SCOPES),
    }
    assert captured["prompt"] == "Analyze private reflection do-not-log-this"
    started = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.query.started"
        and record.fields.get("request_id") == "bookview-agent-request"
    )
    assert started.fields["query"] == captured["prompt"]
    logged_json = "\n".join(
        JsonLogFormatter().format(record)
        for record in caplog.records
        if record.name == "bookview"
    )
    assert "bookview-agent-request" in logged_json
    assert captured["prompt"] in logged_json
    assert "authentik-user" not in logged_json
    assert "reader@example.com" not in logged_json
    assert "delegation-secret-" not in logged_json
    completion = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.query.completed"
        and record.fields.get("request_id") == "bookview-agent-request"
    )
    assert completion.fields["result_count"] == 1
    assert completion.fields["agent_book_id_count"] == 3
    assert completion.fields["source_resolved_count"] == 1
    assert completion.fields["source_filtered_count"] == 2
    assert completion.fields["response_chars"] == len(answer)
    assert completion.fields["response_preview"] == answer[:160]
    assert len(completion.fields["response_preview"]) <= 160
    assert "private-answer-tail" not in logged_json
    assert spoofed_body.status_code == 422


def test_agent_query_completion_omits_preview_outside_development(
    monkeypatch, tmp_path, caplog
):
    client = _authenticated_client(monkeypatch, tmp_path)
    request_id = "bookview-agent-production-request"
    monkeypatch.setenv("BOOKVIEW_ENVIRONMENT", "production")
    monkeypatch.setenv(
        "BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32
    )
    monkeypatch.setitem(
        app.dependency_overrides,
        main_module.require_agent_query_reader,
        lambda: {
            "sub": "authentik-user",
            "email": "reader@example.com",
            "name": "Reader",
            "guest": False,
        },
    )
    monkeypatch.setattr(
        main_module,
        "_call_agent_service",
        lambda *_args: asyncio.sleep(
            0, result={"response": "A private answer.", "book_ids": []}
        ),
    )
    caplog.set_level(logging.INFO, logger="bookview")

    with client:
        response = client.post(
            "/api/agent/query",
            json={"prompt": "Please answer"},
            headers={"X-Request-ID": request_id},
        )

    assert response.status_code == 200
    assert response.json() == {
        "response": "A private answer.",
        "sources": [],
        "request_id": request_id,
    }
    completion = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.query.completed"
        and record.fields.get("request_id") == request_id
    )
    assert completion.fields["agent_book_id_count"] == 0
    assert completion.fields["source_resolved_count"] == 0
    assert completion.fields["source_filtered_count"] == 0
    assert completion.fields["response_chars"] == len("A private answer.")
    assert "response_preview" not in completion.fields


def test_agent_query_failure_preserves_request_id_header(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    request_id = "bookview-agent-failed-request"
    monkeypatch.setenv(
        "BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32
    )
    monkeypatch.setitem(
        app.dependency_overrides,
        main_module.require_agent_query_reader,
        lambda: {
            "sub": "authentik-user",
            "email": "reader@example.com",
            "name": "Reader",
            "guest": False,
        },
    )

    async def fail_agent(*_args):
        raise main_module.HTTPException(status_code=502, detail="Agent unavailable.")

    monkeypatch.setattr(main_module, "_call_agent_service", fail_agent)
    with client:
        response = client.post(
            "/api/agent/query",
            json={"prompt": "Please answer"},
            headers={"X-Request-ID": request_id},
        )

    assert response.status_code == 502
    assert response.headers["X-Request-ID"] == request_id


def test_agent_query_identity_validation_does_not_register_or_write_members(
    monkeypatch,
):
    monkeypatch.setenv("BOOKVIEW_OIDC_ALLOWED_USERS", "reader@example.com")
    monkeypatch.setattr(
        store,
        "register_member",
        lambda *_args, **_kwargs: pytest.fail(
            "The Bookview Agent query dependency must not register members."
        ),
    )
    request = SimpleNamespace(
        session={
            "user": {
                "sub": "authentik-user",
                "email": "Reader@Example.com",
                "name": "Reader",
            }
        }
    )

    user = main_module.require_agent_query_reader(request)

    assert user == {
        "sub": "authentik-user",
        "email": "Reader@Example.com",
        "name": "Reader",
        "guest": False,
    }


def test_bookview_to_agent_request_uses_a_separate_service_credential(
    monkeypatch,
):
    service_token = "bookview-agent-service-" + "x" * 32
    read_token = "bookview-agent-read-" + "y" * 32
    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_URL", "http://agent-service:8000")
    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_TOKEN", service_token)
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", read_token)
    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"response": "Answer", "book_ids": []}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["follow_redirects"] = kwargs["follow_redirects"]
            captured["trust_env"] = kwargs["trust_env"]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, *, json, headers):
            captured.update(url=url, body=json, headers=headers)
            return FakeResponse()

    monkeypatch.setattr(main_module.httpx, "AsyncClient", FakeClient)
    result = asyncio.run(
        main_module._call_agent_service(
            "private prompt", "request-123", "signed-capability"
        )
    )

    assert result == {"response": "Answer", "book_ids": []}
    assert captured["url"] == "http://agent-service:8000/bookview/query"
    assert captured["body"] == {"prompt": "private prompt"}
    assert captured["headers"] == {
        "Authorization": f"Bearer {service_token}",
        "X-Bookview-Delegation": "signed-capability",
        "X-Request-ID": "request-123",
    }
    assert captured["follow_redirects"] is False
    assert captured["trust_env"] is False


def test_agent_query_logs_bounded_upstream_error_code_without_response_body(
    monkeypatch, caplog
):
    service_token = "bookview-agent-service-" + "x" * 32
    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_URL", "http://agent-service:8000")
    monkeypatch.setenv("BOOKVIEW_AGENT_SERVICE_TOKEN", service_token)
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "bookview-agent-read-" + "y" * 32)
    caplog.set_level(logging.ERROR, logger="bookview")
    request = httpx.Request("POST", "http://agent-service:8000/bookview/query")
    upstream = httpx.Response(
        502,
        headers={
            "X-Bookview-Agent-Error-Code": "INVALID_TOOL_RESPONSE",
            "X-Bookview-Agent-Stage": "tool_parsing",
        },
        content=b"private provider response body",
        request=request,
    )

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, *_args, **_kwargs):
            return upstream

    monkeypatch.setattr(main_module.httpx, "AsyncClient", FakeClient)

    with pytest.raises(main_module.HTTPException) as raised:
        asyncio.run(
            main_module._call_agent_service(
                "private prompt", "request-123", "signed-capability"
            )
        )

    assert raised.value.status_code == 502
    assert raised.value.detail == "Bookview Agent is unavailable."
    failure = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.query.failed"
    )
    assert failure.fields["error_code"] == "INVALID_TOOL_RESPONSE"
    assert failure.fields["stage"] == "tool_parsing"
    assert failure.fields["upstream_status"] == 502
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert "private provider response body" not in logs
    assert "private prompt" not in logs


def test_agent_query_logs_success_and_failure_without_sensitive_values(
    monkeypatch, tmp_path, caplog
):
    client = _authenticated_client(monkeypatch, tmp_path)
    token = "private-agent-token-" + "x" * 32
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", token)
    monkeypatch.setenv("BOOKVIEW_AGENT_DELEGATION_SECRET", "delegation-secret-" + "x" * 32)
    caplog.set_level(logging.INFO, logger="bookview")

    with client:
        request_id = "agent-log-success"
        success = client.get(
            "/api/internal/catalog/search",
            params={"query": "private-agent-question"},
            headers={
                "Authorization": f"Bearer {token}",
                "X-Bookview-Delegation": issue_principal_capability(
                    "reader-1", False, request_id
                ),
                "X-Request-ID": request_id,
            },
        )
    assert success.status_code == 200
    assert any(
        getattr(record, "event", None) == "agent.query.completed"
        for record in caplog.records
    )

    def fail_search(*args, **kwargs):
        raise RuntimeError(args[1])

    monkeypatch.setattr(store, "list_books", fail_search)
    with TestClient(
        app,
        base_url="https://testserver",
        raise_server_exceptions=False,
    ) as failing_client:
        failure = failing_client.get(
            "/api/internal/catalog/search",
            params={"query": "private-agent-question"},
            headers={
                "Authorization": f"Bearer {token}",
                "X-Bookview-Delegation": issue_principal_capability(
                    "reader-1", False, "agent-log-failure"
                ),
                "X-Request-ID": "agent-log-failure",
            },
        )

    assert failure.status_code == 502
    failure_event = next(
        record
        for record in caplog.records
        if getattr(record, "event", None) == "agent.query.failed"
    )
    assert failure_event.fields["error_type"] == "RuntimeError"
    logged_json = "\n".join(
        JsonLogFormatter().format(record)
        for record in caplog.records
        if record.name == "bookview"
    )
    assert "private-agent-question" not in logged_json
    assert token not in logged_json


def test_oidc_login_is_unavailable_without_configuration(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    for key in (
        "BOOKVIEW_OIDC_ISSUER",
        "BOOKVIEW_OIDC_CLIENT_ID",
        "BOOKVIEW_OIDC_CLIENT_SECRET",
        "BOOKVIEW_OIDC_REDIRECT_URI",
        "BOOKVIEW_SESSION_SECRET",
        "BOOKVIEW_OIDC_ALLOWED_USERS",
    ):
        monkeypatch.delenv(key, raising=False)

    with TestClient(app) as client:
        response = client.get("/auth/login")

    assert response.status_code == 503


def test_internal_oidc_client_routes_issuer_requests_over_internal_base(monkeypatch):
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ISSUER",
        "https://auth.havvay.net/application/o/bookview/",
    )
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL",
        "http://authentik-server:9000",
    )
    captured = []

    def handle_request(request):
        captured.append(request)
        return httpx.Response(200, json={"status": "ok"})

    async def send_request():
        async with main_module._BookviewOAuth2Client(
            transport=httpx.MockTransport(handle_request),
        ) as client:
            response = await client.request(
                "GET",
                "https://auth.havvay.net/application/o/bookview/jwks/?v=1",
                withhold_token=True,
                headers={"Accept": "application/json"},
            )
            assert response.status_code == 200

    asyncio.run(send_request())

    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == (
        "http://authentik-server:9000/application/o/bookview/jwks/?v=1"
    )
    assert request.headers["host"] == "auth.havvay.net"
    assert request.headers["x-forwarded-host"] == "auth.havvay.net"
    assert request.headers["x-forwarded-proto"] == "https"
    assert request.headers["accept"] == "application/json"


def test_internal_oidc_client_does_not_rewrite_unrelated_hosts(monkeypatch):
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ISSUER",
        "https://auth.havvay.net/application/o/bookview/",
    )
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL",
        "http://authentik-server:9000",
    )
    captured = []

    def handle_request(request):
        captured.append(request)
        return httpx.Response(200, json={"status": "ok"})

    async def send_request():
        async with main_module._BookviewOAuth2Client(
            transport=httpx.MockTransport(handle_request),
        ) as client:
            response = await client.request(
                "GET",
                "https://other.example.com/metadata",
                withhold_token=True,
            )
            assert response.status_code == 200

    asyncio.run(send_request())

    assert str(captured[0].url) == "https://other.example.com/metadata"
    assert "x-forwarded-host" not in captured[0].headers


def test_internal_oidc_client_only_routes_authentik_host(monkeypatch):
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ISSUER",
        "https://auth.example.com/application/o/bookview/",
    )
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL",
        "http://authentik-server:9000",
    )

    routed_url, routed_headers = main_module._route_oidc_request(
        "https://auth.example.com/application/o/bookview/jwks/",
    )

    assert routed_url == "https://auth.example.com/application/o/bookview/jwks/"
    assert routed_headers is None


def test_oidc_discovery_metadata_matches_configured_issuer_and_https_endpoints(monkeypatch):
    issuer = "https://auth.havvay.net/application/o/bookview/"
    monkeypatch.setenv("BOOKVIEW_OIDC_ISSUER", issuer)
    metadata = {
        "issuer": issuer,
        "authorization_endpoint": issuer + "authorize/",
        "token_endpoint": issuer + "token/",
        "jwks_uri": issuer + "jwks/",
        "userinfo_endpoint": issuer + "userinfo/",
    }

    assert main_module._validate_oidc_metadata(metadata) == metadata

    invalid_issuer = dict(metadata, issuer=issuer.rstrip("/"))
    with pytest.raises(ValueError, match="issuer"):
        main_module._validate_oidc_metadata(invalid_issuer)

    invalid_endpoint = dict(metadata, jwks_uri="http://auth.havvay.net/jwks/")
    with pytest.raises(ValueError, match="endpoint"):
        main_module._validate_oidc_metadata(invalid_endpoint)

    external_endpoint = dict(metadata, token_endpoint="https://other.example/token/")
    with pytest.raises(ValueError, match="endpoint"):
        main_module._validate_oidc_metadata(external_endpoint)


def test_oidc_requests_use_public_endpoints_without_internal_base(monkeypatch):
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ISSUER",
        "https://auth.example.com/application/o/bookview/",
    )
    monkeypatch.delenv("BOOKVIEW_OIDC_INTERNAL_BASE_URL", raising=False)
    headers = {"Accept": "application/json"}

    routed_url, routed_headers = main_module._route_oidc_request(
        "https://auth.example.com/application/o/bookview/jwks/",
        headers,
    )

    assert routed_url == "https://auth.example.com/application/o/bookview/jwks/"
    assert routed_headers == headers


def test_oidc_internal_base_url_must_be_http_host_only(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_OIDC_ISSUER", "https://auth.example.com/application/o/bookview/")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_ID", "bookview-client")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("BOOKVIEW_OIDC_REDIRECT_URI", "https://books.example.com/auth/callback")
    monkeypatch.setenv("BOOKVIEW_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("BOOKVIEW_OIDC_ALLOWED_USERS", "reader@example.com")
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL",
        "https://authentik-server:9000/application",
    )

    with TestClient(app) as client:
        response = client.get("/auth/login")

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL must be an internal HTTP "
        "base URL without a path."
    )


def test_oidc_callback_creates_session_for_verified_allowlisted_user(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_OIDC_ISSUER", "https://auth.example.com/application/o/bookview/")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_ID", "bookview-client")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("BOOKVIEW_OIDC_REDIRECT_URI", "https://books.example.com/auth/callback")
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_ALLOWED_USERS",
        " first@example.com, READER@Example.com , second@example.com ",
    )
    monkeypatch.setenv("BOOKVIEW_SESSION_SECRET", "s" * 40)

    class FakeOIDCClient:
        async def authorize_access_token(self, request):
            return {
                "userinfo": {
                    "sub": "authentik-reader",
                    "email": "Reader@Example.com",
                    "email_verified": True,
                    "name": "Reader",
                }
            }

    monkeypatch.setattr(main_module, "_oidc_client", lambda: FakeOIDCClient())
    app.dependency_overrides.pop(require_user, None)

    with TestClient(app, base_url="https://testserver") as client:
        callback = client.get("/auth/callback", follow_redirects=False)
        books = client.get("/api/books")

    assert callback.status_code == 303
    assert callback.headers["location"] == "/"
    assert "httponly" in callback.headers["set-cookie"].lower()
    assert "secure" in callback.headers["set-cookie"].lower()
    assert "samesite=lax" in callback.headers["set-cookie"].lower()
    assert books.status_code == 200


def test_oidc_callback_logs_auth_events_without_secrets_or_email(
    monkeypatch, tmp_path, caplog
):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_OIDC_ALLOWED_USERS", "private@example.com")
    monkeypatch.setenv("BOOKVIEW_SESSION_SECRET", "s" * 40)
    caplog.set_level(logging.INFO, logger="bookview")

    class FakeOIDCClient:
        async def authorize_access_token(self, request):
            return {
                "access_token": "private-access-token",
                "id_token": "private-id-token",
                "refresh_token": "private-refresh-token",
                "password": "private-password",
                "userinfo": {
                    "sub": "internal-user-id",
                    "email": "private@example.com",
                    "email_verified": True,
                    "name": "Private Name",
                },
            }

    monkeypatch.setattr(main_module, "_oidc_client", lambda: FakeOIDCClient())

    with TestClient(app, base_url="https://testserver") as client:
        response = client.get(
            "/auth/callback?code=private-auth-code&state=private-state",
            headers={"Cookie": "session=private-cookie"},
            follow_redirects=False,
        )

    assert response.status_code == 303
    events = [
        record.event
        for record in caplog.records
        if record.name == "bookview" and hasattr(record, "event")
    ]
    assert "auth.session.created" in events
    assert "auth.login.succeeded" in events
    logged_json = "\n".join(
        JsonLogFormatter().format(record)
        for record in caplog.records
        if record.name == "bookview"
    )
    for sensitive_value in (
        "private-access-token",
        "private-id-token",
        "private-refresh-token",
        "private-auth-code",
        "private-state",
        "private-password",
        "private-cookie",
        "private@example.com",
        "Private Name",
    ):
        assert sensitive_value not in logged_json


def test_root_serves_library_without_demo_path(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))

    with TestClient(app) as client:
        response = client.get("/", follow_redirects=False)
        legacy_demo = client.get("/demo", follow_redirects=False)

    assert response.status_code == 200
    assert "记录家里的每一本书，每一次阅读，和故事" in response.text
    assert "我们的书架" not in response.text
    assert legacy_demo.status_code == 308
    assert legacy_demo.headers["location"] == "/"


def test_favicon_is_public_and_linked_from_index(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))

    with TestClient(app) as client:
        page = client.get("/")
        icon = client.get("/favicon.svg")

    assert '<link rel="icon" type="image/svg+xml" href="./favicon.svg">' in page.text
    assert icon.status_code == 200
    assert icon.headers["content-type"] == "image/svg+xml"
    assert ET.fromstring(icon.content).tag == "{http://www.w3.org/2000/svg}svg"


def test_api_docs_can_be_disabled_for_production(monkeypatch):
    monkeypatch.setenv("BOOKVIEW_ENABLE_API_DOCS", "false")

    assert main_module._api_docs_settings() == {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }


def test_oidc_login_redirect_uses_pkce_s256(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_OIDC_ISSUER", "https://auth.example.com/application/o/bookview/")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_ID", "bookview-client")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("BOOKVIEW_OIDC_REDIRECT_URI", "https://bookview.example.com/auth/callback")
    monkeypatch.setenv("BOOKVIEW_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("BOOKVIEW_OIDC_ALLOWED_USERS", "reader@example.com")
    monkeypatch.setenv(
        "BOOKVIEW_OIDC_INTERNAL_BASE_URL",
        "http://authentik-server:9000",
    )

    oidc_client = main_module._oidc_client()
    assert oidc_client.client_cls is main_module._BookviewOAuth2Client

    async def server_metadata():
        return {
            "authorization_endpoint": "https://auth.example.com/application/o/authorize/"
        }

    monkeypatch.setattr(oidc_client, "load_server_metadata", server_metadata)
    monkeypatch.setattr(main_module, "_oidc_client", lambda: oidc_client)

    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/auth/login", follow_redirects=False)

    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert response.status_code == 302
    assert response.headers["location"].startswith("https://auth.example.com/")
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"]
    assert query["state"]
    assert query["nonce"]


def test_oidc_callback_rejects_unverified_email(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_OIDC_ISSUER", "https://auth.example.com/application/o/bookview/")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_ID", "bookview-client")
    monkeypatch.setenv("BOOKVIEW_OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("BOOKVIEW_OIDC_REDIRECT_URI", "https://books.example.com/auth/callback")
    monkeypatch.setenv("BOOKVIEW_OIDC_ALLOWED_USERS", "reader@example.com")
    monkeypatch.setenv("BOOKVIEW_SESSION_SECRET", "s" * 40)

    class FakeOIDCClient:
        async def authorize_access_token(self, request):
            return {
                "userinfo": {
                    "sub": "authentik-reader",
                    "email": "reader@example.com",
                    "email_verified": False,
                }
            }

    monkeypatch.setattr(main_module, "_oidc_client", lambda: FakeOIDCClient())

    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/auth/callback")

    assert response.status_code == 403
