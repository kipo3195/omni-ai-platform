from dataclasses import dataclass

from app.core.settings.env import env_float, env_int, env_str


@dataclass(frozen=True)
class ReturnedMessageSettings:
    """Returned Message Topics의 LLM, 비동기 실행, callback 설정."""

    returned_message_topics_llm_provider: str = env_str(
        "RETURNED_MESSAGE_TOPICS_LLM_PROVIDER"
    )
    returned_message_topics_llm_model: str = env_str(
        "RETURNED_MESSAGE_TOPICS_LLM_MODEL"
    )
    # 선택된 메시지의 주제와 사유를 분석하는 LLM 호출.
    returned_message_topics_analysis_llm_provider: str = env_str(
        "RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_PROVIDER"
    )
    returned_message_topics_analysis_llm_model: str = env_str(
        "RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_MODEL"
    )

    # 비동기 worker와 실행 복구 주기.
    returned_message_worker_count: int = env_int("RETURNED_MESSAGE_WORKER_COUNT", "2")
    returned_message_execution_lease_seconds: float = env_float(
        "RETURNED_MESSAGE_EXECUTION_LEASE_SECONDS", "900"
    )
    returned_message_recovery_poll_interval_seconds: float = env_float(
        "RETURNED_MESSAGE_RECOVERY_POLL_INTERVAL_SECONDS", "5"
    )

    # base_url이 비어 있으면 callback worker를 시작하지 않는다.
    returned_message_callback_base_url: str = env_str(
        "RETURNED_MESSAGE_CALLBACK_BASE_URL"
    )
    returned_message_callback_timeout_seconds: float = env_float(
        "RETURNED_MESSAGE_CALLBACK_TIMEOUT_SECONDS", "5"
    )
    returned_message_callback_poll_interval_seconds: float = env_float(
        "RETURNED_MESSAGE_CALLBACK_POLL_INTERVAL_SECONDS", "1"
    )
    returned_message_callback_max_attempts: int = env_int(
        "RETURNED_MESSAGE_CALLBACK_MAX_ATTEMPTS", "3"
    )
