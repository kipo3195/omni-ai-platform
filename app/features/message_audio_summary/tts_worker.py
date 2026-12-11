import logging
import queue
import threading
import uuid
from dataclasses import replace

from app.features.message_audio_summary.audio_storage import (
    AudioStorage,
    synthesis_fingerprint,
)
from app.features.message_audio_summary.repository import ExecutionRepository
from app.features.message_audio_summary.tts_client import (
    GptSoVitsClient,
    TtsError,
    provider_error_hint,
)
from app.features.message_audio_summary.tts_repository import MariaDbTtsRepository

logger = logging.getLogger(__name__)


class TtsWorker:
    """One worker owns nextIndex; all texts are loaded once per execution claim."""

    def __init__(
        self,
        *,
        repository: MariaDbTtsRepository,
        executions: ExecutionRepository,
        client: GptSoVitsClient,
        storage: AudioStorage,
        notify,
        options: dict,
        lease_seconds: float = 900,
        max_attempts: int = 3,
        retry_seconds: float = 5,
        retention_seconds: float = 86400,
    ):
        if (
            min(lease_seconds, retry_seconds, retention_seconds) <= 0
            or max_attempts < 1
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
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._queued: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._worker, name="mas-tts", daemon=True
        )
        self._thread.start()
        logger.info("TTS worker started worker_count=1")

    def close(self):
        self._stop.set()
        if self._thread is not None:
            # Each operation is bounded and lease covers HTTP + storage + callback.
            self._thread.join(timeout=self.lease)
            if self._thread.is_alive():
                logger.error("TTS worker shutdown timed out; lease recovery required")
            else:
                self._thread = None

    def enqueue(self, key):
        with self._lock:
            if key in self._queued:
                return
            self._queued.add(key)
        try:
            self._queue.put_nowait(key)
            logger.info("TTS execution queued tenant_id=%r execution_id=%r", *key)
        except Exception:
            with self._lock:
                self._queued.discard(key)
            raise

    def recover(self):
        for key in self.repository.recoverable():
            self.enqueue(key)

    def _worker(self):
        while not self._stop.is_set():
            try:
                key = self._queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                self._execute(key)
            except Exception as exc:  # noqa: BLE001 — storage uncertainty is recovered from DB
                # Avoid provider errors/DB parameter traces containing private text.
                logger.error(
                    "TTS worker interrupted tenant_id=%r execution_id=%r error_type=%s",
                    *key,
                    type(exc).__name__,
                )
            finally:
                with self._lock:
                    self._queued.discard(key)
                self._queue.task_done()

    def _execute(self, key):
        owner = uuid.uuid4().hex
        state = self.repository.claim(
            key, owner, self.lease, self.options, self.retention
        )
        if state is None:
            return
        record = self.executions.find(*key)
        if record is None or not record.parts or record.audio is None:
            raise RuntimeError("TTS execution snapshot unavailable")
        if [c.chunkIndex for c in record.audio.chunks] != list(range(state.next_index)):
            raise RuntimeError("TTS nextIndex and stored chunks disagree")
        logger.info(
            "TTS execution claimed tenant_id=%r execution_id=%r audio_ref=%s next_index=%s part_count=%s",
            *key,
            state.audio_ref,
            state.next_index,
            len(record.parts),
        )
        # This state is changed by this worker only. No per-chunk enqueue, text
        # lookup or in-memory CAS is necessary; DB writes fence crashed owners.
        while state.next_index < len(record.parts) and not self._stop.is_set():
            part = record.parts[state.next_index]
            attempt = self.repository.begin_attempt(
                key, owner, state.next_index, self.lease
            )
            if attempt is None:
                return
            trace = f"tenant_id={key[0]!r} execution_id={key[1]!r} audio_ref={state.audio_ref} chunk_index={state.next_index} attempt={attempt}"
            fingerprint = synthesis_fingerprint(part.ttsText, state.options)
            try:
                # Recover a fully published file even if the last DB commit was
                # lost, including after the final attempt budget was consumed.
                chunk = self.storage.existing(
                    state.audio_ref, state.next_index, fingerprint
                )
                reused = chunk is not None
                if chunk is None:
                    if attempt > self.max_attempts:
                        raise TtsError("TTS_ATTEMPTS_EXHAUSTED")
                    chunk, reused = self.storage.obtain(
                        state.audio_ref,
                        state.next_index,
                        fingerprint,
                        state.expires_at,
                        lambda path, part=part, trace=trace: self.client.synthesize(
                            part.ttsText, state.options, path, trace=trace
                        ),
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
                changed = self.repository.fail_attempt(
                    key, owner, state.next_index, reason, delay
                )
                logger.warning(
                    "TTS chunk failed %s reason=%s retry_seconds=%s applied=%s "
                    "http_status=%s provider_error_code=%s error_body_state=%s diagnostic_hint=%r",
                    trace,
                    reason,
                    delay,
                    changed,
                    exc.http_status if isinstance(exc, TtsError) else None,
                    exc.provider_code if isinstance(exc, TtsError) else None,
                    exc.error_body_state if isinstance(exc, TtsError) else None,
                    provider_error_hint(exc.provider_code)
                    if isinstance(exc, TtsError) and exc.provider_code
                    else None,
                )
                if changed and delay is None:
                    latest = self.executions.find(*key)
                    if latest:
                        self.notify(latest, "FAILED")
                return
            logger.info(
                "TTS file ready %s chunk_ref=%s size_bytes=%s duration_ms=%s reused=%s",
                trace,
                chunk.chunkRef,
                chunk.sizeBytes,
                chunk.durationMs,
                reused,
            )
            # Uncertain DB commit is NOT a synthesis failure. Let recovery read
            # nextIndex and adopt the existing WAV rather than regenerate it.
            if not self.repository.save_chunk(key, owner, chunk, self.lease):
                logger.warning("TTS chunk commit skipped %s reason=claim_lost", trace)
                return
            state.next_index += 1
            record = replace(
                record,
                audio=record.audio.model_copy(
                    update={"chunks": [*record.audio.chunks, chunk]}
                ),
            )
            logger.info("TTS chunk committed %s next_index=%s", trace, state.next_index)
            self.notify(record, "PART_READY", chunk=chunk)

        if state.next_index == len(record.parts) and self.repository.finish(
            key, owner, len(record.parts)
        ):
            record = replace(
                record,
                status="SUCCEEDED",
                audio=record.audio.model_copy(update={"status": "SUCCEEDED"}),
            )
            logger.info(
                "TTS execution completed tenant_id=%r execution_id=%r audio_ref=%s chunk_count=%s",
                *key,
                state.audio_ref,
                state.next_index,
            )
            self.notify(record, "COMPLETED")
