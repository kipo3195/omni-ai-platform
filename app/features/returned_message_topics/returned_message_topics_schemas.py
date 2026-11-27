from datetime import datetime
from enum import Enum
from typing import Literal

from pydantic import Field, model_validator

from app.features.ai_task.ai_task_schemas import (
    AiTaskRequest,
    AiTaskAcceptedResponse,
    AiTaskError,
    AiTaskFailureResponse,
    AiTaskSuccessResponse,
    ContractModel,
)


class ReturnedMessageSelectedItem(ContractModel):
    source_item_key: str = Field(min_length=1)
    subject: str | None = None
    sequence: int = Field(ge=0)


class ReturnedMessageTopicsInput(ContractModel):
    request_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    absence_period_id: str = Field(min_length=1)
    message_selection_ref: str = Field(min_length=1)
    selected_items: list[ReturnedMessageSelectedItem] = Field(
        min_length=1,
        max_length=30,
    )

    @model_validator(mode="after")
    def validate_selected_items(self) -> "ReturnedMessageTopicsInput":
        source_keys = [item.source_item_key for item in self.selected_items]
        if len(source_keys) != len(set(source_keys)):
            raise ValueError("selected_items source_item_key values must be unique")

        sequences = [item.sequence for item in self.selected_items]
        if len(sequences) != len(set(sequences)):
            raise ValueError("selected_items sequence values must be unique")
        return self


# java의 이 형태와 동일함.
# class ReturnedMessageTopicsRequest
#     extends AiTaskRequest<ReturnedMessageTopicsInput> {
# }
class ReturnedMessageTopicsRequest(AiTaskRequest[ReturnedMessageTopicsInput]):
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]


class ReturnedMessageTopicsAcceptedResponse(AiTaskAcceptedResponse):
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]


class ReturnedMessageTopicsRunningResponse(ContractModel):
    execution_id: str = Field(min_length=1)
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]
    status: Literal["RUNNING"] = "RUNNING"


class ReturnedMessagePriority(str, Enum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    URGENT = "URGENT"
    UNKNOWN = "UNKNOWN"


class ReturnedMessageAnalysisAssessment(ContractModel):
    message_ref: str = Field(min_length=1)
    priority: ReturnedMessagePriority
    priority_reason: str = Field(min_length=1, max_length=50)
    reply_required: bool
    reply_reason: str = Field(min_length=1, max_length=50)
    action_required: bool
    action_reason: str = Field(min_length=1, max_length=50)


class ReturnedMessageAssessment(ReturnedMessageAnalysisAssessment):
    subject: str | None = None


class ReturnedMessageAnalysisTopic(ContractModel):
    topic: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    messages: list[ReturnedMessageAnalysisAssessment] = Field(min_length=1)


class ReturnedMessageTopic(ContractModel):
    topic: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    messages: list[ReturnedMessageAssessment] = Field(min_length=1)


class ReturnedMessageTopicsAnalysis(ContractModel):
    topics: list[ReturnedMessageAnalysisTopic] = Field(min_length=1)


class ReturnedMessageTopicsResult(ContractModel):
    topics: list[ReturnedMessageTopic] = Field(min_length=1)
    generated_at: datetime


class ReturnedMessageTopicsSuccessResponse(
    AiTaskSuccessResponse[ReturnedMessageTopicsResult]
):
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]


class ReturnedMessageTopicsFailureResponse(AiTaskFailureResponse):
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]
    error: AiTaskError


class ReturnedMessageTopicsCancelledResponse(ContractModel):
    execution_id: str = Field(min_length=1)
    task_type: Literal["RETURNED_MESSAGE_TOPICS"]
    contract_version: Literal[2]
    status: Literal["CANCELLED"] = "CANCELLED"


ReturnedMessageTopicsExecutionResponse = (
    ReturnedMessageTopicsAcceptedResponse
    | ReturnedMessageTopicsRunningResponse
    | ReturnedMessageTopicsSuccessResponse
    | ReturnedMessageTopicsFailureResponse
    | ReturnedMessageTopicsCancelledResponse
)
