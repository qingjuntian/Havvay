import re
from pathlib import Path


INDEX_HTML = Path(__file__).parents[1] / "src" / "static" / "index.html"


def test_brand_mark_uses_book_icon_on_login_and_sidebar():
    html = INDEX_HTML.read_text(encoding="utf-8")

    assert len(re.findall(r'<img class="brand-mark" src="\./favicon\.svg" alt=""', html)) == 2


def test_bookview_agent_ui_uses_ff_style_chat_with_protected_stateless_api():
    html = INDEX_HTML.read_text(encoding="utf-8")
    query_function = re.search(
        r"function appendBookviewAgentMessage\(role, content, bookSources = \[\], requestId = null\) \{"
        r"(.*?)\n\s+async function loadAllBooks",
        html,
        re.DOTALL,
    )

    assert query_function is not None
    agent_ui = query_function.group(1)
    assert 'api("/api/agent/query"' in agent_ui
    assert 'body: JSON.stringify({ prompt })' in agent_ui
    assert 'appendBookviewAgentMessage(\n          "assistant",\n          result.response' in agent_ui
    assert "result.request_id" in agent_ui
    assert "error.requestId" in agent_ui
    assert 'error.requestId = response.headers.get("X-Request-ID");' in html
    assert 'requestIdFooter.textContent = `reqid=${requestId}`;' in agent_ui
    assert 'requestIdFooter.innerHTML' not in agent_ui
    assert 'appendBookviewAgentMessage("assistant", bookviewAgentWelcome);' in agent_ui
    assert '(role === "assistant" || role === "error") && requestId' in agent_ui
    assert "containsAgentProtocol(content)" in agent_ui
    assert "书架助手暂时无法生成可读回答，请稍后重试。" in agent_ui
    assert "bubble.innerHTML = formatAssistantMessage(displayContent);" in agent_ui
    assert "bubble.textContent = content;" in agent_ui
    assert "button.textContent =" in agent_ui
    assert "bubble.innerHTML = displayContent" not in agent_ui
    assert "/bookview/query" not in html
    assert "BOOKVIEW_AGENT_SERVICE_URL" not in html
    assert 'id="open-agent-query"' in html
    assert 'class="bookview-agent-chat" aria-labelledby="agent-chat-title" aria-hidden="true" inert' in html
    assert 'role="log" aria-live="polite"' in html
    assert "每次提问独立查询" in html
    assert re.search(r"\.bookview-agent-launcher\s*\{\s*position:\s*fixed;", html)
    assert re.search(r"\.bookview-agent-chat\s*\{\s*position:\s*fixed;", html)
    assert "setBookviewAgentOpen(false)" in agent_ui
    assert "resetBookviewAgentChat" in agent_ui


def test_bookview_markdown_renderer_supports_common_readable_blocks():
    html = INDEX_HTML.read_text(encoding="utf-8")
    renderer = re.search(
        r"function formatInlineMarkdown\(value\) \{(.*?)\n\s+const bookviewAgentWelcome",
        html,
        re.DOTALL,
    )
    assert renderer is not None
    code = renderer.group(1)

    assert "function formatAssistantMessage(content)" in code
    assert "function isMarkdownTable(lines, index)" in code
    assert 'const table = ["<table><thead><tr>"];' in code
    assert "blocks.push(`<${listTag}>${items.join(\"\")}</${listTag}>`)" in code
    assert "blocks.push(`<p>${paragraphLines.map(formatInlineMarkdown).join(\"<br>\")}</p>`)" in code
    assert "blocks.push(`<h${level}>${formatInlineMarkdown(heading[2])}</h${level}>`)" in code
    assert "blocks.push(`<pre><code>${escapeHtml(codeLines.join(\"\\n\"))}</code></pre>`)" in code
    assert '.replace(/\\*\\*(.+?)\\*\\*/g, "<strong>$1</strong>")' in code


def test_bookview_markdown_renderer_escapes_html_and_restricts_links():
    html = INDEX_HTML.read_text(encoding="utf-8")
    renderer = re.search(
        r"function safeMarkdownHref\(value\) \{(.*?)\n\s+function markdownTableCells",
        html,
        re.DOTALL,
    )
    escape_html = re.search(
        r"const escapeHtml = \(value\) => (.*?)\n\s+const safeUrl",
        html,
        re.DOTALL,
    )
    assert renderer is not None
    assert escape_html is not None
    code = renderer.group(1)

    assert 'if (!/^(https?:\\/\\/|mailto:)/i.test(href)' in code
    assert '["http:", "https:", "mailto:"].includes(url.protocol)' in code
    assert "if (url.username || url.password) return" in code
    assert 'escapeHtml(href)' in code
    assert 'rel="noopener noreferrer"' in code
    assert "if (!href) return label;" in code
    assert "let formatted = escapeHtml(text)" in code
    for escaped_character in ('"&": "&amp;"', '"<": "&lt;"', '">": "&gt;"'):
        assert escaped_character in escape_html.group(1)


def test_bookview_markdown_renderer_suppresses_dsml_and_keeps_user_text_inert():
    html = INDEX_HTML.read_text(encoding="utf-8")
    protocol_check = re.search(
        r"function containsAgentProtocol\(value\) \{(.*?)\n\s+function safeMarkdownHref",
        html,
        re.DOTALL,
    )
    renderer = re.search(
        r"function formatAssistantMessage\(content\) \{(.*?)\n\s+const bookviewAgentWelcome",
        html,
        re.DOTALL,
    )
    append_message = re.search(
        r"function appendBookviewAgentMessage\(role, content, bookSources = \[\], requestId = null\) \{"
        r"(.*?)\n\s+async function loadAllBooks",
        html,
        re.DOTALL,
    )
    assert protocol_check is not None
    assert renderer is not None
    assert append_message is not None

    assert "<｜｜DSML｜｜" in protocol_check.group(1)
    assert "<\\|(?:tool|function)" in protocol_check.group(1)
    assert "containsAgentProtocol(source)" in renderer.group(1)
    assert "书架助手暂时无法生成可读回答，请稍后重试。" in renderer.group(1)
    assert 'bubble.innerHTML = formatAssistantMessage(displayContent);' in append_message.group(1)
    assert "containsAgentProtocol(content)" in append_message.group(1)
    assert "bubble.textContent = content;" in append_message.group(1)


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
    assert "bookCover(book, true, !state.user?.guest)" in open_book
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
    assert 'class="view-switch-icon icon-coffee"' in html
    assert html.count('class="view-switch-icon icon-') == 3
    assert html.count('class="view-switch-icon icon-coffee"') == 2
    view_switch_css_match = re.search(r"\.view-switch\s*\{([^}]+)\}", html, re.DOTALL)
    assert view_switch_css_match is not None
    assert "margin-right: auto" in view_switch_css_match.group(1)
    assert ".icon-book { width: 20px; height: 20px; color: #193c5b; stroke-width: 4.5; }" in html
    assert ".icon-book-accent { fill: none; stroke: #78c9df; stroke-width: 4.5; }" in html
    assert 'viewBox="0 0 64 64" focusable="false" aria-hidden="true"' in html
    assert ".icon-coffee { color: var(--orange); }" in html
    assert 'class="view-switch-icon icon-coffee"' in html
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


def test_bookview_pagination_is_centered_and_shows_page_total():
    html = INDEX_HTML.read_text(encoding="utf-8")
    pagination = re.search(
        r"function paginationPages\(totalPages, currentPage\) \{(.*?)\n\s+function renderPagination",
        html,
        re.DOTALL,
    )
    mobile_css = re.search(
        r"@media \(max-width: 640px\) \{(.*?)\n\s+\}",
        html,
        re.DOTALL,
    )

    assert pagination is not None
    assert mobile_css is not None
    pagination_code = pagination.group(1)

    assert ".book-pagination { display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);" in html
    assert ".pagination-controls { grid-column: 2; justify-self: center;" in html
    assert ".book-pagination { grid-template-columns: minmax(0, 1fr); justify-items: center;" in mobile_css.group(1)
    assert ".pagination-controls { grid-column: 1; width: 100%; max-width: 100%; flex-wrap: wrap; justify-content: center; }" in mobile_css.group(1)
    assert "if (totalPages <= 7)" in pagination_code
    assert "if (currentPage <= 4)" in pagination_code
    assert "currentPage >= totalPages - 3" in pagination_code
    assert 'return [1, "ellipsis", currentPage - 1, currentPage, currentPage + 1, "ellipsis", totalPages];' in pagination_code
    assert 'aria-label="页码导航，共 ${totalPages} 页"' in html
    assert 'aria-label="第 ${page} 页，共 ${totalPages} 页"' in html
    assert '<span class="pagination-ellipsis" aria-hidden="true">…</span>' in html


def test_guest_ui_hides_mutations_and_exposes_family_sharing_controls():
    html = INDEX_HTML.read_text(encoding="utf-8")

    assert ".guest-mode [data-family-only]" in html
    assert 'id="add-book" class="primary-btn" type="button" data-family-only' in html
    assert 'id="add-category-nav"' in html and 'data-family-only' in html
    assert 'id="manage-category-nav"' not in html
    assert '<dialog id="add-dialog" class="entry-dialog" data-family-only>' in html
    assert 'id="reading-footprint-form" class="family-review-form" data-family-only' in html
    assert 'id="book-sharing-level"' in html
    assert 'class="field story-sharing-level"' in html
    assert 'id="footprint-sharing-level"' in html
    assert 'document.body.classList.toggle("guest-mode", user.guest === true)' in html
    assert 'byId("logout-link").href = user.guest ? "/auth/login" : "/auth/logout"' in html


def test_shelf_limits_category_tags_and_category_manager_supports_replacement():
    html = INDEX_HTML.read_text(encoding="utf-8")
    render_books = re.search(
        r"function renderBooks\(\) \{(.*?)\n\s+function storyText",
        html,
        re.DOTALL,
    )
    delete_category = re.search(
        r"async function deleteCategory\(event\) \{(.*?)\n\s+async function loadAllBooks",
        html,
        re.DOTALL,
    )

    assert render_books is not None
    assert delete_category is not None
    assert ".slice(0, 2)" in render_books.group(1)
    assert ".slice(0, 3)" not in render_books.group(1)
    assert 'id="category-delete-dialog"' in html
    assert 'id="category-delete-name"' in html
    assert 'id="category-replacement-name"' in html
    assert 'id="open-category-delete"' in html
    assert 'byId("open-category-delete").addEventListener("click", openCategoryDeleteDialog)' in html
    assert "管理分类 · 删除并替换" in html
    assert "method: \"DELETE\"" in delete_category.group(1)
    assert "body: JSON.stringify({ name, replacement })" in delete_category.group(1)
    assert "state.category === name" in delete_category.group(1)


def test_book_detail_can_add_or_remove_category_assignments():
    html = INDEX_HTML.read_text(encoding="utf-8")
    render_categories = re.search(
        r"function renderDetailCategories\(book\) \{(.*?)\n\s+async function saveBookCategories",
        html,
        re.DOTALL,
    )
    save_categories = re.search(
        r"async function saveBookCategories\(categories\) \{(.*?)\n\s+function updateFootprintFields",
        html,
        re.DOTALL,
    )

    assert render_categories is not None
    assert save_categories is not None
    assert 'id="detail-book-categories"' in html
    assert 'class="detail-category-picker" data-family-only' in render_categories.group(1)
    assert 'data-remove-category="${escapeHtml(category)}"' in render_categories.group(1)
    assert 'data-add-category="${escapeHtml(category)}"' in render_categories.group(1)
    assert "detail-category-remove" in render_categories.group(1)
    assert 'method: "PATCH"' in save_categories.group(1)
    assert "JSON.stringify({ categories })" in save_categories.group(1)
    assert "renderDetailCategories(updated)" in save_categories.group(1)
    assert 'if (container.dataset.saving === "true") return;' in save_categories.group(1)


def test_book_deletion_requires_confirmation_and_refreshes_the_shelf():
    html = INDEX_HTML.read_text(encoding="utf-8")
    delete_book = re.search(
        r"async function deleteActiveBook\(\) \{(.*?)\n\s+async function loadAllBooks",
        html,
        re.DOTALL,
    )
    sharing_control = re.search(
        r'<label class="book-sharing-control" data-family-only>(.*?)</label>',
        html,
        re.DOTALL,
    )

    assert delete_book is not None
    assert sharing_control is not None
    assert 'id="delete-book" class="delete-book-button" data-family-only' in html
    assert html.count('id="delete-book"') == 1
    assert sharing_control.group(1).index('id="delete-book"') > sharing_control.group(1).index("</select>")
    assert ".delete-book-button { display: inline-flex;" in html
    assert "border: 1px solid rgba(164,74,66,.34)" in html
    assert 'id="delete-book-dialog" class="delete-book-dialog" data-family-only' in html
    assert 'id="delete-book-name"' in html
    assert "阅读故事和封面也会一并删除" in html
    assert 'method: "DELETE"' in delete_book.group(1)
    assert "state.books = state.books.filter((item) => item.id !== book.id)" in delete_book.group(1)
    assert 'api("/api/categories")' in delete_book.group(1)
    assert "showShelf({ animateBookReturn: false })" in delete_book.group(1)
    assert 'byId("confirm-delete-book").addEventListener("click", deleteActiveBook)' in html
    assert 'byId("delete-book")?.addEventListener("click", openDeleteBookConfirmation)' in html


def test_book_detail_edits_douban_link_beside_title_and_shares_scope_inline():
    html = INDEX_HTML.read_text(encoding="utf-8")
    save_douban_link = re.search(
        r"async function saveDoubanLink\(event\) \{(.*?)\n\s+function renderDetailCategories",
        html,
        re.DOTALL,
    )
    book_detail = re.search(
        r"async function openBook\(bookId, \{ preservePosition = false \} = \{\}(.*?)\n\s+byId\(\"show-reading-footprints\"\)",
        html,
        re.DOTALL,
    )

    assert save_douban_link is not None
    assert book_detail is not None
    assert 'id="detail-douban-link"' in html
    assert 'id="detail-douban-form"' in html
    assert 'id="detail-douban-input"' in html
    assert "updateDetailDoubanLink(book)" in book_detail.group(1)
    assert 'body: JSON.stringify({ douban_url: doubanUrl })' in save_douban_link.group(1)
    assert "updateBookInCatalog(updated)" in save_douban_link.group(1)
    assert 'byId("detail-douban-form").addEventListener("submit", saveDoubanLink)' in html
    assert '<label class="book-sharing-control" data-family-only><span>书籍共享范围</span>' in html
    assert ".book-sharing-control .field:focus-visible" in html
    assert 'class="back-to-shelf story-drawer-trigger"' in html


def test_detail_cover_input_is_activatable_and_upload_refreshes_the_cover():
    html = INDEX_HTML.read_text(encoding="utf-8")
    cover_markup = re.search(
        r"const upload = includeUpload.*?\n\s+: \"\";",
        html,
        re.DOTALL,
    )
    upload_function = re.search(
        r"async function uploadDetailCover\(event\) \{(.*?)\n\s+async function addBook",
        html,
        re.DOTALL,
    )

    assert cover_markup is not None
    assert upload_function is not None
    assert 'id="detail-cover-file"' in cover_markup.group(0)
    assert 'type="file" accept="image/png,image/jpeg,image/gif,image/webp">' in cover_markup.group(0)
    assert "detail-cover-file" in html
    assert ".cover-upload input[type=\"file\"]" in html
    assert "clip: rect(0, 0, 0, 0)" in html
    assert "hidden></label>" not in cover_markup.group(0)
    assert 'method: "POST"' in upload_function.group(1)
    assert "updateBookInCatalog(book);" in upload_function.group(1)
    assert "await openBook(state.activeBook.id, { preservePosition: true });" in upload_function.group(1)


def test_story_details_expand_after_five_and_support_purchase_and_finished_events():
    html = INDEX_HTML.read_text(encoding="utf-8")
    footprints = re.search(
        r"function renderReadingFootprints\(footprints, showAll = false\) \{(.*?)\n\s+function bindStorySharingControls",
        html,
        re.DOTALL,
    )
    story_text = re.search(
        r"function storyText\(story\) \{(.*?)\n\s+function renderStories",
        html,
        re.DOTALL,
    )

    assert footprints is not None
    assert story_text is not None
    assert "footprints.slice(0, 5)" in footprints.group(1)
    assert "footprints.length > 5" in footprints.group(1)
    assert ">全部故事</button>" in footprints.group(1)
    assert "renderReadingFootprints(footprints, true)" in html
    assert "purchase_story" in footprints.group(1)
    assert '<article class="story-card reading-footprint-card">' in footprints.group(1)
    assert 'class="story-member"' in footprints.group(1)
    assert 'class="story-copy"' in footprints.group(1)
    assert 'class="story-date"' in footprints.group(1)
    assert 'story.event_type === "finished"' in story_text.group(1)
    assert '<option value="finished">阅读完毕</option>' in html
    assert '<label class="form-label">买书故事<textarea' in html
    assert 'id="purchase-mood"' not in html
    assert 'id="problem-to-solve"' not in html


def test_book_detail_shows_family_footprints_in_a_side_drawer():
    html = INDEX_HTML.read_text(encoding="utf-8")
    open_book = re.search(
        r"async function openBook\(bookId, \{ preservePosition = false \} = \{\}(.*?)\n\s+function updateFootprintFields",
        html,
        re.DOTALL,
    )
    drawer_open = re.search(
        r'byId\("show-reading-footprints"\)\.addEventListener\("click", \(\) => \{(.*?)\n\s+\}\);',
        html,
        re.DOTALL,
    )

    assert open_book is not None
    assert drawer_open is not None
    assert 'id="show-reading-footprints" class="back-to-shelf story-drawer-trigger"' in html
    assert '<span>故事</span>' in html
    assert 'class="view-switch-icon icon-coffee"' in html
    assert ".story-drawer-trigger { display: inline-flex; align-items: center; gap: 6px;" in html
    assert ".reading-footprints-drawer .story-drawer-head strong { font-family: inherit;" in html
    assert 'id="reading-footprints-drawer"' in html
    assert 'id="reading-footprints-drawer-content"' in html
    assert 'byId("reading-footprints-drawer").showModal()' in drawer_open.group(1)
    assert 'byId("reading-footprints-drawer-content")' in open_book.group(1)
    assert "renderReadingFootprints(footprints)" in open_book.group(1)
    assert 'id="reading-footprints"' not in html


def test_new_reading_story_form_compacts_metadata_fields_into_a_row():
    html = INDEX_HTML.read_text(encoding="utf-8")
    story_form = re.search(
        r'<form id="reading-footprint-form".*?</form>',
        html,
        re.DOTALL,
    )

    assert story_form is not None
    assert 'class="footprint-meta-row"' in story_form.group(0)
    assert 'class="form-label">类型' in story_form.group(0)
    assert 'class="form-label">日期' in story_form.group(0)
    assert 'class="form-label">可见范围' in story_form.group(0)
    assert 'id="footprint-reflection"' in story_form.group(0)
    assert ".footprint-meta-row { display: grid; grid-template-columns:" in html
    assert ".footprint-meta-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }" in html


def test_story_book_links_open_a_right_drawer_without_related_stories():
    html = INDEX_HTML.read_text(encoding="utf-8")
    render_stories = re.search(
        r"function renderStories\(\) \{(.*?)\n\s+async function openStoryBook",
        html,
        re.DOTALL,
    )
    story_drawer = re.search(
        r"async function openStoryBook\(bookId\) \{(.*?)\n\s+async function loadStories",
        html,
        re.DOTALL,
    )

    assert render_stories is not None
    assert story_drawer is not None
    assert "openStoryBook(button.dataset.bookId)" in render_stories.group(1)
    assert "openBook(button.dataset.bookId" not in render_stories.group(1)
    assert 'id="story-book-drawer" class="story-book-drawer"' in html
    assert "inset: 0 0 0 auto" in html
    assert "/api/books/${encodeURIComponent(bookId)}" in story_drawer.group(1)
    assert "/reading-footprints" not in story_drawer.group(1)
    assert "state.stories" not in story_drawer.group(1)
    assert "story-drawer-title" in story_drawer.group(1)
    assert "story-drawer-section" in story_drawer.group(1)


def test_book_opening_and_closing_motion_does_not_render_a_hand():
    html = INDEX_HTML.read_text(encoding="utf-8")
    setup_motion = re.search(
        r"function setupBookMotion\(book, sourceRect, opening\) \{(.*?)\n\s+async function playBookMotion",
        html,
        re.DOTALL,
    )
    play_motion = re.search(
        r"async function playBookMotion\(book, sourceRect, opening\) \{(.*?)\n\s+async function fadeBookMotion",
        html,
        re.DOTALL,
    )

    assert setup_motion is not None
    assert play_motion is not None
    assert 'id="book-motion-stage"' in html
    assert "book-motion-hand" not in html
    assert "hand" not in setup_motion.group(1)
    assert "hand" not in play_motion.group(1)
    assert 'cover.style.transform = opening ? "rotateY(-158deg)" : "rotateY(0deg)"' in play_motion.group(1)


def test_portrait_covers_are_centered_with_white_letterboxing():
    html = INDEX_HTML.read_text(encoding="utf-8")
    orientation = re.search(
        r"function bindCoverImages\(container\) \{(.*?)\n\s+function renderCategories",
        html,
        re.DOTALL,
    )

    assert orientation is not None
    assert "image.naturalHeight > image.naturalWidth" in orientation.group(1)
    assert 'image.classList.toggle("is-portrait"' in orientation.group(1)
    assert ".book-cover img.cover-image.is-portrait" in html
    assert "top: 50%; left: 50%; width: 84%; height: 84%;" in html
    assert ".detail-cover-with-upload img.cover-image.is-portrait" in html
    assert "background: #fff;" in re.search(r"\.book-cover\s*\{([^}]+)\}", html).group(1)
    assert "bindCoverImages(stage)" in html
    assert "bindCoverImages(byId(\"book-grid\"))" in html
    assert "bindCoverImages(byId(\"story-feed\"))" in html


def test_stories_support_likes_threaded_comments_and_burn_after_read_messages():
    html = INDEX_HTML.read_text(encoding="utf-8")
    social_actions = re.search(
        r"function storySocialActions\(story, bookTitle\) \{(.*?)\n\s+function bindStorySocialControls",
        html,
        re.DOTALL,
    )
    comment_renderer = re.search(
        r"function renderDiscussionComment\(comment\) \{(.*?)\n\s+function bindDiscussionControls",
        html,
        re.DOTALL,
    )

    assert social_actions is not None
    assert comment_renderer is not None
    assert 'id="messages-trigger"' in html
    assert 'id="messages-dialog"' in html
    assert 'id="story-discussion-dialog"' in html
    assert 'data-story-like="${storyId}"' in social_actions.group(1)
    assert 'data-story-discuss="${storyId}"' in social_actions.group(1)
    assert "comment.replies || []).map(renderDiscussionComment)" in comment_renderer.group(1)
    assert 'const messages = await api("/api/messages")' in html
    assert 'api("/api/messages/clear"' in html
    assert 'byId("messages-dialog").addEventListener("close", clearOpenedMessages)' in html
    assert 'api("/api/messages/count")' in html
    assert "/api/reading-comments/${encodeURIComponent(button.dataset.commentLike)}/like" in html
    assert "story_shared: `发表了${bookTitle}的故事`" in html
    assert ".footprint-meta-row .field { box-sizing: border-box; height: 40px; min-height: 40px;" in html


def test_family_statistics_and_category_distribution_controls_are_available():
    html = INDEX_HTML.read_text(encoding="utf-8")

    assert 'id="open-annual-statistics"' in html
    assert 'id="book-count-summary" class="library-total"' in html
    assert 'id="category-distribution-trigger" class="statistics-icon-trigger" type="button"' in html
    assert '<strong id="book-count">—</strong><span>本藏书</span>' in html
    assert 'id="statistics-drawer"' in html
    assert 'id="annual-statistics-year"' in html
    assert 'id="category-distribution-chart"' in html
    assert 'id="popular-stories-list"' in html
    assert 'id="popular-readers-list"' in html
    assert '["books_read", "读完书目"]' in html
    assert '["stories_published", "发表故事"]' in html
    assert '["likes_given", "送出点赞"]' in html
    assert '["comments_on_others", "评论他人故事"]' in html
    assert '["stories_liked", "获赞故事（去重）"]' in html
    assert '["stories_commented", "获评论故事"]' in html
    assert '`/api/statistics/annual?year=${encodeURIComponent(year)}`' in html
    assert 'api("/api/statistics/categories")' in html
    assert 'data.most_stories, "条"' in html
    assert 'data.most_readers, "人"' in html
    assert 'books.slice(0, 5)' in html
    assert "background: linear-gradient(135deg, rgba(84,136,216,.2), rgba(66,161,125,.16), rgba(217,154,63,.18));" in html
    assert "padding: 0; border: 0; border-radius: 9px;" in html
    assert ".statistics-icon-bar-blue { stroke: #5488d8; }" in html
    assert ".statistics-icon-bar-green { stroke: #42a17d; }" in html
    assert ".statistics-icon-bar-orange { stroke: #d99a3f; }" in html
    assert ".category-chart-track { display: block; width: 100%;" in html
    assert ".category-chart-bar { display: block; height: 100%; border-radius: inherit; background: var(--green); }" in html
    assert "const width = Math.min(100, count / maximum * 100);" in html
    assert 'byId("statistics-drawer").addEventListener("close"' in html
