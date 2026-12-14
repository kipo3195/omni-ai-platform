"""Read committed chunk metadata before exposing a stored WAV."""

import logging
import re
import secrets
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path as FilePath
from typing import Protocol

import pymysql
from fastapi import APIRouter, Header, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute

from app.features.message_audio_summary.audio_storage import AudioStorage
from app.features.message_audio_summary.schemas import AudioChunk
from app.shared.mariadb import MariaDbConnections

logger = logging.getLogger(__name__)


def download_problem(status: int, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={
            "type": "about:blank",
            "title": HTTPStatus(status).phrase,
            "status": status,
            "detail": detail,
        },
    )


class DownloadRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                return download_problem(400, "Invalid audio chunk request")

        return handle


class CompleteFileResponse(FileResponse):
    async def __call__(self, scope, receive, send):
        # This internal contract always returns a full chunk, including on Range requests.
        scope = dict(scope)
        scope["headers"] = [
            (name, value)
            for name, value in scope["headers"]
            if name.lower() not in {b"range", b"if-range"}
        ]
        await super().__call__(scope, receive, send)


class ChunkRepository(Protocol):
    def find_chunk(
        self, tenant_id: str, audio_ref: str, index: int
    ) -> AudioChunk | None: ...


class MariaDbAudioChunkRepository:
    def __init__(self, connections: MariaDbConnections):
        self._connections = connections

    def find_chunk(
        self, tenant_id: str, audio_ref: str, index: int
    ) -> AudioChunk | None:
        with (
            self._connections.connection() as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute(
                """SELECT c.chunk_payload
                FROM omni_ai_message_audio_summary_audio a
                JOIN omni_ai_message_audio_summary_audio_chunk c
                  ON c.tenant_id=a.tenant_id AND c.execution_id=a.execution_id
                WHERE a.tenant_id=%s AND a.audio_ref=%s AND c.chunk_index=%s""",
                (tenant_id, audio_ref, index),
            )
            row = cursor.fetchone()
        return AudioChunk.model_validate_json(row["chunk_payload"]) if row else None


class DownloadError(Exception):
    def __init__(self, status: int, detail: str):
        self.status, self.detail = status, detail


class AudioChunkDownloadService:
    def __init__(self, repository: ChunkRepository, storage: AudioStorage):
        self.repository, self.storage = repository, storage

    def prepare(self, tenant_id: str, audio_ref: str, index: int) -> FilePath:
        try:
            chunk = self.repository.find_chunk(tenant_id, audio_ref, index)
            if chunk is None:
                raise DownloadError(404, "Audio chunk not found")
            expires = datetime.fromisoformat(chunk.expiresAt)
            if expires.tzinfo is None:
                raise ValueError("expiry must include timezone")
            if expires <= datetime.now(UTC):
                raise DownloadError(410, "Audio chunk expired")
            if (
                chunk.chunkIndex != index
                or chunk.chunkRef != f"{audio_ref}/{index:06d}/audio.wav"
            ):
                raise ValueError("stored chunk identity mismatch")
            return self.storage.download_path(audio_ref, index, chunk.sizeBytes)
        except (pymysql.MySQLError, OSError, ValueError) as exc:
            logger.warning(
                "Audio chunk unavailable tenant_id=%r audio_ref=%s chunk_index=%s error_type=%s",
                tenant_id,
                audio_ref,
                index,
                type(exc).__name__,
            )
            raise DownloadError(503, "Audio chunk storage unavailable") from None


def create_audio_chunk_download_router(
    service: AudioChunkDownloadService,
    *,
    auth_header: str = "X-API-Key",
    auth_value: str = "",
) -> APIRouter:
    if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", auth_header):
        raise ValueError("Invalid download authentication header")
    if "\r" in auth_value or "\n" in auth_value:
        raise ValueError("Invalid download authentication value")
    router = APIRouter(
        prefix="/message-audio-summary",
        tags=["message-audio-summary"],
        route_class=DownloadRoute,
    )

    @router.get(
        "/audio/{audioRef}/chunks/{chunkIndex}",
        response_class=FileResponse,
        responses={
            200: {
                "content": {
                    "audio/wav": {"schema": {"type": "string", "format": "binary"}}
                }
            }
        },
    )
    def download(
        request: Request,
        audioRef: str = Path(pattern=r"^audio-[a-f0-9]{32}$"),
        chunkIndex: int = Path(ge=0, le=2147483647),
        x_tenant_id: str = Header(alias="X-Tenant-Id", min_length=1, max_length=255),
    ):
        try:
            if auth_value and not secrets.compare_digest(
                request.headers.get(auth_header, "").encode(), auth_value.encode()
            ):
                raise DownloadError(403, "Service authentication failed")
            if x_tenant_id != x_tenant_id.strip() or not x_tenant_id.strip():
                raise DownloadError(400, "Invalid tenant identifier")
            path = service.prepare(x_tenant_id, audioRef, chunkIndex)
            return CompleteFileResponse(
                path,
                media_type="audio/wav",
                headers={"Cache-Control": "no-store", "Accept-Ranges": "none"},
            )
        except DownloadError as exc:
            return download_problem(exc.status, exc.detail)

    return router
