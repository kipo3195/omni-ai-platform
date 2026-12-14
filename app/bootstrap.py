from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.router import create_api_v1_router
from app.core.config import settings
from app.core.logging_config import setup_logging
from app.features.conversation_start.composition import (
    create_conversation_start_runner,
)
from app.features.message_audio_summary.composition import (
    create_audio_chunk_download_service,
    create_message_audio_summary_service,
)
from app.features.message_audio_summary.download import (
    create_audio_chunk_download_router,
)
from app.features.returned_message_topics.composition import (
    create_returned_message_topics_execution_service,
    create_returned_message_topics_handler,
)
from app.features.trending.composition import create_trending_service
from app.shared.llm.factory import LlmFeature, create_llm_client


def create_app() -> FastAPI:
    setup_logging()

    topic_evaluation_llm_client = create_llm_client(
        settings, LlmFeature.TRENDING_TOPIC_EVALUATION
    )
    news_context_evaluation_llm_client = create_llm_client(
        settings, LlmFeature.TRENDING_NEWS_CONTEXT_EVALUATION
    )
    base_question_generation_llm_client = create_llm_client(
        settings, LlmFeature.TRENDING_BASE_QUESTION_GENERATION
    )
    returned_message_topics_analysis_llm_client = create_llm_client(
        settings, LlmFeature.RETURNED_MESSAGE_TOPICS_ANALYSIS
    )

    trending_service = create_trending_service(
        topic_evaluation_llm_client=topic_evaluation_llm_client,
        news_context_evaluation_llm_client=news_context_evaluation_llm_client,
        base_question_generation_llm_client=base_question_generation_llm_client,
    )

    conversation_start_runner = create_conversation_start_runner(
        trending_context_provider=trending_service,
    )
    returned_message_topics_handler = create_returned_message_topics_handler(
        llm_client=returned_message_topics_analysis_llm_client,
    )
    returned_message_topics_execution_service = (
        create_returned_message_topics_execution_service(
            handler=returned_message_topics_handler,
            datasource_url=settings.datasource_url,
            datasource_username=settings.datasource_username,
            datasource_password=settings.datasource_password,
            worker_count=settings.returned_message_worker_count,
            execution_lease_seconds=(settings.returned_message_execution_lease_seconds),
            recovery_poll_interval_seconds=(
                settings.returned_message_recovery_poll_interval_seconds
            ),
            callback_base_url=settings.returned_message_callback_base_url,
            callback_timeout_seconds=(
                settings.returned_message_callback_timeout_seconds
            ),
            callback_poll_interval_seconds=(
                settings.returned_message_callback_poll_interval_seconds
            ),
            callback_max_attempts=(settings.returned_message_callback_max_attempts),
        )
    )

    message_audio_summary_service = create_message_audio_summary_service(
        settings=settings,
        llm_client=create_llm_client(settings, LlmFeature.MESSAGE_AUDIO_SUMMARY),
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        returned_message_topics_execution_service.start()
        message_audio_summary_service.start()
        try:
            yield
        finally:
            message_audio_summary_service.close()
            returned_message_topics_execution_service.close()

    app = FastAPI(
        title="Omni AI Platform",
        lifespan=lifespan,
    )

    app.include_router(
        create_api_v1_router(
            conversation_start_runner=conversation_start_runner,
            returned_message_topics_execution_service=(
                returned_message_topics_execution_service
            ),
            trending_refresher=trending_service,
            message_audio_summary_service=message_audio_summary_service,
        )
    )

    app.include_router(
        create_audio_chunk_download_router(
            create_audio_chunk_download_service(settings=settings),
            auth_header=settings.message_audio_summary_download_auth_header,
            auth_value=settings.message_audio_summary_download_auth_value,
        ),
        prefix="/ai/v1",
    )

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    return app
