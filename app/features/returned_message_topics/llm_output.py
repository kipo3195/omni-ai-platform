from typing import Literal

from pydantic import Field, StrictBool

from app.features.ai_task.ai_task_schemas import ContractModel
from app.features.returned_message_topics.returned_message_topics_schemas import (
    ReturnedMessageAnalysisAssessment,
    ReturnedMessageAnalysisTopic,
    ReturnedMessagePriority,
    ReturnedMessageTopicsAnalysis,
)


_PRIORITIES = {
    "U": ReturnedMessagePriority.URGENT,
    "H": ReturnedMessagePriority.HIGH,
    "N": ReturnedMessagePriority.NORMAL,
    "L": ReturnedMessagePriority.LOW,
    "X": ReturnedMessagePriority.UNKNOWN,
}


class ReturnedMessageLlmAssessment(ContractModel):
    id: str = Field(min_length=1)
    p: Literal["U", "H", "N", "L", "X"]
    p_r_y: str = Field(min_length=1, max_length=50)
    r: StrictBool
    r_r_y: str = Field(min_length=1, max_length=50)
    a: StrictBool
    a_r_y: str = Field(min_length=1, max_length=50)


class ReturnedMessageLlmTopic(ContractModel):
    t: str = Field(min_length=1)
    s: str = Field(min_length=1)
    m: list[ReturnedMessageLlmAssessment] = Field(min_length=1)


class ReturnedMessageTopicsLlmOutput(ContractModel):
    """Compact provider output; never exposed as the external task contract."""

    topics: list[ReturnedMessageLlmTopic] = Field(min_length=1)

    def to_analysis(self) -> ReturnedMessageTopicsAnalysis:
        return ReturnedMessageTopicsAnalysis(
            topics=[
                ReturnedMessageAnalysisTopic(
                    topic=topic.t,
                    summary=topic.s,
                    messages=[
                        ReturnedMessageAnalysisAssessment(
                            message_ref=message.id,
                            priority=_PRIORITIES[message.p],
                            priority_reason=message.p_r_y,
                            reply_required=message.r,
                            reply_reason=message.r_r_y,
                            action_required=message.a,
                            action_reason=message.a_r_y,
                        )
                        for message in topic.m
                    ],
                )
                for topic in self.topics
            ]
        )
