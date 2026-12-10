from app.core.config import Settings
from app.features.message_audio_summary.generator import SpeechPartsGenerator
from app.features.message_audio_summary.repository import MariaDbExecutionRepository
from app.features.message_audio_summary.service import MessageAudioSummaryService
from app.shared.llm.client.base import LlmClient
from app.shared.mariadb import MariaDbConnections


def create_message_audio_summary_service(
    *, settings: Settings, llm_client: LlmClient
) -> MessageAudioSummaryService:
    return MessageAudioSummaryService(
        repository=MariaDbExecutionRepository(
            MariaDbConnections(
                settings.datasource_url,
                settings.datasource_username,
                settings.datasource_password,
            )
        ),
        generator=SpeechPartsGenerator(llm_client),
        llm_timeout_seconds=settings.message_audio_summary_llm_timeout_seconds,
        lease_seconds=settings.message_audio_summary_execution_lease_seconds,
        recovery_poll_seconds=settings.message_audio_summary_recovery_poll_interval_seconds,
        max_attempts=settings.message_audio_summary_max_attempts,
        retry_initial_seconds=settings.message_audio_summary_retry_initial_seconds,
        callback_base_url=settings.message_audio_summary_callback_base_url,
        callback_timeout_seconds=settings.message_audio_summary_callback_timeout_seconds,
        callback_max_attempts=settings.message_audio_summary_callback_max_attempts,
    )
