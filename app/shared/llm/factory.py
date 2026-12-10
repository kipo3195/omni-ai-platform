from enum import StrEnum

from app.shared.llm.client.base import LlmClient
from app.shared.llm.client.groq_client import GroqLlmClient
from app.shared.llm.client.open_router_client import OpenRouterLlmClient
from app.core.config import Settings


class LlmFeature(StrEnum):
    MESSAGE_AUDIO_SUMMARY = "message_audio_summary"
    TRENDING = "trending"
    TRENDING_TOPIC_EVALUATION = "trending_topic_evaluation"
    TRENDING_NEWS_CONTEXT_EVALUATION = "trending_news_context_evaluation"
    TRENDING_BASE_QUESTION_GENERATION = "trending_base_question_generation"
    RETURNED_MESSAGE_TOPICS = "returned_message_topics"
    RETURNED_MESSAGE_TOPICS_ANALYSIS = "returned_message_topics_analysis"


_PARENT_FEATURE = {
    LlmFeature.TRENDING_TOPIC_EVALUATION: LlmFeature.TRENDING,
    LlmFeature.TRENDING_NEWS_CONTEXT_EVALUATION: LlmFeature.TRENDING,
    LlmFeature.TRENDING_BASE_QUESTION_GENERATION: LlmFeature.TRENDING,
    LlmFeature.RETURNED_MESSAGE_TOPICS_ANALYSIS: LlmFeature.RETURNED_MESSAGE_TOPICS,
}


def create_llm_client(
    settings: Settings, feature: LlmFeature | None = None
) -> LlmClient:
    # 단계별 값 -> 기능별 값 -> 공통 값. provider가 달라지면 상위 모델은 상속하지 않는다.
    parent = _PARENT_FEATURE.get(feature)
    parent_provider = (
        getattr(settings, f"{parent.value}_llm_provider") if parent else ""
    )
    parent_model = getattr(settings, f"{parent.value}_llm_model") if parent else ""
    feature_provider = (
        getattr(settings, f"{feature.value}_llm_provider") if feature else ""
    )
    feature_model = (
        getattr(settings, f"{feature.value}_llm_model") if feature else ""
    )
    inherited_provider = parent_provider or settings.llm_provider
    provider = feature_provider or inherited_provider
    model = feature_model
    if not model and (not feature_provider or feature_provider == inherited_provider):
        model = parent_model

    if provider == "groq":
        return GroqLlmClient(
            api_key=settings.groq_api_key,
            model=model or settings.groq_model,
        )

    elif provider == "openrouter":
        return OpenRouterLlmClient(
            api_key=settings.openrouter_api_key,
            model=model or settings.openrouter_model,
            provider_order=settings.openrouter_provider_order,
            allow_fallbacks=settings.openrouter_allow_fallbacks,
        )

    elif provider == "openai":
        # return OpenAILlmClient(...)
        raise NotImplementedError("OpenAI provider is not implemented")

    raise ValueError(
        f"Unsupported LLM provider: {provider}"
    )
