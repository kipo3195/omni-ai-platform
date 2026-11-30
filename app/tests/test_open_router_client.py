import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from openai import AsyncOpenAI

from app.core.config import Settings
from app.shared.llm.client import open_router_client
from app.shared.llm.factory import create_llm_client
from app.shared.llm.model.request import LlmMessage, LlmRequest


@pytest.mark.parametrize(
    ("order", "allow_fallbacks", "expected_provider"),
    [
        (
            ("groq", "coreweave"),
            False,
            {"order": ["groq", "coreweave"], "allow_fallbacks": False},
        ),
        ((), True, {"allow_fallbacks": True}),
    ],
)
def test_openrouter_serializes_provider_at_body_root(
    monkeypatch, order, allow_fallbacks, expected_provider
):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "id": "test-completion",
                "object": "chat.completion",
                "created": 0,
                "model": "google/gemini-3.5-flash-lite",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"ok":true}', "reasoning": "hidden thinking"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "total_tokens": 15,
                },
            },
        )

    monkeypatch.setattr(
        open_router_client,
        "AsyncOpenAI",
        lambda **kwargs: AsyncOpenAI(
            **kwargs,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ),
    )

    async def run():
        client = create_llm_client(
            replace(
                Settings(),
                llm_provider="openrouter",
                openrouter_api_key="test-key",
                openrouter_model="google/gemini-3.5-flash-lite",
                openrouter_provider_order=order,
                openrouter_allow_fallbacks=allow_fallbacks,
            )
        )
        try:
            return await client.generate(
                LlmRequest(
                    messages=[LlmMessage(role="user", content="Hello")],
                    temperature=0,
                    max_tokens=100,
                    response_format={"type": "json_object"},
                )
            )
        finally:
            await client.client.close()

    response = asyncio.run(run())

    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-key"
    body = json.loads(request.content)
    assert body == {
        "model": "google/gemini-3.5-flash-lite",
        "messages": [{"role": "user", "content": "Hello"}],
        "temperature": 0,
        "max_tokens": 100,
        "response_format": {"type": "json_object"},
        "provider": expected_provider,
        "reasoning": {"exclude": True},
    }
    assert response.content == '{"ok":true}'
    assert response.model == body["model"]
    assert response.usage.total_tokens == 15
