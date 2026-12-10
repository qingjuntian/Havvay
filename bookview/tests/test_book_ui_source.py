import re
from pathlib import Path


INDEX_HTML = Path(__file__).parents[1] / "src" / "static" / "index.html"


def test_stalled_book_detail_requests_can_be_retried_without_refreshing():
    html = INDEX_HTML.read_text(encoding="utf-8")
    match = re.search(
        r"async function openBook\(bookId, \{ preservePosition = false \} = \{\}\) \{"
        r"(.*?)\n\s+function updateFootprintFields",
        html,
        re.DOTALL,
    )

    assert match is not None
    open_book = match.group(1)
    assert "BOOK_DETAIL_REQUEST_TIMEOUT_MS = 12000" in html
    assert open_book.count("signal: detailRequestController.signal") == 2
    assert "detailRequestController.abort();" in open_book
    assert "window.clearTimeout(detailRequestTimeout);" in open_book
    abort_error_handling = open_book.index('if (error.name === "AbortError")')
    catch_start = open_book.rfind("} catch (error) {", 0, abort_error_handling)
    assert catch_start >= 0
    assert "state.transitioning = false;" in open_book[catch_start:abort_error_handling]


def test_shelf_titles_show_reader_details_and_detail_cover_has_upload_only():
    html = INDEX_HTML.read_text(encoding="utf-8")
    render_books_match = re.search(
        r"function renderBooks\(\) \{(.*?)\n\s+function storyText",
        html,
        re.DOTALL,
    )
    hover_card_match = re.search(
        r'<div id="book-hover-.*?</div>',
        render_books_match.group(1) if render_books_match else "",
        re.DOTALL,
    )
    book_cover_match = re.search(
        r"function bookCover\(book, detail = false, includeUpload = false\) \{"
        r"(.*?)\n\s+function renderCategories",
        html,
        re.DOTALL,
    )
    shelf_title_css_match = re.search(
        r"\.shelf-book-title\s*\{([^}]+)\}",
        html,
        re.DOTALL,
    )
    open_book_match = re.search(
        r"async function openBook\(bookId, \{ preservePosition = false \} = \{\}\) \{"
        r"(.*?)\n\s+function updateFootprintFields",
        html,
        re.DOTALL,
    )

    assert render_books_match is not None
    assert hover_card_match is not None
    assert book_cover_match is not None
    assert shelf_title_css_match is not None
    assert open_book_match is not None
    render_books = render_books_match.group(1)
    hover_card = hover_card_match.group(0)
    book_cover = book_cover_match.group(1)
    shelf_title_css = shelf_title_css_match.group(1)
    open_book = open_book_match.group(1)

    assert 'class="shelf-book-title"' in render_books
    assert 'class="book-hover-card" role="tooltip"' in hover_card
    assert "book.read_by.map(escapeHtml)" in hover_card
    assert "作者" not in hover_card
    assert "book.authors" not in hover_card
    assert "button, input, textarea, select { font: inherit; }" in html
    assert "font: inherit" in shelf_title_css
    assert "text-align: center" in shelf_title_css
    assert "white-space: nowrap" in shelf_title_css
    assert "text-overflow: ellipsis" in shelf_title_css
    assert "-webkit-line-clamp" not in shelf_title_css
    assert ".shelf-book-item:hover .book-hover-card" in html
    assert ".shelf-book-item .book-card:focus-visible ~ .book-hover-card" in html
    assert ".shelf-book-item:focus-within .book-hover-card" not in html
    assert "bookCover(book, true, true)" in open_book
    assert 'class="cover-upload cover-upload-in-frame"' in book_cover
    assert 'id="detail-cover-file"' in book_cover
    assert book_cover.count("${upload}") == 2
    assert ".detail-cover-with-upload { display: grid; grid-template-rows: minmax(0, 1fr) 34px 8px; }" in html
    assert ".cover-upload-in-frame { grid-row: 2;" in html
    assert "uploadDetailCover" in open_book
    assert "cover-upload-overlay" not in html
    assert 'id="remove-cover"' not in open_book
    assert "removeDetailCover" not in html
    assert 'footprint.event_type !== "purchase"' in open_book
    assert "read_by: [...readers.values()]" in open_book


def test_shelf_navigation_icons_search_width_and_account_trigger_layout():
    html = INDEX_HTML.read_text(encoding="utf-8")
    search_css_match = re.search(r"\.search\s*\{([^}]+)\}", html, re.DOTALL)
    account_trigger_match = re.search(
        r'<summary class="account-trigger".*?</summary>',
        html,
        re.DOTALL,
    )
    mobile_css_match = re.search(
        r"@media \(max-width: 640px\) \{(.*?)\n\s+\}",
        html,
        re.DOTALL,
    )

    assert search_css_match is not None
    assert account_trigger_match is not None
    assert mobile_css_match is not None
    search_css = search_css_match.group(1)
    account_trigger = account_trigger_match.group(0)
    mobile_css = mobile_css_match.group(1)

    assert 'class="view-switch-icon icon-book"' in html
    assert 'class="view-switch-icon icon-footprints"' in html
    assert html.count('class="view-switch-icon icon-') == 2
    view_switch_css_match = re.search(r"\.view-switch\s*\{([^}]+)\}", html, re.DOTALL)
    assert view_switch_css_match is not None
    assert "margin-right: auto" in view_switch_css_match.group(1)
    assert ".icon-book { color: var(--green); }" in html
    assert ".icon-footprints { color: var(--orange); }" in html
    assert "width: 17px; height: 17px" in html
    assert "stroke-width: 1.8" in html
    assert '.view-switch-btn[aria-pressed="true"] { background: var(--card); color: var(--green-dark);' in html
    assert "width: min(250px, 30vw)" in search_css
    assert "flex: 0 1 auto" in search_css
    assert ".search { width: auto; flex: 1 1 170px; }" in mobile_css
    assert '<span id="user-name" class="account-name">家庭成员</span>' in account_trigger
    assert "user-avatar" not in account_trigger
    assert 'id="user-avatar"' not in html
    assert ".account-trigger::after" in html
