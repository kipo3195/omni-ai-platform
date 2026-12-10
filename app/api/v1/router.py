from fastapi import APIRouter

from app.features.conversation_start.conversation_start_router import (
    create_conversation_start_router,
)
from app.features.conversation_start.ports import ConversationStartRunner
from app.features.message_audio_summary.router import (
    create_message_audio_summary_router,
)
from app.features.message_audio_summary.service import MessageAudioSummaryService
from app.features.returned_message_topics.execution_service import (
    ReturnedMessageTopicsExecutionService,
)
from app.features.returned_message_topics.returned_message_topics_router import (
    create_returned_message_topics_router,
)
from app.features.trending.ports import TrendingRefresher
from app.features.trending.trending_router import create_trending_router


def create_api_v1_router(
    *,
    conversation_start_runner: ConversationStartRunner,
    returned_message_topics_execution_service: ReturnedMessageTopicsExecutionService,
    trending_refresher: TrendingRefresher,
    message_audio_summary_service: MessageAudioSummaryService,
) -> APIRouter:
    router = APIRouter(prefix="/ai/v1")

    router.include_router(create_conversation_start_router(conversation_start_runner))
    router.include_router(
        create_returned_message_topics_router(returned_message_topics_execution_service)
    )
    router.include_router(create_trending_router(trending_refresher))

    router.include_router(
        create_message_audio_summary_router(message_audio_summary_service)
    )

    return router
