from cuaboss.cli import startup_text


def test_startup_text_shows_one_shared_endpoint():
    endpoint = "https://example.trycloudflare.com/secret/mcp"
    text = startup_text(
        {"width": 1280, "height": 800},
        endpoint,
        public=True,
        color=False,
        width=100,
    )

    assert text.count(endpoint) == 1
    assert "MCP ENDPOINT" in text
    assert "ChatGPT" in text and "Claude" in text and "Gemini" in text
    assert "Plugins > + > Add custom MCP server" in text
    assert "Authentication: None" in text
    assert 'gemini mcp add --transport http cuaboss "<endpoint above>"' in text
    assert "PUBLIC HTTPS" in text


def test_startup_text_explains_local_mode():
    text = startup_text(
        {"width": 1280, "height": 800},
        "http://127.0.0.1:8765/secret/mcp",
        public=False,
        color=False,
        width=100,
    )

    assert "LOCAL ONLY" in text
    assert "Secure MCP Tunnel" in text
