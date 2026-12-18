import json
import logging
import re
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


def render_speech_parts_prompt(
    max_chunk_chars: int | None, max_chunks: int | None
) -> str:
    # Without TTS settings, the response schema still caps parts at 2000 chars / 200 items.
    chunk_chars = max_chunk_chars or MAX_SPEECH_PART_TEXT_CHARS
    chunk_count = max_chunks or 200
    target_min = max(1, round(chunk_chars * 0.75))
    two_total = chunk_chars * 2
    three_total = chunk_chars * 3
    draft_length = two_total + chunk_chars // 5
    length_plan = (
        "핵심 정보와 이를 이해하는 데 필요한 맥락을 선별한 뒤, "
        f"발화 표기를 적용한 전체 ttsText 기준으로 {chunk_chars}자의 배수에 가까운 "
        "목표 분량을 정합니다. 여러 청크가 필요하면 각각 설정 길이에 가깝게 구성합니다."
    )
    if chunk_chars >= 5 and chunk_count >= 3:
        length_plan += (
            f"\n\n초안이 {draft_length}자라면 의미를 유지하며 표현을 압축해 "
            f"{two_total}자 안팎의 두 청크로 구성할 수 있는지 확인합니다. "
            f"필수 내용과 맥락에 세 청크가 필요하다면 전체를 {three_total}자에 가까운 "
            "분량으로 계획하되, 원문에 있는 전달 가치가 높은 정보만 사용합니다."
        )

    prompt = SYSTEM_PROMPT
    # These fixed examples assume a particular chunk size and can contradict settings.
    for name in ("DEFAULT_DISTRIBUTION_EXAMPLES", "DEFAULT_EXAMPLES"):
        prompt, removed = re.subn(
            rf"\{{\{{{name}_START\}}\}}.*?\{{\{{{name}_END\}}\}}",
            "",
            prompt,
            flags=re.DOTALL,
        )
        if removed != 1:
            raise ValueError(f"SpeechParts prompt block is missing: {name}")
    if chunk_chars < 5 or chunk_count < 3:
        prompt, removed = re.subn(
            r"\{\{MULTI_CHUNK_EXAMPLE_START\}\}.*?\{\{MULTI_CHUNK_EXAMPLE_END\}\}",
            "",
            prompt,
            flags=re.DOTALL,
        )
        if removed != 1:
            raise ValueError("SpeechParts prompt block is missing: MULTI_CHUNK_EXAMPLE")

    replacements = {
        "CONTENT_LENGTH_GUIDANCE": length_plan,
        "TARGET_LENGTH_TABLE": "\n".join(
            f"- {count}개 청크: 전체 ttsText 약 {target_min * count}~{chunk_chars * count}자"
            for count in range(1, min(chunk_count, 5) + 1)
        ),
        "MAX_CHUNK_CHARS": str(chunk_chars),
        "TARGET_MIN_CHUNK_CHARS": str(target_min),
        "MAX_CHUNKS": str(chunk_count),
        "MAX_TOTAL_CHARS": str(chunk_chars * chunk_count),
        "DRAFT_LENGTH": str(draft_length),
        "TWO_CHUNK_TOTAL": str(two_total),
        "THREE_CHUNK_MIN": str(target_min * 3),
        "THREE_CHUNK_TOTAL": str(three_total),
        "MULTI_CHUNK_EXAMPLE_START": "",
        "MULTI_CHUNK_EXAMPLE_END": "",
    }
    for name, value in replacements.items():
        prompt = prompt.replace(f"{{{{{name}}}}}", value)
    if unresolved := re.findall(r"\{\{[A-Z_]+\}\}", prompt):
        raise ValueError(f"Unresolved SpeechParts prompt placeholders: {unresolved}")
    return prompt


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
        self._prompt = render_speech_parts_prompt(max_chunk_chars, max_chunks)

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
