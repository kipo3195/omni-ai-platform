from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.features.ai_task.ai_task_schemas import AiTaskRequest, ContractModel


class IdentityModel(ContractModel):
    @field_validator("*", mode="after")
    @classmethod
    def reject_padded_identity(cls, value, info):
        if info.field_name in {
            "request_id",
            "message_ref",
            "execution_id",
            "tenant_id",
        } and (not value.strip() or value != value.strip()):
            raise ValueError("identifiers must not be blank or padded")
        return value


class MessageContext(IdentityModel):
    message_ref: str = Field(min_length=1, max_length=255)
    subject: str | None = None
    body: str = Field(min_length=1, max_length=200_000)
    body_format: Literal["HTML", "TEXT"]

    @field_validator("body")
    @classmethod
    def nonblank_body(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body must not be blank")
        return value


class Voice(ContractModel):
    type: Literal["D"]


class AudioOptions(ContractModel):
    language: Literal["ko"]
    format: Literal["wav"]


class MessageAudioSummaryInput(IdentityModel):
    request_id: str = Field(min_length=1, max_length=255)
    type: Literal["MESSAGE"]
    message: MessageContext
    voice: Voice
    audio_options: AudioOptions


class MessageAudioSummaryRequest(
    AiTaskRequest[MessageAudioSummaryInput], IdentityModel
):
    execution_id: str = Field(min_length=1, max_length=255)
    tenant_id: str = Field(min_length=1, max_length=255)
    task_type: Literal["MESSAGE_AUDIO_SUMMARY"]
    contract_version: Literal[2]


MAX_SPEECH_PART_TEXT_CHARS = 2000


class SpeechPart(ContractModel):
    chunkIndex: int = Field(ge=0)
    uiText: str = Field(min_length=1, max_length=MAX_SPEECH_PART_TEXT_CHARS)
    ttsText: str = Field(min_length=1, max_length=MAX_SPEECH_PART_TEXT_CHARS)

    @field_validator("uiText", "ttsText")
    @classmethod
    def nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("part text must not be blank")
        return value


class SpeechParts(ContractModel):
    speechParts: list[SpeechPart] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def contiguous_parts(self) -> "SpeechParts":
        if [part.chunkIndex for part in self.speechParts] != list(
            range(len(self.speechParts))
        ):
            raise ValueError("chunkIndex must be ordered and contiguous from zero")
        return self


class UiPart(ContractModel):
    chunkIndex: int
    uiText: str


class AudioChunk(ContractModel):
    chunkIndex: int = Field(ge=0)
    chunkRef: str
    format: Literal["wav"] = "wav"
    durationMs: int = Field(gt=0)
    sizeBytes: int = Field(gt=0)
    expiresAt: str


class AudioResult(ContractModel):
    requestedVoiceType: Literal["D"] = "D"
    voiceType: Literal["D"] = "D"
    audioRef: str
    status: Literal["RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    chunks: list[AudioChunk] = Field(default_factory=list)
    failureReason: str | None = None


class ScriptResult(ContractModel):
    messageRef: str
    uiParts: list[UiPart] | None = None
    audio: list[AudioResult] | None = None


class ExecutionResponse(ContractModel):
    executionId: str
    taskType: Literal["MESSAGE_AUDIO_SUMMARY"] = "MESSAGE_AUDIO_SUMMARY"
    contractVersion: Literal[2] = 2
    status: Literal["ACCEPTED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    result: ScriptResult | None = None
    failureReason: str | None = None
