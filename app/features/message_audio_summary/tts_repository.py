"""Persist nextIndex and completed chunks; the in-memory queue is only a hint."""

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.features.message_audio_summary.schemas import AudioChunk
from app.shared.mariadb import MariaDbConnections


@dataclass
class TtsState:
    audio_ref: str
    next_index: int
    options: dict
    expires_at: str


class MariaDbTtsRepository:
    def __init__(self, connections: MariaDbConnections):
        self._connections = connections

    def recoverable(self) -> list[tuple[str, str]]:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """SELECT e.tenant_id, e.execution_id
                FROM omni_ai_message_audio_summary_execution e
                LEFT JOIN omni_ai_message_audio_summary_audio a
                  ON a.tenant_id=e.tenant_id AND a.execution_id=e.execution_id
                WHERE e.status='RUNNING' AND e.script_ready_at IS NOT NULL
                  AND (a.audio_ref IS NULL OR (a.status='RUNNING'
                    AND a.next_retry_at <= %s AND (a.lease_until IS NULL OR a.lease_until <= %s)))
                ORDER BY e.created_at LIMIT 100""",
                (now, now),
            )
            return [(r["tenant_id"], r["execution_id"]) for r in cursor.fetchall()]

    def claim(
        self,
        key: tuple[str, str],
        owner: str,
        lease: float,
        options: dict,
        retention_seconds: float,
    ) -> TtsState | None:
        now = time.time()
        expires = (
            (datetime.now(UTC) + timedelta(seconds=retention_seconds))
            .isoformat()
            .replace("+00:00", "Z")
        )
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            # The lazy INSERT also repairs scripts saved before this increment,
            # or a crash between the script commit and initial enqueue.
            cursor.execute(
                """INSERT INTO omni_ai_message_audio_summary_audio
                (tenant_id, execution_id, audio_ref, synthesis_options, expires_at, created_at, updated_at)
                SELECT tenant_id, execution_id, %s, %s, %s, %s, %s
                FROM omni_ai_message_audio_summary_execution
                WHERE tenant_id=%s AND execution_id=%s
                  AND status='RUNNING' AND script_ready_at IS NOT NULL
                ON DUPLICATE KEY UPDATE audio_ref=omni_ai_message_audio_summary_audio.audio_ref""",
                (
                    "audio-" + uuid.uuid4().hex,
                    json.dumps(options),
                    expires,
                    now,
                    now,
                    *key,
                ),
            )
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET worker_owner=%s, lease_until=%s, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s AND status='RUNNING'
                  AND next_retry_at <= %s AND (lease_until IS NULL OR lease_until <= %s)""",
                (owner, now + lease, now, *key, now, now),
            )
            if cursor.rowcount != 1:
                connection.commit()
                return None
            cursor.execute(
                """SELECT audio_ref, next_index, synthesis_options, expires_at
                FROM omni_ai_message_audio_summary_audio WHERE tenant_id=%s AND execution_id=%s""",
                key,
            )
            row = cursor.fetchone()
            connection.commit()
            return TtsState(
                row["audio_ref"],
                row["next_index"],
                json.loads(row["synthesis_options"]),
                row["expires_at"],
            )

    def begin_attempt(self, key, owner: str, index: int, lease: float) -> int | None:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET attempt_count=attempt_count+1, lease_until=%s, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s AND worker_owner=%s
                  AND status='RUNNING' AND next_index=%s AND lease_until > %s""",
                (now + lease, now, *key, owner, index, now),
            )
            if cursor.rowcount != 1:
                return None
            cursor.execute(
                """SELECT attempt_count FROM omni_ai_message_audio_summary_audio
                WHERE tenant_id=%s AND execution_id=%s""",
                key,
            )
            attempt = cursor.fetchone()["attempt_count"]
            connection.commit()
            return attempt

    def save_chunk(self, key, owner: str, chunk: AudioChunk, lease: float) -> bool:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET next_index=next_index+1, attempt_count=0, next_retry_at=0,
                    lease_until=%s, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s AND worker_owner=%s
                  AND status='RUNNING' AND next_index=%s AND lease_until > %s""",
                (now + lease, now, *key, owner, chunk.chunkIndex, now),
            )
            if cursor.rowcount != 1:
                return False
            cursor.execute(
                """INSERT INTO omni_ai_message_audio_summary_audio_chunk
                (tenant_id, execution_id, chunk_index, chunk_payload) VALUES (%s,%s,%s,%s)""",
                (*key, chunk.chunkIndex, chunk.model_dump_json()),
            )
            connection.commit()
            return True

    def fail_attempt(
        self, key, owner: str, index: int, reason: str, retry_seconds: float | None
    ) -> bool:
        now = time.time()
        final = retry_seconds is None
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET status=%s, failure_reason=%s, next_retry_at=%s,
                    worker_owner=NULL, lease_until=NULL, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s AND worker_owner=%s
                  AND status='RUNNING' AND next_index=%s AND lease_until > %s""",
                (
                    "FAILED" if final else "RUNNING",
                    reason if final else None,
                    now + (retry_seconds or 0),
                    now,
                    *key,
                    owner,
                    index,
                    now,
                ),
            )
            if cursor.rowcount != 1:
                return False
            if final:
                cursor.execute(
                    """UPDATE omni_ai_message_audio_summary_execution
                    SET status='FAILED', failure_reason=%s, updated_at=%s
                    WHERE tenant_id=%s AND execution_id=%s AND status='RUNNING'""",
                    (reason, now, *key),
                )
            connection.commit()
            return True

    def finish(self, key, owner: str, count: int) -> bool:
        now = time.time()
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio a
                SET a.status='SUCCEEDED', a.worker_owner=NULL, a.lease_until=NULL, a.updated_at=%s
                WHERE a.tenant_id=%s AND a.execution_id=%s AND a.worker_owner=%s
                  AND a.status='RUNNING' AND a.next_index=%s AND a.lease_until > %s
                  AND (SELECT COUNT(*) FROM omni_ai_message_audio_summary_audio_chunk c
                    WHERE c.tenant_id=a.tenant_id AND c.execution_id=a.execution_id)=%s
                  AND (SELECT COUNT(*) FROM omni_ai_message_audio_summary_speech_part p
                    WHERE p.tenant_id=a.tenant_id AND p.execution_id=a.execution_id)=%s""",
                (now, *key, owner, count, now, count, count),
            )
            if cursor.rowcount != 1:
                return False
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_execution
                SET status='SUCCEEDED', failure_reason=NULL, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s AND status='RUNNING'""",
                (now, *key),
            )
            if cursor.rowcount != 1:
                return False
            connection.commit()
            return True
