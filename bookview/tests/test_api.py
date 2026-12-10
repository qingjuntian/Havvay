import asyncio
import base64
import logging
import sqlite3
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from src.main import app, require_user
from src import store
import src.main as main_module


def _authenticated_client(monkeypatch, tmp_path):
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", str(tmp_path / "bookview.sqlite3"))
    monkeypatch.setenv("BOOKVIEW_AGENT_TOKEN", "agent-secret-" + "x" * 32)
    app.dependency_overrides[require_user] = lambda: {
        "sub": "authentik-user",
        "email": "reader@example.com",
        "name": "Reader",
    }
    return TestClient(app)


def test_app_startup_creates_missing_database_parent(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    database_path = tmp_path / "not-created-yet" / "nested" / "bookview.sqlite3"
    monkeypatch.setenv("BOOKVIEW_DATABASE_PATH", "not-created-yet/nested/bookview.sqlite3")
    assert not database_path.parent.exists()

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert database_path.is_file()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert tables == {"books", "catalog_categories", "reading_footprints"}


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
    assert '"isbn"' in prompt.text
    assert '"series_name"' not in prompt.text
    assert 'id="book-detail-view"' in page.text
    assert 'id="back-to-shelf"' in page.text
    assert "家人阅读足迹" in page.text
    assert '<dialog id="detail-dialog">' not in page.text
    assert 'id="batch-import"' not in page.text
    assert 'id="single-entry-tab"' in page.text
    assert 'id="batch-entry-tab"' in page.text
    assert 'id="batch-entry-panel"' in page.text
    assert 'id="book-motion"' in page.text
    assert 'id="book-motion-hand"' in page.text
    assert "prefers-reduced-motion: reduce" in page.text
    assert 'id="batch-import-dialog"' not in page.text
    assert "家人阅读足迹" in page.text
    assert "买书时的心情" in page.text
    assert 'id="reading-footprint-form"' in page.text
    assert 'id="isbn"' not in page.text
    assert "权威书评" not in page.text
    assert current_user.json() == {
        "sub": "authentik-user",
        "name": "Reader",
        "email": "reader@example.com",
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
            "cover_image_url", "created_at",
        }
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



def test_custom_categories_can_be_added_and_are_persistent(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        created = client.post("/api/categories", json={"name": "  奇幻文学 "})
        duplicate = client.post("/api/categories", json={"name": "奇幻文学"})
        categories = client.get("/api/categories")
        blank = client.post("/api/categories", json={"name": "   "})

    assert created.status_code == 201
    assert created.json()[-1] == "奇幻文学"
    assert duplicate.status_code == 201
    assert duplicate.json().count("奇幻文学") == 1
    assert categories.json().count("奇幻文学") == 1
    assert blank.status_code == 422
    with sqlite3.connect(tmp_path / "bookview.sqlite3") as connection:
        assert connection.execute(
            "SELECT name FROM catalog_categories WHERE name = ?", ("奇幻文学",)
        ).fetchone() == ("奇幻文学",)
    app.dependency_overrides.clear()


def test_book_list_supports_offset_for_shelf_pagination(monkeypatch, tmp_path):
    client = _authenticated_client(monkeypatch, tmp_path)
    with client:
        for title in ("A Book", "B Book", "C Book"):
            assert client.post("/api/books", json={"title": title}).status_code == 201
        first_page = client.get("/api/books", params={"limit": 2, "offset": 0})
        second_page = client.get("/api/books", params={"limit": 2, "offset": 2})
        invalid_offset = client.get("/api/books", params={"offset": -1})

    assert [book["title"] for book in first_page.json()] == ["A Book", "B Book"]
    assert [book["title"] for book in second_page.json()] == ["C Book"]
    assert invalid_offset.status_code == 422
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
                    "description": "A concise description.",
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
    assert imported_book["douban_url"] == "https://book.douban.com/subject/12345678/"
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
    caplog.set_level(logging.INFO, logger="uvicorn.error")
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
        assert uploaded.status_code == 200
        local_url = f"/api/books/{book_id}/cover/image"
        assert uploaded.json()["cover_image_url"] == local_url
        assert "cover_image_file" not in uploaded.json()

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
            files={"file": ("cover.png", png_data, "image/png")},
        )
        assert uploaded_again.status_code == 200
        deleted = client.delete(f"/api/books/{book_id}/cover")
        assert deleted.status_code == 200
        assert deleted.json()["cover_image_url"] == ""
        assert cover_files[0].exists() is False
        assert list((tmp_path / "covers").iterdir()) == []

    app.dependency_overrides.clear()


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
                "purchase_mood": "想找些灵感",
                "problem_to_solve": "最近不知道怎么开始写作",
            },
        )
        purchase_without_context = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={"event_type": "purchase", "occurred_on": "2024-01-03"},
        )
        started = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={"event_type": "started", "occurred_on": "2024-01-10"},
        )
        reflection = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2024-02-01",
                "reflection": "把复杂的事情拆开之后，似乎就没那么难了。",
            },
        )
        invalid_reflection = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={"event_type": "reflection", "occurred_on": "2024-02-02"},
        )

        app.dependency_overrides[require_user] = lambda: {
            "sub": "purchase-only-member",
            "email": "buyer@example.com",
            "name": "Purchase Only",
        }
        buyer_purchase = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={"event_type": "purchase", "occurred_on": "2024-02-02"},
        )
        app.dependency_overrides[require_user] = lambda: {
            "sub": "another-family-member",
            "email": "another@example.com",
            "name": "Another Reader",
        }
        theirs = client.post(
            f"/api/books/{book_id}/reading-footprints",
            json={
                "event_type": "reflection",
                "occurred_on": "2024-02-03",
                "reflection": "换个角度看问题。",
            },
        )
        catalog_books = client.get("/api/books")
        footprints = client.get(f"/api/books/{book_id}/reading-footprints")
        missing = client.get("/api/books/unknown/reading-footprints")

    assert purchase.status_code == 201
    assert purchase.json()["member_id"] == "authentik-user"
    assert purchase.json()["purchase_mood"] == "想找些灵感"
    assert purchase_without_context.status_code == 201
    assert started.status_code == 201
    assert reflection.status_code == 201
    assert invalid_reflection.status_code == 422
    assert buyer_purchase.status_code == 201
    assert theirs.status_code == 201
    assert {item["event_type"] for item in footprints.json()} == {
        "purchase", "started", "reflection",
    }
    assert {item["member_id"] for item in footprints.json()} == {
        "authentik-user", "another-family-member", "purchase-only-member",
    }
    listed_book = next(book for book in catalog_books.json() if book["id"] == book_id)
    assert set(listed_book["read_by"]) == {"Reader", "Another Reader"}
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
                "purchase_mood": "想找点灵感",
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
    with TestClient(app) as client:
        unauthorized = client.get("/api/internal/catalog/search")
        authorized = client.get(
            "/api/internal/catalog/search",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert unauthorized.status_code == 401
    assert authorized.status_code == 200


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
