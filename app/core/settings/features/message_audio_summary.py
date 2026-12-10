from dataclasses import dataclass

from app.core.settings.env import env_float, env_int, env_str


@dataclass(frozen=True)
class MessageAudioSummarySettings:
    message_audio_summary_llm_provider: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_LLM_PROVIDER"
    )
    message_audio_summary_llm_model: str = env_str("MESSAGE_AUDIO_SUMMARY_LLM_MODEL")
    message_audio_summary_llm_timeout_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_LLM_TIMEOUT_SECONDS", "120"
    )
    message_audio_summary_execution_lease_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_EXECUTION_LEASE_SECONDS", "180"
    )
    message_audio_summary_recovery_poll_interval_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_RECOVERY_POLL_INTERVAL_SECONDS", "5"
    )
    message_audio_summary_max_attempts: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_MAX_ATTEMPTS", "3"
    )
    message_audio_summary_retry_initial_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_RETRY_INITIAL_SECONDS", "5"
    )
    message_audio_summary_callback_base_url: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_CALLBACK_BASE_URL"
    )
    message_audio_summary_callback_timeout_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_CALLBACK_TIMEOUT_SECONDS", "5"
    )
    message_audio_summary_callback_max_attempts: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_CALLBACK_MAX_ATTEMPTS", "3"
    )
