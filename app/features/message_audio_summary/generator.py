import json
import logging
import time
from pathlib import Path

from bs4 import BeautifulSoup

from app.features.message_audio_summary.schemas import (
    MAX_SPEECH_PART_TEXT_CHARS,
    MessageContext,
    SpeechPart,
    SpeechParts,
)
from app.shared.llm.client.base import LlmClient
from app.shared.llm.model.request import LlmMessage, LlmRequest

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    Path(__file__).with_name("speech_parts_prompt.md").read_text(encoding="utf-8")
)


def normalize_message(message: MessageContext) -> dict[str, str | None]:
    body = message.body
    if message.body_format == "HTML":
        soup = BeautifulSoup(body, "html.parser")
        for element in soup(["script", "style", "noscript", "template"]):
            element.decompose()
        body = soup.get_text(separator=" ", strip=True)
    body = " ".join(body.split())
    if not body:
        raise ValueError("message has no readable body")
    return {
        "subject": " ".join(message.subject.split()) if message.subject else None,
        "body": body,
    }


def pack_speech_parts(parts: SpeechParts, max_chunk_chars: int) -> SpeechParts:
    packed: list[SpeechPart] = []
    for part in parts.speechParts:
        if len(part.ttsText) > max_chunk_chars:
            raise ValueError("SpeechParts exceeded the configured TTS chunk length")
        if packed:
            previous = packed[-1]
            tts_text = f"{previous.ttsText.rstrip()} {part.ttsText.lstrip()}"
            ui_text = f"{previous.uiText.rstrip()} {part.uiText.lstrip()}"
            if (
                len(tts_text) <= max_chunk_chars
                and len(ui_text) <= MAX_SPEECH_PART_TEXT_CHARS
            ):
                packed[-1] = SpeechPart(
                    chunkIndex=previous.chunkIndex, uiText=ui_text, ttsText=tts_text
                )
                continue
        packed.append(part.model_copy(update={"chunkIndex": len(packed)}))
    return SpeechParts(speechParts=packed)


class SpeechPartsGenerator:
    def __init__(
        self,
        llm_client: LlmClient,
        *,
        max_chunk_chars: int | None = None,
        max_chunks: int | None = None,
    ):
        if (
            max_chunk_chars is not None
            and not 1 <= max_chunk_chars <= MAX_SPEECH_PART_TEXT_CHARS
        ):
            raise ValueError("TTS chunk length must be between 1 and 2000")
        if max_chunks is not None and not 1 <= max_chunks <= 200:
            raise ValueError("TTS chunk count must be between 1 and 200")
        self._llm_client = llm_client
        self._max_chunk_chars = max_chunk_chars
        self._max_chunks = max_chunks
        length_plan = ""
        chunk_limits = []
        if max_chunk_chars is not None:
            length_plan = (
                "핵심 정보와 이를 이해하는 데 필요한 맥락을 선별한 뒤, "
                f"발화 표기를 적용한 전체 ttsText 기준으로 {max_chunk_chars}자의 배수에 가까운 "
                "목표 분량을 정합니다. 여러 청크가 필요하면 각각 설정 길이에 가깝게 구성합니다."
            )
            if max_chunk_chars >= 5 and (max_chunks is None or max_chunks >= 3):
                two_chunks = max_chunk_chars * 2
                three_chunks = max_chunk_chars * 3
                draft_length = two_chunks + max_chunk_chars // 5
                length_plan += (
                    f"\n\n초안이 {draft_length}자라면 의미를 유지하며 표현을 압축해 "
                    f"{two_chunks}자 안팎의 두 청크로 구성할 수 있는지 확인합니다. "
                    f"필수 내용과 맥락에 세 청크가 필요하다면 전체를 {three_chunks}자에 가까운 "
                    "분량으로 계획하되, 원문에 있는 전달 가치가 높은 정보만 사용합니다."
                )
            chunk_limits.extend(
                [
                    f"- 각 ttsText는 공백과 문장부호를 포함해 {max_chunk_chars}자 이하여야 합니다.",
                    "- 이어지는 내용을 상한에 들어가는 만큼 같은 청크에 묶고, 다음 부분을 넣으면 상한을 넘는 위치의 문장 또는 의미 경계에서 분리합니다.",
                ]
            )
        if max_chunks is not None:
            chunk_limits.append(f"- speechParts는 최대 {max_chunks}개입니다.")
        if max_chunk_chars is not None and max_chunks is not None:
            chunk_limits.append(
                f"- 모든 ttsText의 합산 길이는 최대 {max_chunk_chars * max_chunks}자입니다."
            )
        self._prompt = SYSTEM_PROMPT.replace(
            "{{SUMMARY_LENGTH_POLICY}}", length_plan
        ).replace("{{CHUNK_LIMITS}}", "\n".join(chunk_limits))

    async def generate(
        self, message: MessageContext, *, execution_id: str | None = None
    ) -> SpeechParts:
        started = time.monotonic()
        logger.info("SpeechParts LLM request started execution_id=%r", execution_id)
        response = await self._llm_client.generate(
            LlmRequest(
                messages=[
                    LlmMessage(role="system", content=self._prompt),
                    LlmMessage(
                        role="user",
                        content=json.dumps(
                            normalize_message(message), ensure_ascii=False
                        ),
                    ),
                ],
                temperature=0.1,
                response_format={"type": "json_object"},
                max_tokens=10000,
            )
        )
        logger.info(
            "SpeechParts LLM response received execution_id=%r "
            "model=%r response_chars=%s elapsed_ms=%.0f",
            execution_id,
            getattr(response, "model", None),
            len(response.content),
            (time.monotonic() - started) * 1000,
        )
        parts = SpeechParts.model_validate_json(response.content)
        llm_part_count = len(parts.speechParts)
        if self._max_chunk_chars is not None:
            parts = pack_speech_parts(parts, self._max_chunk_chars)
        if self._max_chunks is not None and len(parts.speechParts) > self._max_chunks:
            raise ValueError("SpeechParts exceeded the configured TTS chunk count")
        tts_lengths = [len(part.ttsText) for part in parts.speechParts]
        logger.info(
            "SpeechParts parsed and validated execution_id=%r part_count=%s "
            "ui_chars=%s tts_chars=%s llm_part_count=%s tts_chunk_chars=%s max_chunk_chars=%s",
            execution_id,
            len(parts.speechParts),
            sum(len(part.uiText) for part in parts.speechParts),
            sum(tts_lengths),
            llm_part_count,
            tts_lengths,
            self._max_chunk_chars,
        )
        return parts
