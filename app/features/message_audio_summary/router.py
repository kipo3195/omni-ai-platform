import logging

import pymysql
from fastapi import APIRouter, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.features.message_audio_summary.repository import ExecutionConflictError
from app.features.message_audio_summary.schemas import (
    ExecutionResponse,
    MessageAudioSummaryRequest,
)
from app.features.message_audio_summary.service import MessageAudioSummaryService

logger = logging.getLogger(__name__)


def problem(status: int, title: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        media_type="application/problem+json",
        content={"type": "about:blank", "title": title, "status": status},
    )


class ContractRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            # Allowlist transport headers; never log message bodies or credentials.
            transport = {
                name: request.headers[name][:256]
                for name in (
                    "content-type",
                    "content-length",
                    "transfer-encoding",
                    "connection",
                    "upgrade",
                )
                if name in request.headers
            }
            if "upgrade" in request.headers:
                logger.warning(
                    "Message audio summary upgrade request method=%s path=%s "
                    "http_version=%s transport=%r",
                    request.method,
                    request.url.path,
                    request.scope.get("http_version"),
                    transport,
                )
            try:
                return await handler(request)
            except RequestValidationError as exc:
                # Raw errors include input/ctx, which can contain the original message.
                errors = [
                    {"loc": error["loc"], "type": error["type"]}
                    for error in exc.errors()
                ]
                logger.warning(
                    "Message audio summary validation failed status=400 "
                    "method=%s path=%s http_version=%s transport=%r errors=%r",
                    request.method,
                    request.url.path,
                    request.scope.get("http_version"),
                    transport,
                    errors,
                )
                return problem(400, "Invalid message audio summary request")
            except ExecutionConflictError:
                return problem(409, "Execution immutable request conflicts")
            except pymysql.MySQLError:
                return problem(503, "Execution storage unavailable")

        return handle


def create_message_audio_summary_router(
    service: MessageAudioSummaryService,
) -> APIRouter:
    router = APIRouter(
        prefix="/message-audio-summary",
        tags=["message-audio-summary"],
        route_class=ContractRoute,
    )

    @router.post(
        "/generate",
        response_model=ExecutionResponse,
        response_model_exclude_none=True,
        status_code=202,
    )
    def generate(
        request: MessageAudioSummaryRequest,
        response: Response,
        x_tenant_id: str = Header(alias="X-Tenant-Id"),
    ):
        if x_tenant_id != request.tenant_id:
            return problem(403, "Tenant scope does not match request")
        execution = service.accept(request)
        response.status_code = (
            200 if execution.status in {"SUCCEEDED", "FAILED", "CANCELLED"} else 202
        )
        return execution

    @router.get(
        "/executions/{execution_id}",
        response_model=ExecutionResponse,
        response_model_exclude_none=True,
    )
    def get_execution(
        execution_id: str, x_tenant_id: str = Header(alias="X-Tenant-Id")
    ):
        execution = service.find(x_tenant_id, execution_id)
        return problem(404, "Execution not found") if execution is None else execution

    return router
