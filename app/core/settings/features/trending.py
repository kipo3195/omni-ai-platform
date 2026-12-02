from dataclasses import dataclass

from app.core.settings.env import env_str


@dataclass(frozen=True)
class TrendingSettings:
    """Trending 기능 기본값과 세 LLM 호출 단계별 override."""

    trending_llm_provider: str = env_str("TRENDING_LLM_PROVIDER")
    trending_llm_model: str = env_str("TRENDING_LLM_MODEL")

    # 후보 토픽 평가.
    trending_topic_evaluation_llm_provider: str = env_str(
        "TRENDING_TOPIC_EVALUATION_LLM_PROVIDER"
    )
    trending_topic_evaluation_llm_model: str = env_str(
        "TRENDING_TOPIC_EVALUATION_LLM_MODEL"
    )

    # 뉴스 맥락 평가.
    trending_news_context_evaluation_llm_provider: str = env_str(
        "TRENDING_NEWS_CONTEXT_EVALUATION_LLM_PROVIDER"
    )
    trending_news_context_evaluation_llm_model: str = env_str(
        "TRENDING_NEWS_CONTEXT_EVALUATION_LLM_MODEL"
    )

    # 기본 질문 생성.
    trending_base_question_generation_llm_provider: str = env_str(
        "TRENDING_BASE_QUESTION_GENERATION_LLM_PROVIDER"
    )
    trending_base_question_generation_llm_model: str = env_str(
        "TRENDING_BASE_QUESTION_GENERATION_LLM_MODEL"
    )
