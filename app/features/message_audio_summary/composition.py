from app.core.config import Settings
from app.features.message_audio_summary.audio_storage import AudioStorage
from app.features.message_audio_summary.download import (
    AudioChunkDownloadService,
    MariaDbAudioChunkRepository,
)
from app.features.message_audio_summary.generator import SpeechPartsGenerator
from app.features.message_audio_summary.repository import MariaDbExecutionRepository
from app.features.message_audio_summary.service import MessageAudioSummaryService
from app.features.message_audio_summary.tts_client import GptSoVitsClient
from app.features.message_audio_summary.tts_repository import MariaDbTtsRepository
from app.features.message_audio_summary.tts_worker import TtsWorker
from app.shared.llm.client.base import LlmClient
from app.shared.mariadb import MariaDbConnections


def create_message_audio_summary_service(
    *, settings: Settings, llm_client: LlmClient
) -> MessageAudioSummaryService:
    connections = MariaDbConnections(
        settings.datasource_url,
        settings.datasource_username,
        settings.datasource_password,
    )
    tts_factory = None
    if settings.message_audio_summary_tts_url:
        if (
            not settings.message_audio_summary_tts_ref_audio_path.strip()
            or not settings.message_audio_summary_tts_prompt_text.strip()
        ):
            raise ValueError(
                "TTS reference audio path and transcript are required when TTS is enabled"
            )
        callback_budget = (
            settings.message_audio_summary_callback_timeout_seconds
            * settings.message_audio_summary_callback_max_attempts
            + 10
        )
        if (
            settings.message_audio_summary_tts_lease_seconds
            <= 2 * settings.message_audio_summary_tts_timeout_seconds
            + callback_budget
            + 30
        ):
            raise ValueError(
                "TTS lease must cover inference, storage and callback timeout budgets"
            )
        client = GptSoVitsClient(
            settings.message_audio_summary_tts_url,
            timeout_seconds=settings.message_audio_summary_tts_timeout_seconds,
            max_bytes=settings.message_audio_summary_tts_max_response_bytes,
            auth_header=settings.message_audio_summary_tts_auth_header,
            auth_value=settings.message_audio_summary_tts_auth_value,
            log_error_details=settings.message_audio_summary_tts_log_error_details,
        )
        options = {
            "text_lang": "ko",
            "ref_audio_path": settings.message_audio_summary_tts_ref_audio_path,
            "prompt_text": settings.message_audio_summary_tts_prompt_text,
            "prompt_lang": settings.message_audio_summary_tts_prompt_language,
            "text_split_method": "cut0",
            "batch_size": 1,
            "media_type": "wav",
            "streaming_mode": False,
            "parallel_infer": False,
        }

        def tts_factory(executions, notify):
            return TtsWorker(
                repository=MariaDbTtsRepository(connections),
                executions=executions,
                client=client,
                storage=AudioStorage(
                    settings.message_audio_summary_audio_storage_root,
                    settings.message_audio_summary_tts_max_response_bytes,
                ),
                notify=notify,
                options=options,
                lease_seconds=settings.message_audio_summary_tts_lease_seconds,
                max_attempts=settings.message_audio_summary_tts_max_attempts,
                retry_seconds=settings.message_audio_summary_retry_initial_seconds,
                retention_seconds=settings.message_audio_summary_audio_retention_seconds,
            )

    return MessageAudioSummaryService(
        repository=MariaDbExecutionRepository(connections),
        generator=SpeechPartsGenerator(llm_client),
        llm_timeout_seconds=settings.message_audio_summary_llm_timeout_seconds,
        lease_seconds=settings.message_audio_summary_execution_lease_seconds,
        recovery_poll_seconds=settings.message_audio_summary_recovery_poll_interval_seconds,
        max_attempts=settings.message_audio_summary_max_attempts,
        retry_initial_seconds=settings.message_audio_summary_retry_initial_seconds,
        callback_base_url=settings.message_audio_summary_callback_base_url,
        callback_timeout_seconds=settings.message_audio_summary_callback_timeout_seconds,
        callback_max_attempts=settings.message_audio_summary_callback_max_attempts,
        tts_worker_factory=tts_factory,
    )


def create_audio_chunk_download_service(
    *, settings: Settings
) -> AudioChunkDownloadService:
    return AudioChunkDownloadService(
        MariaDbAudioChunkRepository(
            MariaDbConnections(
                settings.datasource_url,
                settings.datasource_username,
                settings.datasource_password,
            )
        ),
        AudioStorage(settings.message_audio_summary_audio_storage_root),
    )
