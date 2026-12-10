"""HTTP-only adapter; the GPT-SoVITS process and tunnel are externally managed."""

import json
import logging
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)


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
    return "UNCLASSIFIED"


def read_provider_error(
    response: httpx.Response, started: float, timeout: float
) -> tuple[str, str]:
    """Never return/log a raw provider body, which can echo text or credentials."""
    body = bytearray()
    try:
        for data in response.iter_bytes(chunk_size=512):
            if time.monotonic() - started > timeout:
                return "UNCLASSIFIED", "timeout"
            if len(body) + len(data) > 8192:
                return "UNCLASSIFIED", "oversized"
            body.extend(data)
    except httpx.HTTPError:
        return "UNCLASSIFIED", "unavailable"
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return "UNCLASSIFIED", "non_json"
    return provider_error_code(payload), "json"


class TtsError(RuntimeError):
    def __init__(self, reason: str, *, retryable: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.retryable = retryable


class GptSoVitsClient:
    def __init__(
        self,
        url: str,
        *,
        timeout_seconds: float = 300,
        max_bytes: int = 64 * 1024 * 1024,
        auth_header: str = "Authorization",
        auth_value: str = "",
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

    def synthesize(self, text: str, options: dict, target: Path, *, trace: str) -> None:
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
                    json={**options, "text": text},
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
                    code, body_state = read_provider_error(
                        response, started, self.timeout_seconds
                    )
                    logger.warning(
                        "TTS request rejected %s http_status=%s provider_error_code=%s error_body_state=%s",
                        trace,
                        response.status_code,
                        code,
                        body_state,
                    )
                    raise TtsError(
                        "TTS_HTTP_ERROR",
                        retryable=response.status_code in {429, 503},
                    )
                if "json" in response.headers.get("content-type", "").lower():
                    raise TtsError("TTS_INVALID_AUDIO")
                size = 0
                with target.open("wb") as output:
                    for data in response.iter_bytes():
                        if time.monotonic() - started > self.timeout_seconds:
                            raise TtsError("TTS_TIMEOUT_UNCERTAIN")
                        size += len(data)
                        if size > self.max_bytes:
                            raise TtsError("TTS_RESPONSE_TOO_LARGE")
                        output.write(data)
            logger.info(
                "TTS response received %s size_bytes=%s elapsed_ms=%s",
                trace,
                size,
                round((time.monotonic() - started) * 1000),
            )
        except httpx.TimeoutException:
            raise TtsError("TTS_TIMEOUT_UNCERTAIN") from None
        except httpx.HTTPError:
            raise TtsError("TTS_TRANSPORT_UNCERTAIN") from None
