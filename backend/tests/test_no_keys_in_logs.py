"""API keys must never reach the log: not in a URL, not in a request line."""
import asyncio
import logging

import httpx

from tools.gemini_llm import GeminiLLM


def test_gemini_sends_its_key_in_a_header_not_the_url(monkeypatch):
    seen = {}

    async def fake_post(self, url, headers=None, json=None, **kw):
        seen["url"], seen["headers"] = str(url), headers or {}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ok"}]}}]},
                              request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    llm = GeminiLLM()
    llm.api_key = "SECRET-KEY-123"
    asyncio.run(llm.generate("hi"))
    assert "SECRET-KEY-123" not in seen["url"]
    assert seen["headers"].get("x-goog-api-key") == "SECRET-KEY-123"


def test_httpx_request_lines_are_not_logged():
    import main  # noqa: F401  (sets up logging)
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
