from dataclasses import replace

from app.core.config import Settings
from app.shared.llm.factory import LlmFeature, create_llm_client


def test_step_clients_use_independent_models_and_providers():
    settings = replace(
        Settings(),
        llm_provider="openrouter",
        openrouter_api_key="test-key",
        openrouter_model="global-model",
        groq_api_key="test-key",
        groq_model="groq-default",
        trending_llm_provider="",
        trending_llm_model="trending-model",
        trending_topic_evaluation_llm_provider="",
        trending_topic_evaluation_llm_model="topic-model",
        trending_news_context_evaluation_llm_provider="",
        trending_news_context_evaluation_llm_model="news-model",
        trending_base_question_generation_llm_provider="",
        trending_base_question_generation_llm_model="question-model",
        returned_message_topics_llm_provider="groq",
        returned_message_topics_llm_model="returned-model",
        returned_message_topics_analysis_llm_provider="",
        returned_message_topics_analysis_llm_model="analysis-model",
    )

    topic = create_llm_client(settings, LlmFeature.TRENDING_TOPIC_EVALUATION)
    news = create_llm_client(settings, LlmFeature.TRENDING_NEWS_CONTEXT_EVALUATION)
    question = create_llm_client(
        settings, LlmFeature.TRENDING_BASE_QUESTION_GENERATION
    )
    returned = create_llm_client(settings, LlmFeature.RETURNED_MESSAGE_TOPICS_ANALYSIS)
    default = create_llm_client(settings)

    assert len({id(topic), id(news), id(question), id(returned)}) == 4
    assert topic.model == "topic-model"
    assert news.model == "news-model"
    assert question.model == "question-model"
    assert returned.model == "analysis-model"
    assert default.model == "global-model"
    assert type(topic).__name__ == "OpenRouterLlmClient"
    assert type(returned).__name__ == "GroqLlmClient"


def test_feature_provider_override_uses_that_providers_default_model():
    settings = replace(
        Settings(),
        llm_provider="openrouter",
        openrouter_model="openrouter-default",
        groq_model="groq-default",
        trending_llm_provider="",
        trending_llm_model="",
        trending_topic_evaluation_llm_provider="",
        trending_topic_evaluation_llm_model="",
        returned_message_topics_llm_provider="groq",
        returned_message_topics_llm_model="",
        returned_message_topics_analysis_llm_provider="",
        returned_message_topics_analysis_llm_model="",
    )

    returned = create_llm_client(settings, LlmFeature.RETURNED_MESSAGE_TOPICS_ANALYSIS)
    trending = create_llm_client(settings, LlmFeature.TRENDING_TOPIC_EVALUATION)

    assert returned.model == "groq-default"
    assert trending.model == "openrouter-default"


def test_step_inherits_feature_model_and_provider():
    settings = replace(
        Settings(),
        llm_provider="openrouter",
        groq_model="groq-default",
        trending_llm_provider="groq",
        trending_llm_model="trending-model",
        trending_topic_evaluation_llm_provider="",
        trending_topic_evaluation_llm_model="",
    )

    client = create_llm_client(settings, LlmFeature.TRENDING_TOPIC_EVALUATION)

    assert type(client).__name__ == "GroqLlmClient"
    assert client.model == "trending-model"


def test_step_provider_override_uses_its_own_default_model():
    settings = replace(
        Settings(),
        llm_provider="openrouter",
        groq_model="groq-default",
        trending_llm_provider="",
        trending_llm_model="openrouter-trending-model",
        trending_topic_evaluation_llm_provider="groq",
        trending_topic_evaluation_llm_model="",
    )

    client = create_llm_client(settings, LlmFeature.TRENDING_TOPIC_EVALUATION)

    assert type(client).__name__ == "GroqLlmClient"
    assert client.model == "groq-default"
