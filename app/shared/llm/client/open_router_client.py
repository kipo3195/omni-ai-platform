from openai import AsyncOpenAI

from app.shared.llm.client.base import LlmClient
from app.shared.llm.model.request import LlmRequest
from app.shared.llm.model.response import LlmResponse


class OpenRouterLlmClient(LlmClient):
    def __init__(
        self,
        api_key: str,
        model: str,
        provider_order: tuple[str, ...] = (),
        allow_fallbacks: bool = True,
    ):
        self.client = AsyncOpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            max_retries=0,
        )
        self.model = model
        self.provider = {"allow_fallbacks": allow_fallbacks}
        if provider_order:
            self.provider["order"] = list(provider_order)

    async def generate(self, request: LlmRequest) -> LlmResponse:
        completion_params = {
            "model": self.model,
            "messages": [
                {"role": message.role, "content": message.content}
                for message in request.messages
            ],
            "temperature": request.temperature,
            "extra_body": {
                "provider": self.provider,
                "reasoning": {"exclude": True},
            },
        }

        if request.response_format is not None:
            completion_params["response_format"] = request.response_format

        if request.max_tokens is not None:
            completion_params["max_tokens"] = request.max_tokens

        response = await self.client.chat.completions.create(**completion_params)

        return LlmResponse(
            content=response.choices[0].message.content or "",
            model=response.model,
            usage=response.usage,
        )
