import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import pymysql

from app.features.message_audio_summary.schemas import (
    AudioChunk,
    AudioResult,
    MessageAudioSummaryRequest,
    SpeechPart,
    SpeechParts,
)
from app.shared.mariadb import MariaDbConnections


class ExecutionConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class ExecutionRecord:
    request: MessageAudioSummaryRequest
    status: str
    attempt_count: int = 0
    parts: tuple[SpeechPart, ...] = ()
    failure_reason: str | None = None
    audio: AudioResult | None = None


class ExecutionRepository(Protocol):
    def accept(self, request: MessageAudioSummaryRequest) -> ExecutionRecord: ...
    def find(self, tenant_id: str, execution_id: str) -> ExecutionRecord | None: ...
    def recoverable(self) -> list[tuple[str, str]]: ...
    def claim(
        self,
        tenant_id: str,
        execution_id: str,
        owner: str,
        lease_seconds: float,
        max_attempts: int,
    ) -> ExecutionRecord | None: ...
    def save_parts(
        self, tenant_id: str, execution_id: str, owner: str, parts: SpeechParts
    ) -> bool: ...
    def fail_attempt(
        self,
        tenant_id: str,
        execution_id: str,
        owner: str,
        max_attempts: int,
        retry_seconds: float,
    ) -> bool: ...


def immutable_request(request: MessageAudioSummaryRequest) -> tuple[str, str]:
    payload = json.dumps(
        request.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return payload, hashlib.sha256(payload.encode()).hexdigest()


class MariaDbExecutionRepository:
    def __init__(self, connections: MariaDbConnections):
        self._connections = connections
        # Same DDL is usable by deployment before startup without application DDL rights.
        ddl = (
            Path(__file__).resolve().parents[3]
            / "deployment/mariadb/message_audio_summary.sql"
        )
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            for statement in ddl.read_text().split(";"):
                if statement.strip():
                    cursor.execute(statement)
            connection.commit()

    def accept(self, request: MessageAudioSummaryRequest) -> ExecutionRecord:
        payload, fingerprint = immutable_request(request)
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            # Unique identity serializes concurrent accepts, without overwriting input.
            cursor.execute(
                """
                INSERT INTO omni_ai_message_audio_summary_execution
                    (tenant_id, execution_id, request_payload, request_fingerprint, status, created_at, updated_at)
                VALUES (%s, %s, %s, %s, 'ACCEPTED', %s, %s)
                ON DUPLICATE KEY UPDATE execution_id = execution_id
            """,
                (
                    request.tenant_id,
                    request.execution_id,
                    payload,
                    fingerprint,
                    now,
                    now,
                ),
            )
            cursor.execute(
                """SELECT request_fingerprint FROM omni_ai_message_audio_summary_execution
                WHERE tenant_id = %s AND execution_id = %s FOR UPDATE""",
                (request.tenant_id, request.execution_id),
            )
            if cursor.fetchone()["request_fingerprint"] != fingerprint:
                raise ExecutionConflictError("execution immutable request differs")
            connection.commit()
        record = self.find(request.tenant_id, request.execution_id)
        if record is None:
            raise pymysql.OperationalError("accepted execution unavailable")
        return record

    def find(self, tenant_id: str, execution_id: str) -> ExecutionRecord | None:
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            # One read transaction gives a consistent execution/parts snapshot.
            cursor.execute(
                """SELECT request_payload, status, attempt_count, failure_reason
                FROM omni_ai_message_audio_summary_execution WHERE tenant_id = %s AND execution_id = %s""",
                (tenant_id, execution_id),
            )
            row = cursor.fetchone()
            if row is None:
                return None
            cursor.execute(
                """SELECT chunk_index, ui_text, tts_text FROM omni_ai_message_audio_summary_speech_part
                WHERE tenant_id = %s AND execution_id = %s ORDER BY chunk_index""",
                (tenant_id, execution_id),
            )
            parts = tuple(
                SpeechPart(
                    chunkIndex=p["chunk_index"],
                    uiText=p["ui_text"],
                    ttsText=p["tts_text"],
                )
                for p in cursor.fetchall()
            )
            cursor.execute(
                """SELECT audio_ref, status, failure_reason
                FROM omni_ai_message_audio_summary_audio
                WHERE tenant_id = %s AND execution_id = %s""",
                (tenant_id, execution_id),
            )
            audio_row = cursor.fetchone()
            audio = None
            if audio_row:
                cursor.execute(
                    """SELECT chunk_payload FROM omni_ai_message_audio_summary_audio_chunk
                    WHERE tenant_id = %s AND execution_id = %s ORDER BY chunk_index""",
                    (tenant_id, execution_id),
                )
                audio = AudioResult(
                    audioRef=audio_row["audio_ref"],
                    status=audio_row["status"],
                    failureReason=audio_row["failure_reason"],
                    chunks=[
                        AudioChunk.model_validate_json(c["chunk_payload"])
                        for c in cursor.fetchall()
                    ],
                )
            return ExecutionRecord(
                MessageAudioSummaryRequest.model_validate_json(row["request_payload"]),
                row["status"],
                row["attempt_count"],
                parts,
                row["failure_reason"],
                audio,
            )

    def recoverable(self) -> list[tuple[str, str]]:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """SELECT tenant_id, execution_id FROM omni_ai_message_audio_summary_execution
                WHERE script_ready_at IS NULL AND status IN ('ACCEPTED', 'RUNNING')
                  AND next_retry_at <= %s AND (lease_until IS NULL OR lease_until <= %s)
                ORDER BY created_at LIMIT 100""",
                (now, now),
            )
            return [(r["tenant_id"], r["execution_id"]) for r in cursor.fetchall()]

    def claim(
        self,
        tenant_id: str,
        execution_id: str,
        owner: str,
        lease_seconds: float,
        max_attempts: int,
    ) -> ExecutionRecord | None:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_execution
                SET status = 'RUNNING', worker_owner = %s, lease_until = %s,
                    attempt_count = attempt_count + 1, updated_at = %s
                WHERE tenant_id = %s AND execution_id = %s AND script_ready_at IS NULL
                  AND status IN ('ACCEPTED', 'RUNNING') AND next_retry_at <= %s
                  AND (lease_until IS NULL OR lease_until <= %s)""",
                (owner, now + lease_seconds, now, tenant_id, execution_id, now, now),
            )
            claimed = cursor.rowcount == 1
            connection.commit()
        if not claimed:
            return None
        # An expired final attempt still needs claiming to persist FAILED safely.
        return self.find(tenant_id, execution_id)

    def save_parts(
        self, tenant_id: str, execution_id: str, owner: str, parts: SpeechParts
    ) -> bool:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_execution
                SET script_ready_at = %s, worker_owner = NULL, lease_until = NULL, updated_at = %s
                WHERE tenant_id = %s AND execution_id = %s AND status = 'RUNNING'
                  AND worker_owner = %s AND script_ready_at IS NULL""",
                (now, now, tenant_id, execution_id, owner),
            )
            if cursor.rowcount != 1:
                return False
            cursor.executemany(
                """INSERT INTO omni_ai_message_audio_summary_speech_part
                (tenant_id, execution_id, chunk_index, ui_text, tts_text) VALUES (%s, %s, %s, %s, %s)""",
                [
                    (tenant_id, execution_id, p.chunkIndex, p.uiText, p.ttsText)
                    for p in parts.speechParts
                ],
            )
            connection.commit()
            return True

    def fail_attempt(
        self,
        tenant_id: str,
        execution_id: str,
        owner: str,
        max_attempts: int,
        retry_seconds: float,
    ) -> bool:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_execution
                SET status = IF(attempt_count >= %s, 'FAILED', 'RUNNING'),
                    failure_reason = IF(attempt_count >= %s, 'SCRIPT_GENERATION_FAILED', NULL),
                    next_retry_at = %s, worker_owner = NULL, lease_until = NULL, updated_at = %s
                WHERE tenant_id = %s AND execution_id = %s AND status = 'RUNNING'
                  AND worker_owner = %s AND script_ready_at IS NULL""",
                (
                    max_attempts,
                    max_attempts,
                    now + retry_seconds,
                    now,
                    tenant_id,
                    execution_id,
                    owner,
                ),
            )
            changed = cursor.rowcount == 1
            connection.commit()
            return changed
