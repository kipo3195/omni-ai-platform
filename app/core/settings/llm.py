from dataclasses import dataclass

from app.core.settings.env import env_bool, env_csv, env_str


@dataclass(frozen=True)
class LlmSettings:
    """공통 provider 연결 정보와 기능별 설정이 없을 때 사용할 모델."""

    llm_provider: str = env_str("LLM_PROVIDER", "openrouter")
    groq_api_key: str = env_str("GROQ_API_KEY")
    groq_model: str = env_str("GROQ_MODEL", "openai/gpt-oss-120b")
    openrouter_api_key: str = env_str("OPENROUTER_API_KEY")
    openrouter_model: str = env_str(
        "OPENROUTER_MODEL", "google/gemini-3.5-flash-lite"
    )
    # 빈 순서는 OpenRouter 기본 라우팅을 사용한다.
    openrouter_provider_order: tuple[str, ...] = env_csv("OPENROUTER_PROVIDER_ORDER")
    # false 설정에서 오류가 발생한 이력이 있다. 원인은 아직 확인되지 않았다.
    openrouter_allow_fallbacks: bool = env_bool("OPENROUTER_ALLOW_FALLBACKS", "true")
