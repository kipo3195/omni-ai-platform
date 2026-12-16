import asyncio
import logging
import queue
import threading
import time
import uuid

import httpx

from app.features.message_audio_summary.generator import SpeechPartsGenerator
from app.features.message_audio_summary.repository import (
    ExecutionRecord,
    ExecutionRepository,
)
from app.features.message_audio_summary.schemas import (
    AudioChunk,
    ExecutionResponse,
    MessageAudioSummaryRequest,
    ScriptResult,
    UiPart,
)

logger = logging.getLogger(__name__)


def to_response(record: ExecutionRecord) -> ExecutionResponse:
    result = None
    if record.parts:
        result = ScriptResult(
            messageRef=record.request.input.message.message_ref,
            uiParts=[
                UiPart(chunkIndex=p.chunkIndex, uiText=p.uiText) for p in record.parts
            ],
            audio=[record.audio] if record.audio else None,
        )
    return ExecutionResponse(
        executionId=record.request.execution_id,
        status=record.status,
        result=result,
        failureReason=record.failure_reason,
    )


class MessageAudioSummaryService:
    def __init__(
        self,
        *,
        repository: ExecutionRepository,
        generator: SpeechPartsGenerator,
        llm_timeout_seconds: float = 120,
        lease_seconds: float = 180,
        recovery_poll_seconds: float = 5,
        max_attempts: int = 3,
        retry_initial_seconds: float = 5,
        callback_base_url: str = "",
        callback_timeout_seconds: float = 5,
        callback_max_attempts: int = 3,
        tts_worker_factory=None,
    ):
        if (
            min(
                llm_timeout_seconds,
                recovery_poll_seconds,
                retry_initial_seconds,
                callback_timeout_seconds,
            )
            <= 0
            or min(max_attempts, callback_max_attempts) < 1
        ):
            raise ValueError("timeouts, intervals and attempts must be positive")
        if lease_seconds <= llm_timeout_seconds:
            raise ValueError("execution lease must exceed LLM timeout")
        self._repository = repository
        self._generator = generator
        self._llm_timeout = llm_timeout_seconds
        self._lease = lease_seconds
        self._poll = recovery_poll_seconds
        self._max_attempts = max_attempts
        self._retry = retry_initial_seconds
        self._callback_url = callback_base_url.rstrip("/")
        self._callback_timeout = callback_timeout_seconds
        self._callback_attempts = callback_max_attempts
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._queued: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._callbacks: queue.Queue[tuple[ExecutionRecord, str, AudioChunk | None]] = (
            queue.Queue(maxsize=1024)
        )
        self._tts = (
            tts_worker_factory(repository, self._schedule_callback)
            if tts_worker_factory
            else None
        )

    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        workers = [
            (self._worker, "mas-script"),
            (self._recover, "mas-recovery"),
        ]
        if self._callback_url:
            workers.insert(0, (self._callback_worker, "mas-callback"))
        for target, name in workers:
            thread = threading.Thread(target=target, name=name, daemon=True)
            self._threads.append(thread)
            thread.start()
        if self._tts:
            self._tts.start()
        else:
            logger.info("TTS disabled; executions stop at SCRIPT_READY")

    def close(self) -> None:
        self._stop.set()
        # Finish the bounded in-flight LLM operation before shutting down storage.
        for thread in self._threads:
            thread.join(
                timeout=self._llm_timeout
                + self._callback_timeout * self._callback_attempts
                + 10
            )
        if self._tts:
            self._tts.close()
        self._threads.clear()
        while True:
            try:
                self._callbacks.get_nowait()
            except queue.Empty:
                break
            self._callbacks.task_done()

    def accept(self, request: MessageAudioSummaryRequest) -> ExecutionResponse:
        record = self._repository.accept(request)
        if record.status in {"ACCEPTED", "RUNNING"} and not record.parts:
            self._enqueue((request.tenant_id, request.execution_id))
        elif record.status == "RUNNING" and record.parts and self._tts:
            self._tts.enqueue((request.tenant_id, request.execution_id))
        logger.info(
            "Message audio summary accepted tenant_id=%r execution_id=%r voice_type=%s status=%s",
            request.tenant_id,
            request.execution_id,
            request.input.voice.type,
            record.status,
        )
        return to_response(record)

    def find(self, tenant_id: str, execution_id: str) -> ExecutionResponse | None:
        record = self._repository.find(tenant_id, execution_id)
        return None if record is None else to_response(record)

    def _enqueue(self, key: tuple[str, str]) -> None:
        with self._lock:
            if key in self._queued:
                return
            self._queued.add(key)
        try:
            self._queue.put_nowait(key)
        except Exception:
            with self._lock:
                self._queued.discard(key)
            raise

    def _recover(self) -> None:
        while not self._stop.is_set():
            try:
                for key in self._repository.recoverable():
                    self._enqueue(key)
                if self._tts:
                    self._tts.recover()
            except Exception:
                logger.exception("Message audio summary recovery scan failed")
            self._stop.wait(self._poll)

    def _worker(self) -> None:
        # Reuse one event loop for the async LLM client's connection pool.
        with asyncio.Runner() as runner:
            while not self._stop.is_set():
                try:
                    key = self._queue.get(timeout=0.25)
                except queue.Empty:
                    continue
                try:
                    self._execute(*key, runner=runner)
                except Exception:
                    # DB write/commit uncertainty is recovered by a later DB scan.
                    logger.exception("Message audio summary worker failed")
                finally:
                    with self._lock:
                        self._queued.discard(key)
                    self._queue.task_done()

    def _execute(
        self, tenant_id: str, execution_id: str, *, runner: asyncio.Runner
    ) -> None:
        owner = str(uuid.uuid4())
        record = self._repository.claim(
            tenant_id, execution_id, owner, self._lease, self._max_attempts
        )
        if record is None:
            return
        try:
            if record.attempt_count > self._max_attempts:
                raise RuntimeError("expired attempt budget exhausted")
            logger.info(
                "SpeechParts attempt started execution_id=%r attempt=%s",
                execution_id,
                record.attempt_count,
            )
            parts = runner.run(self._generate(record))
        except Exception as exc:  # noqa: BLE001 — bound arbitrary provider errors without leaking source text
            # Never log message content, prompts or raw LLM output here.
            logger.warning(
                "SpeechParts attempt failed execution_id=%r attempt=%s error_type=%s",
                execution_id,
                record.attempt_count,
                type(exc).__name__,
            )
            delay = min(60, self._retry * 2 ** min(record.attempt_count - 1, 8))
            changed = self._repository.fail_attempt(
                tenant_id, execution_id, owner, self._max_attempts, delay
            )
            if changed:
                latest = self._repository.find(tenant_id, execution_id)
                if latest is not None and latest.status == "FAILED":
                    self._schedule_callback(latest, "FAILED")
            return
        # Outside generation exception handling: uncertain commit must not be
        # misclassified as an LLM failure or trigger an immediate regeneration.
        if self._repository.save_parts(tenant_id, execution_id, owner, parts):
            logger.info(
                "SpeechParts DB save completed execution_id=%r "
                "stage=SCRIPT_READY part_count=%s",
                execution_id,
                len(parts.speechParts),
            )
            latest = self._repository.find(tenant_id, execution_id)
            if latest is not None:
                self._schedule_callback(latest, "SCRIPT_READY")
                if self._tts:
                    self._tts.enqueue((tenant_id, execution_id))
        else:
            logger.warning(
                "SpeechParts DB save skipped execution_id=%r reason=claim_lost",
                execution_id,
            )

    async def _generate(self, record: ExecutionRecord):
        return await asyncio.wait_for(
            self._generator.generate(
                record.request.input.message, execution_id=record.request.execution_id
            ),
            self._llm_timeout,
        )

    def _schedule_callback(
        self,
        record: ExecutionRecord,
        event_type: str,
        *,
        chunk: AudioChunk | None = None,
    ) -> None:
        if not self._callback_url or not self._threads:
            self._notify(record, event_type, chunk=chunk)
            return
        try:
            self._callbacks.put_nowait((record, event_type, chunk))
        except queue.Full:
            logger.warning(
                "Callback queue full execution_id=%r event_type=%s recovery=status",
                record.request.execution_id,
                event_type,
            )

    def _callback_worker(self) -> None:
        while not self._stop.is_set():
            try:
                record, event_type, chunk = self._callbacks.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._notify(record, event_type, chunk=chunk)
            except Exception:  # noqa: BLE001 — preserve later best-effort deliveries
                logger.warning(
                    "Callback worker failed execution_id=%r event_type=%s recovery=status",
                    record.request.execution_id,
                    event_type,
                )
            finally:
                self._callbacks.task_done()

    def _notify(
        self,
        record: ExecutionRecord,
        event_type: str,
        *,
        chunk: AudioChunk | None = None,
    ) -> None:
        if not self._callback_url:
            logger.info(
                "Callback skipped execution_id=%r event_type=%s reason=not_configured",
                record.request.execution_id,
                event_type,
            )
            return
        payload = to_response(record).model_dump(mode="json", exclude_none=True)
        if event_type == "SCRIPT_READY":
            payload["status"] = "RUNNING"
            payload["result"].pop("audio", None)
        elif event_type == "PART_READY":
            payload["status"] = "RUNNING"
            payload["result"].pop("uiParts", None)
            payload["result"]["audio"][0]["chunks"] = [chunk.model_dump(mode="json")]
        payload.update(
            eventId=str(uuid.uuid4()),
            tenantId=record.request.tenant_id,
            eventType=event_type,
        )
        event_id = payload["eventId"]
        logger.info(
            "Callback prepared tenant_id=%r execution_id=%r event_id=%s event_type=%s status=%s chunk_index=%s",
            record.request.tenant_id,
            record.request.execution_id,
            event_id,
            event_type,
            payload["status"],
            chunk.chunkIndex if chunk else None,
        )
        # Best effort only. Persistent status is the reconciliation source.
        try:
            with httpx.Client(timeout=self._callback_timeout) as client:
                for attempt in range(self._callback_attempts):
                    started = time.monotonic()
                    try:
                        response = client.post(
                            self._callback_url
                            + "/api/v1/message-audio-summaries/execution-results",
                            json=payload,
                            headers={"X-Tenant-Id": record.request.tenant_id},
                        )
                        logger.info(
                            "Callback response execution_id=%r event_id=%s event_type=%s attempt=%s http_status=%s elapsed_ms=%s",
                            record.request.execution_id,
                            event_id,
                            event_type,
                            attempt + 1,
                            response.status_code,
                            round((time.monotonic() - started) * 1000),
                        )
                        if response.is_success:
                            try:
                                receipt = response.json()
                            except ValueError:
                                receipt = None
                            logger.info(
                                "Callback acknowledged execution_id=%r event_id=%s event_type=%s applied=%s",
                                record.request.execution_id,
                                event_id,
                                event_type,
                                receipt.get("applied")
                                if isinstance(receipt, dict)
                                else None,
                            )
                            return
                        if response.status_code < 500 and response.status_code not in {
                            408,
                            429,
                        }:
                            break
                    except httpx.HTTPError as exc:
                        logger.warning(
                            "Callback transport failed execution_id=%r event_id=%s event_type=%s attempt=%s error_type=%s",
                            record.request.execution_id,
                            event_id,
                            event_type,
                            attempt + 1,
                            type(exc).__name__,
                        )
                    if attempt + 1 < self._callback_attempts and self._stop.wait(
                        min(2**attempt, 5)
                    ):
                        break
        except Exception:  # noqa: BLE001 — callback failure must not fail persisted generation
            logger.warning(
                "Message audio summary callback unavailable execution_id=%s",
                record.request.execution_id,
            )
        logger.warning(
            "Message audio summary callback not delivered execution_id=%r event_id=%s event_type=%s recovery=status",
            record.request.execution_id,
            event_id,
            event_type,
        )
