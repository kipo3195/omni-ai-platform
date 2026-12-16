import logging
import queue
import threading
import time
import uuid
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from app.features.message_audio_summary.audio_storage import (
    AudioStorage,
    synthesis_fingerprint,
)
from app.features.message_audio_summary.repository import ExecutionRepository
from app.features.message_audio_summary.schemas import AudioChunk
from app.features.message_audio_summary.tts_client import (
    TtsError,
    TtsTiming,
    WavTtsClient,
    provider_error_hint,
)
from app.features.message_audio_summary.tts_repository import MariaDbTtsRepository

logger = logging.getLogger(__name__)
ExecutionKey = tuple[str, str]


@dataclass(frozen=True)
class SchedulerEvent:
    key: ExecutionKey
    kind: Literal["READY", "CHUNK_GENERATED", "STOPPED"]
    has_next: bool = False


@dataclass(frozen=True)
class ChunkResult:
    key: ExecutionKey
    owner: str
    chunk: AudioChunk


@dataclass(frozen=True)
class FinishedResult:
    key: ExecutionKey
    owner: str
    chunk_count: int


@dataclass(frozen=True)
class FailedResult:
    key: ExecutionKey
    owner: str
    chunk_index: int
    reason: str
    retry_seconds: float | None


Result = ChunkResult | FinishedResult | FailedResult


class TtsWorker:
    """Schedule one chunk at a time per execution and rotate through ready work."""

    def __init__(
        self,
        *,
        repository: MariaDbTtsRepository,
        executions: ExecutionRepository,
        client: WavTtsClient,
        storage: AudioStorage,
        notify,
        options: dict,
        lease_seconds: float = 900,
        max_attempts: int = 3,
        retry_seconds: float = 5,
        retention_seconds: float = 86400,
        max_active_executions: int = 3,
        worker_count: int = 2,
    ):
        if (
            min(lease_seconds, retry_seconds, retention_seconds) <= 0
            or min(max_attempts, max_active_executions, worker_count) < 1
        ):
            raise ValueError("TTS limits must be positive")
        self.repository, self.executions = repository, executions
        self.client, self.storage, self.notify = client, storage, notify
        self.options, self.lease = options, lease_seconds
        self.max_attempts, self.retry, self.retention = (
            max_attempts,
            retry_seconds,
            retention_seconds,
        )
        self._max_active_executions = max_active_executions
        self._worker_count = worker_count
        self._scheduler_events: queue.Queue[SchedulerEvent | None] = queue.Queue()
        self._work: queue.Queue[tuple[ExecutionKey, Iterator[bool]] | None] = (
            queue.Queue()
        )
        self._results: queue.Queue[Result | None] = queue.Queue(maxsize=256)
        self._queued: set[ExecutionKey] = set()
        self._lock = threading.Lock()
        self._in_flight = 0
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._result_thread: threading.Thread | None = None

    def start(self):
        if self._threads:
            return
        self._stop.clear()
        self._result_thread = threading.Thread(
            target=self._result_worker, name="mas-tts-result", daemon=True
        )
        self._result_thread.start()
        scheduler = threading.Thread(
            target=self._schedule, name="mas-tts-scheduler", daemon=True
        )
        self._threads.append(scheduler)
        scheduler.start()
        for index in range(self._worker_count):
            thread = threading.Thread(
                target=self._worker, name=f"mas-tts-{index + 1}", daemon=True
            )
            self._threads.append(thread)
            thread.start()
        logger.info(
            "TTS worker pool started provider=%s worker_count=%s max_active_executions=%s",
            self.client.provider,
            self._worker_count,
            self._max_active_executions,
        )

    def close(self):
        if not self._threads:
            return
        self._stop.set()
        self._scheduler_events.put_nowait(None)
        for _ in range(self._worker_count):
            self._work.put_nowait(None)
        deadline = time.monotonic() + self.lease
        for thread in self._threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if self._result_thread is not None:
            try:
                self._results.put(None, timeout=max(0, deadline - time.monotonic()))
            except queue.Full:
                logger.error(
                    "TTS result queue could not be drained; lease recovery required"
                )
            self._result_thread.join(timeout=max(0, deadline - time.monotonic()))
        if any(
            thread.is_alive()
            for thread in [*self._threads, self._result_thread]
            if thread
        ):
            logger.error("TTS worker shutdown timed out; lease recovery required")
            return
        self._threads.clear()
        self._result_thread = None
        with self._lock:
            self._scheduler_events = queue.Queue()
            self._work = queue.Queue()
            self._results = queue.Queue(maxsize=self._results.maxsize)
            self._queued.clear()

    def enqueue(self, key):
        with self._lock:
            if key in self._queued:
                return
            self._queued.add(key)
            self._scheduler_events.put_nowait(SchedulerEvent(key, "READY"))
        logger.info("TTS execution queued tenant_id=%r execution_id=%r", *key)

    def recover(self):
        for key in self.repository.recoverable():
            self.enqueue(key)

    def _schedule(self):
        pending: deque[ExecutionKey] = deque()
        active: dict[ExecutionKey, Iterator[bool]] = {}
        while not self._stop.is_set():
            event = self._scheduler_events.get()
            if event is None:
                return
            if event.kind == "READY":
                pending.append(event.key)
            elif event.has_next:
                self._work.put_nowait((event.key, active[event.key]))
            else:
                active.pop(event.key)
                with self._lock:
                    self._queued.discard(event.key)
            while pending and len(active) < self._max_active_executions:
                key = pending.popleft()
                active[key] = self._execution_chunks(key)
                self._work.put_nowait((key, active[key]))

    def _worker(self):
        while not self._stop.is_set():
            work = self._work.get()
            if work is None or self._stop.is_set():
                return
            key, chunks = work
            try:
                event = SchedulerEvent(key, "CHUNK_GENERATED", next(chunks))
            except StopIteration:
                event = SchedulerEvent(key, "STOPPED")
            except Exception as exc:  # noqa: BLE001 — storage uncertainty is recovered from DB
                event = SchedulerEvent(key, "STOPPED")
                # Avoid provider errors/DB parameter traces containing private text.
                logger.error(
                    "TTS worker interrupted tenant_id=%r execution_id=%r error_type=%s",
                    *key,
                    type(exc).__name__,
                )
            self._scheduler_events.put_nowait(event)

    def _execute(self, key):
        for _ in self._execution_chunks(key):
            pass

    def _execution_chunks(self, key) -> Iterator[bool]:
        owner = uuid.uuid4().hex
        state = self.repository.claim(
            key, owner, self.lease, self.options, self.retention
        )
        if state is None:
            return
        record = self.executions.find(*key)
        if record is None or not record.parts or record.audio is None:
            raise RuntimeError("TTS execution snapshot unavailable")
        committed = {chunk.chunkIndex for chunk in record.audio.chunks}
        indexes = iter(
            i for i in range(state.next_index, len(record.parts)) if i not in committed
        )
        index = next(indexes, None)
        logger.info(
            "TTS execution claimed tenant_id=%r execution_id=%r audio_ref=%s next_index=%s part_count=%s",
            *key,
            state.audio_ref,
            state.next_index,
            len(record.parts),
        )
        # Generation advances independently of the committed prefix in MariaDB.
        while index is not None and not self._stop.is_set():
            part = record.parts[index]
            attempt = self.repository.begin_attempt(key, owner, index, self.lease)
            if attempt is None:
                return
            trace = f"tenant_id={key[0]!r} execution_id={key[1]!r} audio_ref={state.audio_ref} chunk_index={index} attempt={attempt}"
            fingerprint = synthesis_fingerprint(part.ttsText, state.options)
            timing: TtsTiming | None = None
            concurrency = 0

            def synthesize(path, text=part.ttsText, request_trace=trace):
                nonlocal timing, concurrency
                with self._lock:
                    self._in_flight += 1
                    concurrency = self._in_flight
                try:
                    timing = self.client.synthesize(
                        text, state.options, path, trace=request_trace
                    )
                finally:
                    with self._lock:
                        self._in_flight -= 1

            try:
                # Recover a fully published file even if the last DB commit was
                # lost, including after the final attempt budget was consumed.
                chunk = self.storage.existing(state.audio_ref, index, fingerprint)
                reused = chunk is not None
                if chunk is None:
                    if attempt > self.max_attempts:
                        raise TtsError("TTS_ATTEMPTS_EXHAUSTED")
                    chunk, reused = self.storage.obtain(
                        state.audio_ref,
                        index,
                        fingerprint,
                        state.expires_at,
                        synthesize,
                    )
            except (TtsError, OSError) as exc:
                reason = (
                    exc.reason if isinstance(exc, TtsError) else "TTS_STORAGE_ERROR"
                )
                retryable = exc.retryable if isinstance(exc, TtsError) else True
                delay = (
                    min(60, self.retry * 2 ** min(attempt - 1, 8))
                    if retryable and attempt < self.max_attempts
                    else None
                )
                logger.warning(
                    "TTS chunk failed %s reason=%s retry_seconds=%s "
                    "http_status=%s provider_error_code=%s error_body_state=%s diagnostic_hint=%r",
                    trace,
                    reason,
                    delay,
                    exc.http_status if isinstance(exc, TtsError) else None,
                    exc.provider_code if isinstance(exc, TtsError) else None,
                    exc.error_body_state if isinstance(exc, TtsError) else None,
                    provider_error_hint(exc.provider_code)
                    if isinstance(exc, TtsError) and exc.provider_code
                    else None,
                )
                self._publish_result(FailedResult(key, owner, index, reason, delay))
                return
            logger.info(
                "TTS file ready %s chunk_ref=%s size_bytes=%s duration_ms=%s reused=%s",
                trace,
                chunk.chunkRef,
                chunk.sizeBytes,
                chunk.durationMs,
                reused,
            )
            if timing is not None and not reused:
                audio_seconds = chunk.durationMs / 1000
                metrics = " ".join(
                    f"provider_{name}={value:.6f}"
                    for name, value in timing.provider_metrics.items()
                )
                logger.info(
                    "TTS timing %s provider=%s worker=%s concurrency_at_start=%s worker_count=%s "
                    "wav_seconds=%.3f request_seconds=%.6f request_rtf=%.6f %s",
                    trace,
                    self.client.provider,
                    threading.current_thread().name,
                    concurrency,
                    self._worker_count,
                    audio_seconds,
                    timing.request_seconds,
                    timing.request_seconds / audio_seconds,
                    metrics,
                )
            if not self._publish_result(ChunkResult(key, owner, chunk)):
                return
            index = next(indexes, None)
            if index is None:
                self._publish_result(FinishedResult(key, owner, len(record.parts)))
            yield index is not None
            if index is None:
                return

        if index is None:
            # Recovery can find every chunk committed while the final status is pending.
            self._publish_result(FinishedResult(key, owner, len(record.parts)))

    def _publish_result(self, result: Result) -> bool:
        if self._result_thread is None:
            self._apply_result(result)
            return True
        while True:
            try:
                self._results.put(result, timeout=0.25)
                return True
            except queue.Full:
                if self._stop.is_set():
                    return False

    def _result_worker(self):
        while True:
            result = self._results.get()
            if result is None:
                return
            try:
                self._apply_result(result)
            except Exception as exc:  # noqa: BLE001 — retries recover stored WAVs after lease expiry
                logger.error(
                    "TTS result interrupted tenant_id=%r execution_id=%r result=%s error_type=%s",
                    *result.key,
                    type(result).__name__,
                    type(exc).__name__,
                )

    def _apply_result(self, result: Result) -> None:
        key, owner = result.key, result.owner
        if isinstance(result, ChunkResult):
            chunk = result.chunk
            if self.repository.save_chunk(key, owner, chunk, self.lease):
                logger.info(
                    "TTS chunk committed tenant_id=%r execution_id=%r chunk_index=%s",
                    *key,
                    chunk.chunkIndex,
                )
                record = self.executions.find(*key)
                if record:
                    self.notify(record, "PART_READY", chunk=chunk)
        elif isinstance(result, FinishedResult):
            if self.repository.finish(key, owner, result.chunk_count):
                logger.info(
                    "TTS execution completed tenant_id=%r execution_id=%r next_index=%s",
                    *key,
                    result.chunk_count,
                )
                record = self.executions.find(*key)
                if record:
                    self.notify(record, "COMPLETED")
        elif (
            self.repository.fail_attempt(
                key, owner, result.chunk_index, result.reason, result.retry_seconds
            )
            and result.retry_seconds is None
        ):
            record = self.executions.find(*key)
            if record:
                self.notify(record, "FAILED")
