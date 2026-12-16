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
    def __init__(self, connections: MariaDbConnections, *, provider: str = "GPTSOVITS"):
        self._connections = connections
        self._provider = provider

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
                LEFT JOIN omni_ai_message_audio_summary_tts_generation g
                  ON g.tenant_id=a.tenant_id AND g.execution_id=a.execution_id
                  AND g.worker_owner=a.worker_owner
                WHERE e.status='RUNNING' AND e.script_ready_at IS NOT NULL
                  AND (a.audio_ref IS NULL OR (a.status='RUNNING'
                    AND COALESCE(JSON_VALUE(a.synthesis_options, '$._provider'), 'GPTSOVITS')=%s
                    AND a.next_retry_at <= %s
                    AND COALESCE(g.lease_until, a.lease_until, 0) <= %s))
                ORDER BY e.created_at LIMIT 100""",
                (self._provider, now, now),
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
            row = self._lock_audio(cursor, key)
            if row is None or row["status"] != "RUNNING":
                return None
            stored_options = json.loads(row["synthesis_options"])
            if stored_options.get("_provider", "GPTSOVITS") != self._provider:
                return None
            cursor.execute(
                """SELECT worker_owner, lease_until, chunk_attempts
                FROM omni_ai_message_audio_summary_tts_generation
                WHERE tenant_id=%s AND execution_id=%s FOR UPDATE""",
                key,
            )
            generation = cursor.fetchone()
            now = time.time()
            lease_until = row["lease_until"] or 0
            if generation and generation["worker_owner"] == row["worker_owner"]:
                lease_until = generation["lease_until"]
            if lease_until > now or row["next_retry_at"] > now:
                return None
            attempts = (
                generation["chunk_attempts"]
                if generation
                else json.dumps({str(row["next_index"]): row["attempt_count"]})
            )
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET worker_owner=%s, lease_until=%s, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s""",
                (owner, now + lease, now, *key),
            )
            cursor.execute(
                """INSERT INTO omni_ai_message_audio_summary_tts_generation
                (tenant_id, execution_id, worker_owner, lease_until, chunk_attempts)
                VALUES (%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE worker_owner=VALUES(worker_owner),
                    lease_until=VALUES(lease_until)""",
                (*key, owner, now + lease, attempts),
            )
            connection.commit()
            return TtsState(
                row["audio_ref"],
                row["next_index"],
                stored_options,
                row["expires_at"],
            )

    def begin_attempt(self, key, owner: str, index: int, lease: float) -> int | None:
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """SELECT lease_until, chunk_attempts
                FROM omni_ai_message_audio_summary_tts_generation
                WHERE tenant_id=%s AND execution_id=%s AND worker_owner=%s FOR UPDATE""",
                (*key, owner),
            )
            row = cursor.fetchone()
            now = time.time()
            if row is None or row["lease_until"] <= now:
                return None
            attempts = json.loads(row["chunk_attempts"])
            attempt = attempts.get(str(index), 0) + 1
            attempts[str(index)] = attempt
            # The generation lease lives on a separate row so a chunk result
            # transaction cannot delay starting the next synthesis attempt.
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_tts_generation
                SET lease_until=%s, chunk_attempts=%s
                WHERE tenant_id=%s AND execution_id=%s""",
                (now + lease, json.dumps(attempts), *key),
            )
            connection.commit()
            return attempt

    def save_chunk(self, key, owner: str, chunk: AudioChunk, lease: float) -> bool:
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            row = self._owned_audio(cursor, key, owner)
            if row is None:
                return False
            cursor.execute(
                """INSERT INTO omni_ai_message_audio_summary_audio_chunk
                (tenant_id, execution_id, chunk_index, chunk_payload)
                SELECT p.tenant_id, p.execution_id, p.chunk_index, %s
                FROM omni_ai_message_audio_summary_speech_part p
                LEFT JOIN omni_ai_message_audio_summary_audio_chunk c
                  ON c.tenant_id=p.tenant_id AND c.execution_id=p.execution_id
                  AND c.chunk_index=p.chunk_index
                WHERE p.tenant_id=%s AND p.execution_id=%s AND p.chunk_index=%s
                  AND c.chunk_index IS NULL""",
                (chunk.model_dump_json(), *key, chunk.chunkIndex),
            )
            if cursor.rowcount != 1:
                return False
            next_index = row["next_index"]
            if chunk.chunkIndex == next_index:
                cursor.execute(
                    """SELECT chunk_index FROM omni_ai_message_audio_summary_audio_chunk
                    WHERE tenant_id=%s AND execution_id=%s AND chunk_index >= %s
                    ORDER BY chunk_index""",
                    (*key, next_index),
                )
                for saved in cursor.fetchall():
                    if saved["chunk_index"] != next_index:
                        break
                    next_index += 1
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET next_index=%s, attempt_count=0, next_retry_at=0, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s""",
                (next_index, time.time(), *key),
            )
            connection.commit()
            return True

    def fail_attempt(
        self, key, owner: str, index: int, reason: str, retry_seconds: float | None
    ) -> bool:
        final = retry_seconds is None
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            row = self._owned_audio(cursor, key, owner)
            if row is None or row["next_index"] != index:
                return False
            now = time.time()
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio
                SET status=%s, failure_reason=%s, next_retry_at=%s,
                    worker_owner=NULL, lease_until=NULL, updated_at=%s
                WHERE tenant_id=%s AND execution_id=%s""",
                (
                    "FAILED" if final else "RUNNING",
                    reason if final else None,
                    now + (retry_seconds or 0),
                    now,
                    *key,
                ),
            )
            self._expire_generation(cursor, key)
            if final:
                cursor.execute(
                    """UPDATE omni_ai_message_audio_summary_execution
                    SET status='FAILED', failure_reason=%s, updated_at=%s
                    WHERE tenant_id=%s AND execution_id=%s AND status='RUNNING'""",
                    (reason, now, *key),
                )
                if cursor.rowcount != 1:
                    return False
            connection.commit()
            return True

    def finish(self, key, owner: str, count: int) -> bool:
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            row = self._owned_audio(cursor, key, owner)
            if row is None or row["next_index"] != count:
                return False
            now = time.time()
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_audio a
                SET a.status='SUCCEEDED', a.worker_owner=NULL, a.lease_until=NULL, a.updated_at=%s
                WHERE a.tenant_id=%s AND a.execution_id=%s
                  AND (SELECT COUNT(*) FROM omni_ai_message_audio_summary_audio_chunk c
                    WHERE c.tenant_id=a.tenant_id AND c.execution_id=a.execution_id)=%s
                  AND (SELECT COUNT(*) FROM omni_ai_message_audio_summary_speech_part p
                    WHERE p.tenant_id=a.tenant_id AND p.execution_id=a.execution_id)=%s""",
                (now, *key, count, count),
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
            self._expire_generation(cursor, key)
            connection.commit()
            return True

    @staticmethod
    def _lock_audio(cursor, key):
        cursor.execute(
            """SELECT audio_ref, next_index, synthesis_options, expires_at, status,
                attempt_count, worker_owner, lease_until, next_retry_at
            FROM omni_ai_message_audio_summary_audio
            WHERE tenant_id=%s AND execution_id=%s FOR UPDATE""",
            key,
        )
        return cursor.fetchone()

    def _owned_audio(self, cursor, key, owner):
        row = self._lock_audio(cursor, key)
        if not row or row["status"] != "RUNNING" or row["worker_owner"] != owner:
            return None
        cursor.execute(
            """SELECT lease_until FROM omni_ai_message_audio_summary_tts_generation
            WHERE tenant_id=%s AND execution_id=%s AND worker_owner=%s""",
            (*key, owner),
        )
        generation = cursor.fetchone()
        return row if generation and generation["lease_until"] > time.time() else None

    @staticmethod
    def _expire_generation(cursor, key):
        cursor.execute(
            """UPDATE omni_ai_message_audio_summary_tts_generation SET lease_until=0
            WHERE tenant_id=%s AND execution_id=%s""",
            key,
        )
