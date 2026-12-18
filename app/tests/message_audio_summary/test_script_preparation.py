import asyncio
import json
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pymysql
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.features.message_audio_summary.generator import (
    SpeechPartsGenerator,
    normalize_message,
)
from app.features.message_audio_summary.repository import (
    ExecutionConflictError,
    ExecutionRecord,
    immutable_request,
)
from app.features.message_audio_summary.router import (
    create_message_audio_summary_router,
)
from app.features.message_audio_summary.schemas import (
    MessageAudioSummaryRequest,
    MessageContext,
    SpeechParts,
)
from app.features.message_audio_summary.service import MessageAudioSummaryService

PAYLOAD = {
    "execution_id": "execution-1",
    "tenant_id": "tenant-1",
    "task_type": "MESSAGE_AUDIO_SUMMARY",
    "contract_version": 2,
    "input": {
        "request_id": "request-1",
        "type": "MESSAGE",
        "message": {
            "message_ref": "message-1",
            "subject": "API 테스트",
            "body": "오후 3시까지 API 테스트 결과를 회신해 주세요.",
            "body_format": "TEXT",
        },
        "voice": {"type": "D"},
        "audio_options": {"language": "ko", "format": "wav"},
    },
}
PARTS = {
    "speechParts": [
        {
            "chunkIndex": 0,
            "uiText": "오후 3시까지 API 테스트 결과를 회신해 주세요.",
            "ttsText": "오후 세 시까지 에이피아이 테스트 결과를 회신해 주세요.",
        }
    ]
}


class MemoryRepository:
    """Transactional repository test double; MariaDB is covered separately."""

    def __init__(self):
        self.records = {}
        self.owners = {}
        self.lock = threading.RLock()

    def accept(self, request):
        key = request.tenant_id, request.execution_id
        with self.lock:
            if key in self.records:
                if immutable_request(self.records[key].request) != immutable_request(
                    request
                ):
                    raise ExecutionConflictError()
            else:
                self.records[key] = ExecutionRecord(request, "ACCEPTED")
            return self.records[key]

    def find(self, tenant_id, execution_id):
        with self.lock:
            return self.records.get((tenant_id, execution_id))

    def recoverable(self):
        with self.lock:
            return [
                key
                for key, record in self.records.items()
                if record.status in {"ACCEPTED", "RUNNING"}
                and not record.parts
                and key not in self.owners
            ]

    def claim(self, tenant_id, execution_id, owner, lease_seconds, max_attempts):
        key = tenant_id, execution_id
        with self.lock:
            record = self.records.get(key)
            if (
                not record
                or record.parts
                or record.status == "FAILED"
                or key in self.owners
            ):
                return None
            self.owners[key] = owner
            record = replace(
                record, status="RUNNING", attempt_count=record.attempt_count + 1
            )
            self.records[key] = record
            return record

    def save_parts(self, tenant_id, execution_id, owner, parts):
        key = tenant_id, execution_id
        with self.lock:
            if self.owners.get(key) != owner:
                return False
            self.records[key] = replace(
                self.records[key], parts=tuple(parts.speechParts)
            )
            del self.owners[key]
            return True

    def fail_attempt(self, tenant_id, execution_id, owner, max_attempts, retry_seconds):
        key = tenant_id, execution_id
        with self.lock:
            if self.owners.get(key) != owner:
                return False
            record = self.records[key]
            failed = record.attempt_count >= max_attempts
            self.records[key] = replace(
                record,
                status="FAILED" if failed else "RUNNING",
                failure_reason="SCRIPT_GENERATION_FAILED" if failed else None,
            )
            del self.owners[key]
            return True


class Llm:
    def __init__(self, responses=None):
        self.requests = []
        self.responses = list(responses or [json.dumps(PARTS)])

    async def generate(self, request):
        self.requests.append(request)
        response = self.responses[min(len(self.requests) - 1, len(self.responses) - 1)]
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(content=response)


def make_service(repository=None, llm=None, **kwargs):
    return MessageAudioSummaryService(
        repository=repository or MemoryRepository(),
        generator=SpeechPartsGenerator(llm or Llm()),
        recovery_poll_seconds=0.01,
        retry_initial_seconds=0.01,
        **kwargs,
    )


def client_for(service):
    app = FastAPI()
    app.include_router(create_message_audio_summary_router(service), prefix="/ai/v1")
    return TestClient(app)


def wait_ready(service, terminal=False):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        response = service.find("tenant-1", "execution-1")
        if response and (
            response.status == "FAILED" if terminal else response.result is not None
        ):
            return response
        time.sleep(0.01)
    pytest.fail("execution did not reach expected state")


@pytest.mark.parametrize("valid_response", [True, False])
def test_generation_logs_received_validated_and_saved_stages(caplog, valid_response):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    raw = json.dumps(PARTS) if valid_response else "private invalid LLM output"
    service = make_service(llm=Llm([raw]))
    service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
    with asyncio.Runner() as runner:
        service._execute("tenant-1", "execution-1", runner=runner)

    assert "LLM response received execution_id='execution-1'" in caplog.text
    if valid_response:
        assert "parsed and validated execution_id='execution-1'" in caplog.text
        assert "DB save completed execution_id='execution-1'" in caplog.text
        assert "part_count=1" in caplog.text
    else:
        assert "error_type=ValidationError" in caplog.text
        assert "parsed and validated" not in caplog.text
        assert "DB save completed" not in caplog.text
    assert raw not in caplog.text
    assert PARTS["speechParts"][0]["uiText"] not in caplog.text
    assert PAYLOAD["input"]["message"]["body"] not in caplog.text


def test_generate_persists_parts_and_replay_restart_does_not_repeat_llm():
    repository, llm = MemoryRepository(), Llm()
    service = make_service(repository, llm)
    service.start()
    try:
        with client_for(service) as client:
            headers = {"X-Tenant-Id": "tenant-1"}
            assert (
                client.post(
                    "/ai/v1/message-audio-summary/generate",
                    json=PAYLOAD,
                    headers=headers,
                ).status_code
                == 202
            )
            wait_ready(service)
            for _ in range(3):
                assert (
                    client.post(
                        "/ai/v1/message-audio-summary/generate",
                        json=PAYLOAD,
                        headers=headers,
                    ).status_code
                    == 202
                )
            response = client.get(
                "/ai/v1/message-audio-summary/executions/execution-1", headers=headers
            )
            assert response.json() == {
                "executionId": "execution-1",
                "taskType": "MESSAGE_AUDIO_SUMMARY",
                "contractVersion": 2,
                "status": "RUNNING",
                "result": {
                    "messageRef": "message-1",
                    "uiParts": [
                        {"chunkIndex": 0, "uiText": PARTS["speechParts"][0]["uiText"]}
                    ],
                },
            }
            assert "ttsText" not in response.text
            assert len(llm.requests) == 1
            assert (
                repository.find("tenant-1", "execution-1").parts[0].ttsText
                == PARTS["speechParts"][0]["ttsText"]
            )
    finally:
        service.close()
    replacement_llm = Llm()
    restarted = make_service(repository, replacement_llm)
    restarted.start()
    try:
        restarted.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
        assert restarted._queue.empty()
        assert replacement_llm.requests == []
    finally:
        restarted.close()


@pytest.mark.parametrize("voice", ["S", "A"])
def test_rejects_unsupported_voice(voice):
    payload = json.loads(json.dumps(PAYLOAD))
    payload["input"]["voice"]["type"] = voice
    with client_for(make_service()) as client:
        response = client.post(
            "/ai/v1/message-audio-summary/generate",
            json=payload,
            headers={"X-Tenant-Id": "tenant-1"},
        )
    assert response.status_code == response.json()["status"] == 400
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize("message_ref", [None, "", " ", " padded", "padded ", "x" * 256])
def test_rejects_missing_or_invalid_nested_message_ref(message_ref):
    payload = json.loads(json.dumps(PAYLOAD))
    if message_ref is None:
        del payload["input"]["message"]["message_ref"]
    else:
        payload["input"]["message"]["message_ref"] = message_ref
    with client_for(make_service()) as client:
        response = client.post(
            "/ai/v1/message-audio-summary/generate",
            json=payload,
            headers={"X-Tenant-Id": "tenant-1"},
        )
    assert response.status_code == 400


def test_rejects_message_ref_at_input_level():
    payload = json.loads(json.dumps(PAYLOAD))
    payload["input"]["message_ref"] = payload["input"]["message"].pop("message_ref")
    with client_for(make_service()) as client:
        response = client.post(
            "/ai/v1/message-audio-summary/generate",
            json=payload,
            headers={"X-Tenant-Id": "tenant-1"},
        )
    assert response.status_code == 400


def test_validation_logs_transport_and_field_without_message_or_credentials(caplog):
    payload = json.loads(json.dumps(PAYLOAD))
    payload["input"]["voice"]["type"] = "S"
    with client_for(make_service()) as client:
        response = client.post(
            "/ai/v1/message-audio-summary/generate",
            json=payload,
            headers={
                "X-Tenant-Id": "tenant-1",
                "Upgrade": "h2c",
                "Connection": "Upgrade",
                "Authorization": "Bearer private-token",
            },
        )
    assert response.status_code == 400
    assert "upgrade request" in caplog.text
    assert "validation failed status=400" in caplog.text
    assert "h2c" in caplog.text
    assert "('body', 'input', 'voice', 'type')" in caplog.text
    assert "literal_error" in caplog.text
    assert payload["input"]["message"]["body"] not in caplog.text
    assert "private-token" not in caplog.text


def test_api_conflict_tenant_isolation_validation_and_storage_error():
    service = make_service()
    with client_for(service) as client:
        url = "/ai/v1/message-audio-summary/generate"
        headers = {"X-Tenant-Id": "tenant-1"}
        assert client.post(url, json=PAYLOAD, headers=headers).status_code == 202
        changed = json.loads(json.dumps(PAYLOAD))
        changed["input"]["message"]["body"] = "다른 본문"
        assert client.post(url, json=changed, headers=headers).status_code == 409
        assert (
            client.post(url, json=PAYLOAD, headers={"X-Tenant-Id": "other"}).status_code
            == 403
        )
        assert (
            client.get(
                "/ai/v1/message-audio-summary/executions/execution-1",
                headers={"X-Tenant-Id": "other"},
            ).status_code
            == 404
        )
        del changed["input"]["message"]["message_ref"]
        assert client.post(url, json=changed, headers=headers).status_code == 400
        service._repository.accept = lambda request: (_ for _ in ()).throw(
            pymysql.OperationalError("private database detail")
        )
        response = client.post(url, json=PAYLOAD, headers=headers)
        assert response.status_code == response.json()["status"] == 503
        assert "private" not in response.text


def test_recovery_picks_up_durable_accept_after_enqueue_failure():
    repository, llm = MemoryRepository(), Llm()
    repository.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
    service = make_service(repository, llm)
    service.start()
    try:
        assert wait_ready(service).status == "RUNNING"
        assert len(llm.requests) == 1
    finally:
        service.close()


def test_invalid_llm_output_retries_then_fails_without_exposing_private_output():
    llm = Llm(["invalid private LLM response"])
    service = make_service(llm=llm, max_attempts=2)
    service.start()
    try:
        service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
        response = wait_ready(service, terminal=True)
        assert response.failureReason == "SCRIPT_GENERATION_FAILED"
        assert len(llm.requests) == 2
        assert "private" not in response.model_dump_json()
        assert (
            service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD)).status
            == "FAILED"
        )
    finally:
        service.close()


def test_transient_llm_failure_recovers():
    llm = Llm([TimeoutError(), json.dumps(PARTS)])
    service = make_service(llm=llm)
    service.start()
    try:
        service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
        wait_ready(service)
        assert len(llm.requests) == 2
    finally:
        service.close()


@pytest.mark.parametrize(
    "parts",
    [
        [],
        [{"chunkIndex": 1, "uiText": "a", "ttsText": "a"}],
        [{"chunkIndex": 0, "uiText": " ", "ttsText": "a"}],
        [
            {"chunkIndex": 0, "uiText": "a", "ttsText": "a"},
            {"chunkIndex": 0, "uiText": "b", "ttsText": "b"},
        ],
    ],
)
def test_invalid_part_boundaries_rejected(parts):
    with pytest.raises(ValidationError):
        SpeechParts.model_validate({"speechParts": parts})


def test_html_normalization_and_single_llm_call():
    message = MessageContext(
        message_ref="message-1",
        subject="  API  요청 ",
        body="<style>hidden</style><p>오후 3시까지</p><script>bad()</script><p>회신 &amp; 확인</p>",
        body_format="HTML",
    )
    assert normalize_message(message) == {
        "subject": "API 요청",
        "body": "오후 3시까지 회신 & 확인",
    }
    llm = Llm()
    parts = asyncio.run(SpeechPartsGenerator(llm).generate(message))
    assert len(parts.speechParts) == len(llm.requests) == 1
    assert "bad()" not in llm.requests[0].messages[1].content


def test_generator_enforces_configured_tts_chunk_length():
    message = MessageAudioSummaryRequest.model_validate(PAYLOAD).input.message
    limit = len(PARTS["speechParts"][0]["ttsText"])
    assert asyncio.run(
        SpeechPartsGenerator(Llm(), max_chunk_chars=limit).generate(message)
    )

    llm = Llm()
    with pytest.raises(ValueError, match="configured TTS chunk length"):
        asyncio.run(
            SpeechPartsGenerator(llm, max_chunk_chars=limit - 1).generate(message)
        )
    assert f"최대 {limit - 1}자" in llm.requests[0].messages[0].content


def test_generator_enforces_configured_tts_chunk_count():
    message = MessageAudioSummaryRequest.model_validate(PAYLOAD).input.message
    part = PARTS["speechParts"][0]
    llm = Llm([json.dumps({"speechParts": [part, {**part, "chunkIndex": 1}]})])
    with pytest.raises(ValueError, match="configured TTS chunk count"):
        asyncio.run(SpeechPartsGenerator(llm, max_chunks=1).generate(message))
    assert "최대 1개" in llm.requests[0].messages[0].content
    assert "{{" not in llm.requests[0].messages[0].content


@pytest.mark.parametrize("limit,draft,two,three", [(100, 220, 200, 300), (80, 176, 160, 240)])
def test_generator_plans_total_spoken_length_in_chunk_units(limit, draft, two, three):
    message = MessageAudioSummaryRequest.model_validate(PAYLOAD).input.message
    llm = Llm()
    asyncio.run(
        SpeechPartsGenerator(llm, max_chunk_chars=limit, max_chunks=5).generate(message)
    )

    prompt = llm.requests[0].messages[0].content
    assert f"전체 ttsText 기준으로 {limit}자의 배수" in prompt
    assert f"초안이 {draft}자라면" in prompt
    assert f"{two}자 안팎의 두 청크" in prompt
    assert f"전체를 {three}자에 가까운 분량" in prompt
    assert f"최대 ttsText 길이 | {limit}자" in prompt
    assert "최대 5개" in prompt
    assert f"전체 ttsText 최대 길이 | {5 * limit}자" in prompt
    assert "## 1.4 발언 및 인용문" in prompt
    assert "## 2.4 숫자 및 단위" in prompt
    assert "청크당 권장 최대 길이는 ttsText 기준 120자" not in prompt
    assert "{{" not in prompt
    assert "전체 길이가 294자인 경우" not in prompt


def test_generator_packs_adjacent_short_chunks_before_validating_count(caplog):
    message = MessageAudioSummaryRequest.model_validate(PAYLOAD).input.message
    source = [
        {"chunkIndex": index, "uiText": f"표시 {index}.", "ttsText": "가" * (length - 1) + "."}
        for index, length in enumerate((24, 27, 39, 43, 40))
    ]
    llm = Llm([json.dumps({"speechParts": source})])
    caplog.set_level("INFO")
    result = asyncio.run(
        SpeechPartsGenerator(llm, max_chunk_chars=100, max_chunks=2).generate(message)
    )

    assert [part.chunkIndex for part in result.speechParts] == [0, 1]
    assert [len(part.ttsText) for part in result.speechParts] == [92, 84]
    assert [part.uiText for part in result.speechParts] == ["표시 0. 표시 1. 표시 2.", "표시 3. 표시 4."]
    assert " ".join(part.ttsText for part in result.speechParts) == " ".join(
        part["ttsText"] for part in source
    )
    assert "llm_part_count=5 tts_chunk_chars=[92, 84] max_chunk_chars=100" in caplog.text


def test_enqueue_failure_removes_set_marker(monkeypatch):
    service = make_service()

    def fail(key):
        raise queue.Full()

    import queue

    monkeypatch.setattr(service._queue, "put_nowait", fail)
    with pytest.raises(queue.Full):
        service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
    assert service._queued == set()
    assert service.find("tenant-1", "execution-1").status == "ACCEPTED"


def test_callback_retry_uses_same_event_and_does_not_change_persisted_script(
    monkeypatch,
):
    import httpx

    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(503 if len(calls) == 1 else 200, json={"applied": True})

    transport = httpx.MockTransport(handle)
    real_client = httpx.Client
    monkeypatch.setattr(
        "app.features.message_audio_summary.service.httpx.Client",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    repository = MemoryRepository()
    request = MessageAudioSummaryRequest.model_validate(PAYLOAD)
    repository.accept(request)
    repository.claim("tenant-1", "execution-1", "owner", 180, 3)
    repository.save_parts(
        "tenant-1", "execution-1", "owner", SpeechParts.model_validate(PARTS)
    )
    service = make_service(repository, callback_base_url="http://orchestrator.test")
    # Skip retry delays in this unit test; no network request is made.
    monkeypatch.setattr(service._stop, "wait", lambda seconds: False)
    service._notify(repository.find("tenant-1", "execution-1"), "SCRIPT_READY")
    assert len(calls) == 2
    first, second = [json.loads(call.content) for call in calls]
    assert first == second
    assert first["eventType"] == "SCRIPT_READY"
    assert first["status"] == "RUNNING"
    assert calls[0].headers["X-Tenant-Id"] == "tenant-1"
    assert calls[0].url.path == "/api/v1/message-audio-summaries/execution-results"
    assert "ttsText" not in calls[0].content.decode()
    assert service.find("tenant-1", "execution-1").result is not None


def test_commit_acknowledgement_loss_does_not_regenerate_script():
    class UncertainCommit(MemoryRepository):
        def save_parts(self, *args):
            super().save_parts(*args)
            raise pymysql.OperationalError("commit acknowledgement lost")

    repository, llm = UncertainCommit(), Llm()
    service = make_service(repository, llm)
    service.start()
    try:
        request = MessageAudioSummaryRequest.model_validate(PAYLOAD)
        service.accept(request)
        wait_ready(service)
        service.accept(request)
        assert repository.recoverable() == []
        assert len(llm.requests) == 1
    finally:
        service.close()


def test_llm_timeout_is_bounded_and_final_failure_is_safe():
    class SlowLlm:
        async def generate(self, request):
            await asyncio.sleep(10)

    service = make_service(
        llm=SlowLlm(), llm_timeout_seconds=0.01, lease_seconds=1, max_attempts=1
    )
    service.start()
    try:
        service.accept(MessageAudioSummaryRequest.model_validate(PAYLOAD))
        assert (
            wait_ready(service, terminal=True).failureReason
            == "SCRIPT_GENERATION_FAILED"
        )
    finally:
        service.close()


def test_concurrent_accepts_enqueue_once():
    service = make_service()
    request = MessageAudioSummaryRequest.model_validate(PAYLOAD)
    threads = [
        threading.Thread(target=service.accept, args=(request,)) for _ in range(20)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert service._queue.qsize() == len(service._queued) == 1


def test_bootstrap_registers_script_api_and_manages_service_lifecycle(monkeypatch):
    from dataclasses import replace

    from app import bootstrap

    service = make_service()

    class ReturnedService:
        def start(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(
        bootstrap,
        "settings",
        replace(
            bootstrap.settings, openrouter_api_key="test-key", groq_api_key="test-key"
        ),
    )
    monkeypatch.setattr(
        bootstrap,
        "create_returned_message_topics_execution_service",
        lambda **kwargs: ReturnedService(),
    )
    monkeypatch.setattr(
        bootstrap, "create_message_audio_summary_service", lambda **kwargs: service
    )
    monkeypatch.setattr(
        bootstrap, "create_audio_chunk_download_service", lambda **kwargs: object()
    )
    with TestClient(bootstrap.create_app()) as client:
        assert "/ai/v1/message-audio-summary/audio/{audioRef}/chunks/{chunkIndex}" in (
            client.get("/openapi.json").json()["paths"]
        )
        response = client.post(
            "/ai/v1/message-audio-summary/generate",
            json=PAYLOAD,
            headers={"X-Tenant-Id": "tenant-1"},
        )
        assert response.status_code == 202
        wait_ready(service)
    assert service._stop.is_set()
    assert all(not thread.is_alive() for thread in service._threads)


def test_jdbc_connection_compatibility_and_rollback_on_storage_failure(monkeypatch):
    from app.shared.mariadb import MariaDbConnections

    calls = []

    class Connection:
        def rollback(self):
            calls.append("rollback")

        def close(self):
            calls.append("close")

    def connect(**options):
        assert options["host"] == "localhost"
        assert options["database"] == "omni"
        assert options["charset"] == "utf8mb4"
        assert options["user"] == "user"
        assert options["password"] == "secret"
        return Connection()

    monkeypatch.setattr("app.shared.mariadb.pymysql.connect", connect)
    connections = MariaDbConnections(
        "jdbc:mariadb://localhost:3306/omni?characterEncoding=UTF-8", "user", "secret"
    )
    with pytest.raises(pymysql.OperationalError), connections.connection():
        raise pymysql.OperationalError("write failed")
    assert calls == ["rollback", "close"]
