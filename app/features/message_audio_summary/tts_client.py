"""HTTP adapters for WAV synthesis providers."""

import json
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

PROVIDER_ERROR_HINTS = {
    "FILE_UNREADABLE": "Check reference audio paths and permissions on the TTS server",
    "REFERENCE_DURATION_INVALID": "Check reference audio duration on the TTS server",
    "DEVICE_MEMORY_EXHAUSTED": "Check TTS device memory and model size",
    "DEVICE_MISMATCH": "Check that TTS models and tensors use the same device",
    "DTYPE_MISMATCH": "Check TTS precision settings and model tensor dtypes",
    "MODEL_SHAPE_MISMATCH": "Check GPT and SoVITS model compatibility",
    "DEVICE_UNSUPPORTED": "Check TTS device support and CPU fallback settings",
    "NO_AUDIO_GENERATED": "Check TTS input text and model configuration",
    "UNCLASSIFIED": "Enable MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS to inspect the provider exception",
}


def provider_error_hint(code: str) -> str:
    if code.startswith("MISSING_"):
        return "Check required TTS request fields and reference voice configuration"
    if code.startswith("UNSUPPORTED_"):
        return "Check request options against the loaded TTS model and API version"
    return PROVIDER_ERROR_HINTS.get(code, PROVIDER_ERROR_HINTS["UNCLASSIFIED"])


def provider_error_code(payload: object) -> str:
    """Classify known upstream messages without logging reflected private input."""
    if not isinstance(payload, dict):
        return "UNCLASSIFIED"
    messages = [payload.get(key) for key in ("message", "Exception", "detail")]
    message = " ".join(value for value in messages if isinstance(value, str)).lower()
    for field, code in (
        ("ref_audio_path", "REFERENCE_AUDIO"),
        ("text", "TEXT"),
        ("text_lang", "TEXT_LANGUAGE"),
        ("prompt_lang", "REFERENCE_LANGUAGE"),
    ):
        if f"{field} is required" in message:
            return f"MISSING_{code}"
    for field, code in (
        ("text_lang", "TEXT_LANGUAGE"),
        ("prompt_lang", "REFERENCE_LANGUAGE"),
        ("media_type", "MEDIA_TYPE"),
        ("text_split_method", "TEXT_SPLIT_METHOD"),
    ):
        if field in message and "not supported" in message:
            return f"UNSUPPORTED_{code}"
    if any(
        marker in message
        for marker in (
            "no such file or directory",
            "filenotfounderror",
            "error opening",
            "failed to open",
        )
    ):
        return "FILE_UNREADABLE"
    if ("3~10" in message or "3-10" in message or "3 and 10" in message) and (
        "audio" in message or "音频" in message
    ):
        return "REFERENCE_DURATION_INVALID"
    for markers, code in (
        (("out of memory",), "DEVICE_MEMORY_EXHAUSTED"),
        (
            (
                "expected all tensors to be on the same device",
                "found at least two devices",
            ),
            "DEVICE_MISMATCH",
        ),
        (("must have the same dtype", "expected scalar type"), "DTYPE_MISMATCH"),
        (
            ("size mismatch for", "shapes cannot be multiplied"),
            "MODEL_SHAPE_MISMATCH",
        ),
        (
            (
                "not implemented for 'mps'",
                "not implemented for the mps device",
                "torch not compiled with cuda",
                "not linked with support for mps",
            ),
            "DEVICE_UNSUPPORTED",
        ),
        (
            ("tts produced no audio", "stream produced no pcm audio"),
            "NO_AUDIO_GENERATED",
        ),
    ):
        if any(marker in message for marker in markers):
            return code
    return "UNCLASSIFIED"


def provider_error_detail(payload: object, redact_values: tuple[str, ...]) -> str:
    """Extract bounded diagnostic fields; this is an opt-in, best-effort redaction."""
    if not isinstance(payload, dict):
        return "<no error fields>"
    fields = []
    for key in ("message", "Exception", "detail"):
        value = payload.get(key)
        if isinstance(value, str):
            fields.append(f"{key}: {value}")
    detail = " | ".join(fields) or "<no error fields>"
    variants = set()
    for value in redact_values:
        if value:
            variants.add(value)
            variants.add(json.dumps(value, ensure_ascii=True)[1:-1])
            variants.add(json.dumps(value, ensure_ascii=False)[1:-1])
    # Redact before truncation so long/overlapping inputs cannot leak a prefix.
    for value in sorted(variants, key=len, reverse=True):
        detail = detail.replace(value, "[REDACTED]")
    return detail[:1000]


def read_provider_error(
    response: httpx.Response,
    started: float,
    timeout: float,
    *,
    include_details: bool = False,
    redact_values: tuple[str, ...] = (),
) -> tuple[str, str, str | None]:
    """Read a bounded response; diagnostic fields are only extracted on opt-in."""
    body = bytearray()
    try:
        for data in response.iter_bytes(chunk_size=512):
            if time.monotonic() - started > timeout:
                return "UNCLASSIFIED", "timeout", None
            if len(body) + len(data) > 8192:
                return "UNCLASSIFIED", "oversized", None
            body.extend(data)
    except httpx.HTTPError:
        return "UNCLASSIFIED", "unavailable", None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return "UNCLASSIFIED", "non_json", None
    detail = provider_error_detail(payload, redact_values) if include_details else None
    return provider_error_code(payload), "json", detail


class TtsError(RuntimeError):
    def __init__(
        self,
        reason: str,
        *,
        retryable: bool = False,
        http_status: int | None = None,
        provider_code: str | None = None,
        error_body_state: str | None = None,
    ):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable
        self.http_status = http_status
        self.provider_code = provider_code
        self.error_body_state = error_body_state


@dataclass(frozen=True)
class TtsTiming:
    request_seconds: float
    provider_metrics: dict[str, float]


class WavTtsClient:
    provider: str
    metrics_headers: tuple[str, ...] = ()

    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 300,
        max_bytes: int = 64 * 1024 * 1024,
        auth_header: str = "Authorization",
        auth_value: str = "",
        log_error_details: bool = False,
    ):
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("TTS URL must be an absolute HTTP(S) endpoint")
        if parsed.username or parsed.password or parsed.fragment or parsed.query:
            raise ValueError("use the TTS auth header for credentials")
        if timeout_seconds <= 0 or max_bytes <= 0:
            raise ValueError("TTS timeout and response limit must be positive")
        self.url = url
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.headers = {auth_header: auth_value} if auth_value else {}
        self.log_error_details = log_error_details

    def request_body(self, text: str, options: dict) -> dict:
        return {**options, "text": text}

    def synthesize(
        self, text: str, options: dict, target: Path, *, trace: str
    ) -> TtsTiming:
        started = time.monotonic()
        logger.info(
            "TTS request started %s text_chars=%s ref_audio_configured=%s prompt_text_chars=%s",
            trace,
            len(text),
            bool(options.get("ref_audio_path")),
            len(options.get("prompt_text", "")),
        )
        try:
            # No automatic transport retry: a timed-out remote inference may
            # still be running. Only explicit HTTP rejections are retried.
            with (
                httpx.Client(
                    timeout=self.timeout_seconds, follow_redirects=False
                ) as client,
                client.stream(
                    "POST",
                    self.url,
                    json=self.request_body(text, options),
                    headers=self.headers,
                ) as response,
            ):
                logger.info(
                    "TTS response headers %s http_status=%s content_type=%r",
                    trace,
                    response.status_code,
                    response.headers.get("content-type", "")[:100],
                )
                if response.status_code != 200:
                    redactions = [text, self.url]
                    redactions.extend(self.headers.values())
                    for value in self.headers.values():
                        if value.lower().startswith(("bearer ", "basic ")):
                            redactions.append(value.split(" ", 1)[1])
                    for key in ("prompt_text", "ref_audio_path"):
                        value = options.get(key)
                        if isinstance(value, str):
                            redactions.append(value)
                    redactions.extend(options.get("aux_ref_audio_paths") or [])
                    code, body_state, detail = read_provider_error(
                        response,
                        started,
                        self.timeout_seconds,
                        include_details=self.log_error_details,
                        redact_values=tuple(redactions),
                    )
                    logger.warning(
                        "TTS request rejected %s http_status=%s provider_error_code=%s error_body_state=%s diagnostic_hint=%r",
                        trace,
                        response.status_code,
                        code,
                        body_state,
                        provider_error_hint(code),
                    )
                    if detail is not None:
                        logger.warning(
                            "TTS provider error details %s http_status=%s provider_error_detail=%r",
                            trace,
                            response.status_code,
                            detail,
                        )
                    raise TtsError(
                        "TTS_HTTP_ERROR",
                        retryable=response.status_code in {429, 503},
                        http_status=response.status_code,
                        provider_code=code,
                        error_body_state=body_state,
                    )
                media_type = response.headers.get("content-type", "").split(";", 1)[0]
                if not self.accepts_media_type(media_type.strip().lower()):
                    raise TtsError("TTS_INVALID_AUDIO")
                metrics = {}
                for header in self.metrics_headers:
                    try:
                        value = float(response.headers.get(header, ""))
                    except ValueError:
                        continue
                    if math.isfinite(value) and value >= 0:
                        metrics[header[2:].lower().replace("-", "_")] = value
                size = 0
                with target.open("wb") as output:
                    for data in response.iter_bytes():
                        if time.monotonic() - started > self.timeout_seconds:
                            raise TtsError("TTS_TIMEOUT_UNCERTAIN")
                        size += len(data)
                        if size > self.max_bytes:
                            raise TtsError("TTS_RESPONSE_TOO_LARGE")
                        output.write(data)
            elapsed = time.monotonic() - started
            logger.info(
                "TTS response received %s size_bytes=%s elapsed_ms=%s",
                trace,
                size,
                round(elapsed * 1000),
            )
            return TtsTiming(elapsed, metrics)
        except httpx.TimeoutException:
            raise TtsError("TTS_TIMEOUT_UNCERTAIN") from None
        except httpx.HTTPError:
            raise TtsError("TTS_TRANSPORT_UNCERTAIN") from None

    def accepts_media_type(self, media_type: str) -> bool:
        return "json" not in media_type


class GptSoVitsClient(WavTtsClient):
    provider = "GPTSOVITS"


class QwenTtsClient(WavTtsClient):
    provider = "QWEN"
    metrics_headers = (
        "X-Audio-Seconds",
        "X-Token-Seconds",
        "X-Decode-Seconds",
        "X-Encode-Seconds",
        "X-Total-Seconds",
        "X-Queue-Seconds",
        "X-RTF",
    )

    def request_body(self, text: str, options: dict) -> dict:
        # The server's runtime.env sets voice and language when they are omitted.
        return {"text": text}

    def accepts_media_type(self, media_type: str) -> bool:
        return media_type == "audio/wav"
