from pathlib import Path


APP_JS = Path(__file__).parents[1] / "app.js"


def test_chat_request_ids_are_attached_to_assistant_messages_only_in_development():
    source = APP_JS.read_text(encoding="utf-8")

    assert "typeof result.request_id === 'string'" in source
    assert "typeof result.development === 'boolean'" in source
    assert "bodyRequestId || response.headers.get('X-Request-ID')" in source
    assert "response.headers.get('X-FF-Development') === 'true'" in source
    assert "target.requestId = bodyRequestId" in source
    assert "target.development = bodyDevelopment === null" in source
    assert "if (result.development) appendChatRequestId(assistantMessage, result.requestId);" in source
    assert "if (error.development) appendChatRequestId(errorMessage, error.requestId);" in source
    assert "appendChatRequestId(userMessage" not in source
    assert "footer.textContent = 'reqid=' + requestId;" in source
