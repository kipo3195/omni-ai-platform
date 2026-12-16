from dataclasses import dataclass

from app.core.settings.env import env_bool, env_float, env_int, env_str


@dataclass(frozen=True)
class MessageAudioSummarySettings:
    message_audio_summary_download_auth_header: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_DOWNLOAD_AUTH_HEADER", "X-API-Key"
    )
    message_audio_summary_download_auth_value: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_DOWNLOAD_AUTH_VALUE"
    )
    message_audio_summary_tts_url: str = env_str("MESSAGE_AUDIO_SUMMARY_TTS_URL")
    message_audio_summary_tts_provider: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_PROVIDER", "GPTSOVITS"
    )
    message_audio_summary_tts_max_active_executions: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_MAX_ACTIVE_EXECUTIONS", "3"
    )
    message_audio_summary_tts_worker_count: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_WORKER_COUNT", "2"
    )
    message_audio_summary_tts_max_chunk_chars: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_MAX_CHUNK_CHARS", "100"
    )
    message_audio_summary_tts_max_chunks: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_MAX_CHUNKS", "5"
    )
    message_audio_summary_tts_auth_header: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_AUTH_HEADER", "Authorization"
    )
    message_audio_summary_tts_auth_value: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_AUTH_VALUE"
    )
    message_audio_summary_tts_log_error_details: bool = env_bool(
        "MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS", "false"
    )
    message_audio_summary_tts_ref_audio_path: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_REF_AUDIO_PATH"
    )
    message_audio_summary_tts_prompt_text: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_PROMPT_TEXT"
    )
    message_audio_summary_tts_prompt_language: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_TTS_PROMPT_LANGUAGE", "ko"
    )
    message_audio_summary_tts_timeout_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_TTS_TIMEOUT_SECONDS", "300"
    )
    message_audio_summary_tts_lease_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_TTS_LEASE_SECONDS", "900"
    )
    message_audio_summary_tts_max_attempts: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_MAX_ATTEMPTS", "3"
    )
    message_audio_summary_tts_max_response_bytes: int = env_int(
        "MESSAGE_AUDIO_SUMMARY_TTS_MAX_RESPONSE_BYTES", "67108864"
    )
    message_audio_summary_audio_storage_root: str = env_str(
        "MESSAGE_AUDIO_SUMMARY_AUDIO_STORAGE_ROOT", "./data/message-audio-summary"
    )
    message_audio_summary_audio_retention_seconds: float = env_float(
        "MESSAGE_AUDIO_SUMMARY_AUDIO_RETENTION_SECONDS", "86400"
    )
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
