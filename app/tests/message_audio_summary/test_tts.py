"""Exercise real HTTP serialization, sequential synthesis, storage and callbacks."""

import asyncio
import io
import json
import os
import queue
import threading
import time
import uuid
import wave
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pymysql
import pytest

from app.core.config import Settings
from app.core.settings.features.message_audio_summary import MessageAudioSummarySettings
from app.features.message_audio_summary import composition
from app.features.message_audio_summary.audio_storage import (
    AudioStorage,
    synthesis_fingerprint,
)
from app.features.message_audio_summary.composition import (
    create_message_audio_summary_service,
)
from app.features.message_audio_summary.download import MariaDbAudioChunkRepository
from app.features.message_audio_summary.repository import MariaDbExecutionRepository
from app.features.message_audio_summary.schemas import (
    AudioResult,
    MessageAudioSummaryRequest,
)
from app.features.message_audio_summary.tts_client import (
    GptSoVitsClient,
    QwenTtsClient,
    TtsError,
    provider_error_detail,
    read_provider_error,
)
from app.features.message_audio_summary.tts_repository import (
    MariaDbTtsRepository,
    TtsState,
)
from app.features.message_audio_summary.tts_worker import TtsWorker
from app.shared.mariadb import MariaDbConnections
from app.tests.message_audio_summary.test_script_preparation import (
    PAYLOAD,
    Llm,
    MemoryRepository,
    client_for,
    make_service,
)

OPTIONS = {
    "text_lang": "ko",
    "ref_audio_path": "/mac/reference.wav",
    "prompt_text": "private reference transcript",
    "prompt_lang": "ko",
    "text_split_method": "cut0",
    "batch_size": 1,
    "media_type": "wav",
    "streaming_mode": False,
    "parallel_infer": False,
}
THREE_PARTS = {
    "speechParts": [
        {"chunkIndex": i, "uiText": f"표시 {i}", "ttsText": f"비공개 합성 문장 {i}."}
        for i in range(3)
    ]
}


def wav_bytes():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 1600)
    return data.getvalue()


@pytest.fixture
def upstream():
    state = SimpleNamespace(
        tts=[],
        callbacks=[],
        callback_headers=[],
        tts_status=[],
        callback_status=[],
        body=wav_bytes(),
        error_body=b'{"message":"private provider error"}',
        delay=0,
        tts_headers={},
        callback_gate=None,
    )

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/tts":
                state.tts.append(payload)
                status = state.tts_status.pop(0) if state.tts_status else 200
                body = state.body if status == 200 else state.error_body
                time.sleep(state.delay)
            elif self.path == "/api/v1/message-audio-summaries/execution-results":
                state.callbacks.append(payload)
                state.callback_headers.append(self.headers.get("X-Tenant-Id"))
                status = state.callback_status.pop(0) if state.callback_status else 200
                body = b'{"applied":true}'
                if state.callback_gate is not None:
                    state.callback_gate.wait(timeout=3)
            else:
                status, body = 501, b""
            self.send_response(status)
            self.send_header(
                "Content-Type",
                "audio/wav"
                if self.path == "/tts" and status == 200
                else "application/json",
            )
            self.send_header("Content-Length", str(len(body)))
            if self.path == "/tts" and status == 200:
                for name, value in state.tts_headers.items():
                    self.send_header(name, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


class MemoryTtsRepository:
    def __init__(self, executions):
        self.executions = executions
        self.state = None
        self.attempts = {}
        self.owner = None
        self.retry_at = 0

    def recoverable(self):
        return [
            key
            for key, r in self.executions.records.items()
            if r.parts
            and r.status == "RUNNING"
            and self.owner is None
            and self.retry_at <= time.time()
        ]

    def claim(self, key, owner, lease, options, retention):
        if (
            self.owner
            or self.executions.find(*key).status != "RUNNING"
            or self.retry_at > time.time()
        ):
            return None
        if self.state is None:
            self.state = TtsState(
                "audio-" + uuid.uuid4().hex, 0, options, "2099-01-01T00:00:00Z"
            )
            self.executions.records[key] = replace(
                self.executions.find(*key),
                audio=AudioResult(audioRef=self.state.audio_ref, status="RUNNING"),
            )
        self.owner = owner
        return replace(self.state)

    def begin_attempt(self, key, owner, index, lease):
        assert owner == self.owner
        self.attempts[index] = self.attempts.get(index, 0) + 1
        return self.attempts[index]

    def save_chunk(self, key, owner, chunk, lease):
        assert owner == self.owner
        record = self.executions.find(*key)
        chunks = {saved.chunkIndex: saved for saved in record.audio.chunks}
        if chunk.chunkIndex in chunks:
            return False
        chunks[chunk.chunkIndex] = chunk
        self.executions.records[key] = replace(
            record,
            audio=record.audio.model_copy(
                update={"chunks": [chunks[index] for index in sorted(chunks)]}
            ),
        )
        while self.state.next_index in chunks:
            self.state.next_index += 1
        return True

    def fail_attempt(self, key, owner, index, reason, retry_seconds):
        assert owner == self.owner and index == self.state.next_index
        self.owner = None
        self.retry_at = time.time() + (retry_seconds or 0)
        if retry_seconds is None:
            record = self.executions.find(*key)
            self.executions.records[key] = replace(
                record,
                status="FAILED",
                failure_reason=reason,
                audio=record.audio.model_copy(
                    update={"status": "FAILED", "failureReason": reason}
                ),
            )
        return True

    def finish(self, key, owner, count):
        if self.state.next_index != count or owner != self.owner:
            return False
        record = self.executions.find(*key)
        self.executions.records[key] = replace(
            record,
            status="SUCCEEDED",
            audio=record.audio.model_copy(update={"status": "SUCCEEDED"}),
        )
        self.owner = None
        return True


def build_service(
    upstream,
    tmp_path,
    *,
    executions=None,
    tts_repository=None,
    timeout=2,
    callback_attempts=1,
):
    executions = executions or MemoryRepository()
    tts_repository = tts_repository or MemoryTtsRepository(executions)
    llm = Llm([json.dumps(THREE_PARTS)])
    service = make_service(
        repository=executions,
        llm=llm,
        callback_base_url=upstream.url,
        callback_max_attempts=callback_attempts,
        tts_worker_factory=lambda repo, notify: TtsWorker(
            repository=tts_repository,
            executions=repo,
            client=GptSoVitsClient(upstream.url + "/tts", timeout_seconds=timeout),
            storage=AudioStorage(tmp_path),
            notify=notify,
            options=OPTIONS,
            lease_seconds=30,
            retry_seconds=0.01,
        ),
    )
    return service, llm, tts_repository


def prepare(service, request=None):
    request = request or MessageAudioSummaryRequest.model_validate(PAYLOAD)
    service.accept(request)
    with asyncio.Runner() as runner:
        service._execute(request.tenant_id, request.execution_id, runner=runner)
    return request.tenant_id, request.execution_id


def test_real_http_sequential_wavs_partial_callbacks_status_and_logs(
    upstream, tmp_path, caplog
):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    service, llm, repository = build_service(upstream, tmp_path)
    key = prepare(service)
    service._tts._execute(key)
    assert [r["text"] for r in upstream.tts] == [
        p["ttsText"] for p in THREE_PARTS["speechParts"]
    ]
    assert all(
        {k: v for k, v in r.items() if k != "text"} == OPTIONS for r in upstream.tts
    )
    assert [c["eventType"] for c in upstream.callbacks] == [
        "SCRIPT_READY",
        "PART_READY",
        "PART_READY",
        "PART_READY",
        "COMPLETED",
    ]
    assert set(upstream.callback_headers) == {"tenant-1"}
    for i, event in enumerate(upstream.callbacks[1:4]):
        assert event["status"] == "RUNNING"
        assert "uiParts" not in event["result"]
        assert [c["chunkIndex"] for c in event["result"]["audio"][0]["chunks"]] == [i]
    final = upstream.callbacks[-1]
    assert final["status"] == "SUCCEEDED"
    assert (
        len(final["result"]["uiParts"])
        == len(final["result"]["audio"][0]["chunks"])
        == 3
    )
    for chunk in final["result"]["audio"][0]["chunks"]:
        assert (tmp_path / chunk["chunkRef"]).is_file()
        assert chunk["durationMs"] == 100
    with client_for(service) as client:
        headers = {"X-Tenant-Id": "tenant-1"}
        status = client.get(
            "/ai/v1/message-audio-summary/executions/execution-1", headers=headers
        )
        assert status.json()["result"] == final["result"]
        assert (
            client.post(
                "/ai/v1/message-audio-summary/generate", headers=headers, json=PAYLOAD
            ).status_code
            == 200
        )
    assert len(llm.requests) == 1
    assert repository.state.next_index == 3
    assert "TTS request started" in caplog.text
    assert "http_status=200" in caplog.text
    assert "next_index=3" in caplog.text
    assert "event_type=COMPLETED" in caplog.text
    for part in THREE_PARTS["speechParts"]:
        assert part["ttsText"] not in caplog.text
    assert OPTIONS["prompt_text"] not in caplog.text
    assert "ttsText" not in json.dumps(upstream.callbacks)


def test_qwen_sends_text_only_and_logs_provider_timing(
    upstream, tmp_path, caplog, monkeypatch
):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    upstream.tts_headers = {
        "X-Audio-Seconds": "0.1",
        "X-Token-Seconds": "0.02",
        "X-Decode-Seconds": "0.01",
        "X-Encode-Seconds": "0.004",
        "X-Total-Seconds": "0.034",
        "X-Queue-Seconds": "0.001",
        "X-RTF": "0.34",
    }
    executions = MemoryRepository()
    repository = MemoryTtsRepository(executions)
    monkeypatch.setattr(composition, "MariaDbExecutionRepository", lambda _: executions)
    monkeypatch.setattr(
        composition, "MariaDbTtsRepository", lambda _, **options: repository
    )
    monkeypatch.setenv("MESSAGE_AUDIO_SUMMARY_TTS_PROVIDER", "QWEN")
    monkeypatch.setenv("MESSAGE_AUDIO_SUMMARY_TTS_MAX_ACTIVE_EXECUTIONS", "4")
    monkeypatch.setenv("MESSAGE_AUDIO_SUMMARY_TTS_WORKER_COUNT", "3")
    monkeypatch.setenv("MESSAGE_AUDIO_SUMMARY_TTS_MAX_CHUNK_CHARS", "95")
    settings = replace(
        Settings(),
        datasource_url="mariadb://localhost/message_audio_summary_test",
        message_audio_summary_tts_url=upstream.url + "/tts",
        message_audio_summary_tts_ref_audio_path="",
        message_audio_summary_tts_prompt_text="",
        message_audio_summary_audio_storage_root=str(tmp_path),
    )
    llm = Llm([json.dumps(THREE_PARTS)])
    service = create_message_audio_summary_service(settings=settings, llm_client=llm)
    assert isinstance(service._tts.client, QwenTtsClient)
    assert (service._tts._max_active_executions, service._tts._worker_count) == (4, 3)
    service._tts._execute(prepare(service))

    assert upstream.tts == [
        {"text": " ".join(p["ttsText"] for p in THREE_PARTS["speechParts"])}
    ]
    for header, value in upstream.tts_headers.items():
        metric = header[2:].lower().replace("-", "_")
        assert f"provider_{metric}={float(value):.6f}" in caplog.text
    assert "provider=QWEN" in caplog.text
    assert "wav_seconds=0.100" in caplog.text
    assert "최대 ttsText 길이 | 95자" in llm.requests[0].messages[0].content


def test_slow_script_callback_does_not_delay_synthesis(upstream, tmp_path):
    upstream.callback_gate = threading.Event()
    service, _, _ = build_service(upstream, tmp_path)
    request = MessageAudioSummaryRequest.model_validate(PAYLOAD)
    service.start()
    try:
        service.accept(request)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if (
                service.find(request.tenant_id, request.execution_id).status
                == "SUCCEEDED"
            ):
                break
            time.sleep(0.01)
        assert (
            service.find(request.tenant_id, request.execution_id).status == "SUCCEEDED"
        )
        assert len(upstream.tts) == 3
    finally:
        upstream.callback_gate.set()
        service.close()


def test_next_chunk_synthesizes_while_result_commit_is_blocked(upstream, tmp_path, monkeypatch):
    service, _, repository = build_service(upstream, tmp_path)
    result_started = threading.Event()
    allow_commit = threading.Event()
    save_chunk = repository.save_chunk

    def delayed_commit(key, owner, chunk, lease):
        if chunk.chunkIndex == 0:
            result_started.set()
            assert allow_commit.wait(timeout=5)
        return save_chunk(key, owner, chunk, lease)

    monkeypatch.setattr(repository, "save_chunk", delayed_commit)
    key = prepare(service)
    service.start()
    try:
        assert result_started.wait(timeout=3)
        deadline = time.monotonic() + 3
        while len(upstream.tts) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(upstream.tts) == 3
        assert service.find(*key).result.audio[0].chunks == []
        allow_commit.set()
        deadline = time.monotonic() + 3
        while service.find(*key).status == "RUNNING" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert service.find(*key).status == "SUCCEEDED"
    finally:
        allow_commit.set()
        service.close()


def test_scheduler_rotates_chunks_and_caps_active_executions(
    upstream, tmp_path, monkeypatch
):
    service, _, _ = build_service(upstream, tmp_path)
    worker = service._tts
    resumed = []
    complete = threading.Event()

    def chunks(key):
        resumed.append((key, 0))
        yield True
        resumed.append((key, 1))
        if len(resumed) == 8:
            complete.set()
        yield False

    monkeypatch.setattr(worker, "_execution_chunks", chunks)
    worker._worker_count = 1
    worker._max_active_executions = 3
    a, b, c, d = [("tenant-1", name) for name in "ABCD"]
    for key in (a, b, c, d):
        worker.enqueue(key)
    worker.start()
    try:
        assert complete.wait(timeout=2)
    finally:
        worker.close()
    assert resumed == [(a, 0), (b, 0), (c, 0), (a, 1), (b, 1), (c, 1), (d, 0), (d, 1)]


def test_scheduler_caps_concurrent_tts_work(upstream, tmp_path, monkeypatch):
    service, _, _ = build_service(upstream, tmp_path)
    worker = service._tts
    started = queue.Queue()
    release = threading.Event()

    def chunks(key):
        started.put(key)
        release.wait(timeout=2)
        yield False

    monkeypatch.setattr(worker, "_execution_chunks", chunks)
    a, b, c = [("tenant-1", name) for name in "ABC"]
    for key in (a, b, c):
        worker.enqueue(key)
    worker.start()
    try:
        assert {started.get(timeout=2), started.get(timeout=2)} == {a, b}
        with pytest.raises(queue.Empty):
            started.get(timeout=0.05)
        release.set()
        assert started.get(timeout=2) == c
    finally:
        release.set()
        worker.close()


def test_first_chunk_retry_blocks_later_chunks_and_does_not_repeat_llm(
    upstream, tmp_path
):
    upstream.tts_status = [503]
    service, llm, repository = build_service(upstream, tmp_path)
    key = prepare(service)
    service._tts._execute(key)
    assert repository.state.next_index == 0
    assert len(upstream.tts) == 1
    assert service.find(*key).status == "RUNNING"
    time.sleep(0.02)
    service._tts._execute(key)
    assert [r["text"] for r in upstream.tts] == [
        THREE_PARTS["speechParts"][0]["ttsText"],
        *[p["ttsText"] for p in THREE_PARTS["speechParts"]],
    ]
    assert service.find(*key).status == "SUCCEEDED"
    assert len(llm.requests) == 1


@pytest.mark.parametrize("failure", ["invalid", "timeout", "http400", "http504"])
def test_terminal_failure_keeps_next_index_and_reports_safe_reason(
    upstream, tmp_path, failure
):
    if failure == "invalid":
        upstream.body = b"private invalid provider content"
    elif failure == "timeout":
        upstream.delay = 0.15
    else:
        upstream.tts_status = [int(failure[4:])]
    service, _, repository = build_service(
        upstream, tmp_path, timeout=0.03 if failure == "timeout" else 2
    )
    key = prepare(service)
    service._tts._execute(key)
    status = service.find(*key)
    assert status.status == "FAILED"
    assert repository.state.next_index == 0
    assert len(upstream.tts) == 1
    assert upstream.callbacks[-1]["eventType"] == "FAILED"
    assert "private" not in status.failureReason
    assert not list(tmp_path.rglob("audio.wav"))


def test_callback_loss_does_not_stop_generation_and_status_has_all_chunks(
    upstream, tmp_path
):
    upstream.callback_status = [503] * 5
    service, _, _ = build_service(upstream, tmp_path)
    key = prepare(service)
    service._tts._execute(key)
    assert service.find(*key).status == "SUCCEEDED"
    assert len(service.find(*key).result.audio[0].chunks) == 3
    assert len(upstream.tts) == 3


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"message": "ref_audio_path is required"}, "MISSING_REFERENCE_AUDIO"),
        (
            {"message": "text_lang: ko is not supported in version v1"},
            "UNSUPPORTED_TEXT_LANGUAGE",
        ),
        (
            {"message": "prompt_lang: ko is not supported in version v1"},
            "UNSUPPORTED_REFERENCE_LANGUAGE",
        ),
        (
            {
                "message": "tts failed",
                "Exception": "Error opening '/private/voice.wav': System error.",
            },
            "FILE_UNREADABLE",
        ),
        (
            {"message": "tts failed", "Exception": "参考音频在3~10秒范围外，请更换！"},
            "REFERENCE_DURATION_INVALID",
        ),
        (
            {"message": "private provider error echoed private transcript"},
            "UNCLASSIFIED",
        ),
        (
            {"message": "tts failed", "Exception": "MPS backend out of memory"},
            "DEVICE_MEMORY_EXHAUSTED",
        ),
        (
            {"Exception": "Expected all tensors to be on the same device"},
            "DEVICE_MISMATCH",
        ),
        (
            {"Exception": "mat1 and mat2 must have the same dtype, but got Half and Float"},
            "DTYPE_MISMATCH",
        ),
        (
            {"Exception": "size mismatch for private model parameter"},
            "MODEL_SHAPE_MISMATCH",
        ),
        (
            {"Exception": "operator private_name is not implemented for the MPS device"},
            "DEVICE_UNSUPPORTED",
        ),
        ({"Exception": "TTS produced no audio"}, "NO_AUDIO_GENERATED"),
    ],
)
def test_http400_logs_safe_provider_error_class(
    upstream, tmp_path, caplog, payload, code
):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    upstream.tts_status = [400]
    upstream.error_body = json.dumps(payload).encode()
    service, _, repository = build_service(upstream, tmp_path)
    key = prepare(service)
    service._tts._execute(key)
    assert service.find(*key).status == "FAILED"
    assert repository.state.next_index == 0
    assert f"provider_error_code={code}" in caplog.text
    assert "error_body_state=json" in caplog.text
    assert "private transcript" not in caplog.text
    assert "/private/voice.wav" not in caplog.text
    assert OPTIONS["prompt_text"] not in caplog.text
    failed = next(r for r in caplog.records if "TTS chunk failed" in r.message)
    assert f"http_status=400 provider_error_code={code}" in failed.message
    assert "diagnostic_hint=" in failed.message
    assert len(upstream.tts) == 1
    assert service.find(*key).failureReason == "TTS_HTTP_ERROR"


def test_callback_retry_reuses_event_id(upstream, tmp_path):
    upstream.callback_status = [503, 200]
    service, _, _ = build_service(upstream, tmp_path, callback_attempts=2)
    prepare(service)
    assert len(upstream.callbacks) == 2
    assert upstream.callbacks[0] == upstream.callbacks[1]


@pytest.mark.parametrize("enabled", [False, True])
def test_provider_exception_details_require_opt_in_and_redact_inputs(
    upstream, tmp_path, caplog, enabled
):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    text = "비공개 합성 문장입니다"
    token = "private-auth-token"
    upstream.tts_status = [400]
    upstream.error_body = json.dumps(
        {
            "message": "tts failed",
            "Exception": (
                f"Unexpected tensor rank 7\n{text} {OPTIONS['prompt_text']} "
                f"{OPTIONS['ref_audio_path']} {token} {upstream.url}/tts"
            ),
            "unrelated": "private unrelated value",
        }
    ).encode()
    client = GptSoVitsClient(
        upstream.url + "/tts",
        auth_value=f"Bearer {token}",
        log_error_details=enabled,
    )
    with pytest.raises(TtsError, match="TTS_HTTP_ERROR"):
        client.synthesize(text, OPTIONS, tmp_path / "unused.wav", trace="test")
    records = [
        r.getMessage() for r in caplog.records
        if "TTS provider error details" in r.getMessage()
    ]
    assert len(records) == int(enabled)
    if enabled:
        assert "Unexpected tensor rank 7" in records[0]
        assert "\\n" in records[0]
        assert "\n" not in records[0]
    for private in (
        text, OPTIONS["prompt_text"], OPTIONS["ref_audio_path"], token,
        "private unrelated value",
    ):
        assert private not in caplog.text


def test_error_details_redact_before_truncating_and_escape_variants():
    secret = '비공개 "대본"' * 200
    detail = provider_error_detail(
        {"Exception": f"unexpected rank {secret} {json.dumps(secret)[1:-1]}"},
        (secret,),
    )
    assert detail == "Exception: unexpected rank [REDACTED] [REDACTED]"
    assert len(provider_error_detail({"Exception": "x" * 2000}, ())) == 1000


@pytest.mark.parametrize(
    "body, state", [(b"not json", "non_json"), (b"x" * 8193, "oversized")]
)
def test_error_details_do_not_log_invalid_or_oversized_bodies(body, state):
    response = httpx.Response(400, content=body)
    assert read_provider_error(
        response, time.monotonic(), 10, include_details=True
    ) == ("UNCLASSIFIED", state, None)


def test_error_details_setting_defaults_off_and_reads_environment(monkeypatch):
    monkeypatch.delenv("MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS", raising=False)
    assert not MessageAudioSummarySettings().message_audio_summary_tts_log_error_details
    monkeypatch.setenv("MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS", "true")
    assert MessageAudioSummarySettings().message_audio_summary_tts_log_error_details


def test_file_saved_before_db_failure_is_reused_after_restart(
    upstream, tmp_path, monkeypatch
):
    service, llm, repository = build_service(upstream, tmp_path)
    key = prepare(service)
    original = repository.save_chunk

    def fail_commit(*args):
        raise pymysql.OperationalError("test commit uncertainty")

    monkeypatch.setattr(repository, "save_chunk", fail_commit)
    with pytest.raises(pymysql.OperationalError):
        service._tts._execute(key)
    assert repository.state.next_index == 0
    assert len(upstream.tts) == 1
    repository.owner = None  # expired lease after process restart
    monkeypatch.setattr(repository, "save_chunk", original)
    restarted, _, _ = build_service(
        upstream, tmp_path, executions=service._repository, tts_repository=repository
    )
    restarted._tts._execute(key)
    assert restarted.find(*key).status == "SUCCEEDED"
    assert len(upstream.tts) == 3  # first saved file adopted, not synthesized twice
    assert len(llm.requests) == 1


def test_truncated_wav_and_oversized_response_are_rejected(upstream, tmp_path):
    storage = AudioStorage(tmp_path)
    with pytest.raises(TtsError, match="TTS_INVALID_AUDIO"):
        storage.obtain(
            "audio-" + "a" * 32,
            0,
            "hash",
            "2099-01-01T00:00:00Z",
            lambda p: p.write_bytes(wav_bytes()[:-10]),
        )
    client = GptSoVitsClient(upstream.url + "/tts", max_bytes=16)
    with pytest.raises(TtsError, match="TTS_RESPONSE_TOO_LARGE"):
        client.synthesize("test", OPTIONS, tmp_path / "too-large.wav", trace="test")


def test_retry_exhaustion_preserves_completed_chunks(upstream, tmp_path):
    upstream.tts_status = [200, 503, 503, 503]
    service, _, repository = build_service(upstream, tmp_path)
    key = prepare(service)
    for _ in range(3):
        service._tts._execute(key)
        time.sleep(0.03)
    status = service.find(*key)
    assert status.status == "FAILED"
    assert repository.state.next_index == 1
    assert [c.chunkIndex for c in status.result.audio[0].chunks] == [0]
    assert [r["text"] for r in upstream.tts] == [
        THREE_PARTS["speechParts"][0]["ttsText"],
        *[THREE_PARTS["speechParts"][1]["ttsText"]] * 3,
    ]
    assert upstream.callbacks[-1]["eventType"] == "FAILED"


def test_mariadb_composition_runs_background_tts_once(upstream, tmp_path):
    url, username = (
        os.getenv("TEST_DATASOURCE_URL"),
        os.getenv("TEST_DATASOURCE_USERNAME"),
    )
    if not url or not username:
        pytest.skip("MariaDB integration test datasource is not configured")
    settings = replace(
        Settings(),
        datasource_url=url,
        datasource_username=username,
        datasource_password=os.getenv("TEST_DATASOURCE_PASSWORD", ""),
        message_audio_summary_tts_url=upstream.url + "/tts",
        message_audio_summary_tts_ref_audio_path=OPTIONS["ref_audio_path"],
        message_audio_summary_tts_prompt_text=OPTIONS["prompt_text"],
        message_audio_summary_tts_timeout_seconds=2,
        message_audio_summary_tts_lease_seconds=60,
        message_audio_summary_audio_storage_root=str(tmp_path),
        message_audio_summary_callback_base_url=upstream.url,
        message_audio_summary_callback_timeout_seconds=1,
        message_audio_summary_callback_max_attempts=1,
        message_audio_summary_recovery_poll_interval_seconds=0.01,
    )
    llm = Llm([json.dumps(THREE_PARTS)])
    service = create_message_audio_summary_service(settings=settings, llm_client=llm)
    request = {**PAYLOAD, "execution_id": "tts-background-" + uuid.uuid4().hex}
    key = request["tenant_id"], request["execution_id"]
    service.start()
    try:
        with client_for(service) as client:
            headers = {"X-Tenant-Id": key[0]}
            assert (
                client.post(
                    "/ai/v1/message-audio-summary/generate",
                    headers=headers,
                    json=request,
                ).status_code
                == 202
            )
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = service.find(*key)
                if status.status in {"SUCCEEDED", "FAILED"}:
                    break
                time.sleep(0.02)
            assert status.status == "SUCCEEDED"
            assert (
                client.post(
                    "/ai/v1/message-audio-summary/generate",
                    headers=headers,
                    json=request,
                ).status_code
                == 200
            )
        assert upstream.tts == [
            {**OPTIONS, "text": " ".join(p["ttsText"] for p in THREE_PARTS["speechParts"])}
        ]
        assert len(llm.requests) == 1
    finally:
        service.close()
        connections = MariaDbConnections(url, username, settings.datasource_password)
        with connections.connection() as connection, connection.cursor() as cursor:
            for table in ("audio_chunk", "audio", "speech_part", "execution"):
                cursor.execute(
                    f"DELETE FROM omni_ai_message_audio_summary_{table} WHERE tenant_id=%s AND execution_id=%s",
                    key,
                )
            connection.commit()


@pytest.mark.skipif(
    not os.getenv("MAS_SIMULATION_BASE_URL"), reason="Postman simulation not running"
)
def test_postman_simulation_tts_and_callbacks(tmp_path):
    base = os.environ["MAS_SIMULATION_BASE_URL"].rstrip("/")
    service, _, _ = build_service(SimpleNamespace(url=base + "/orchestrator"), tmp_path)
    service._tts.client = GptSoVitsClient(base + "/sovits/tts", timeout_seconds=2)
    key = prepare(service)
    service._tts._execute(key)
    assert service.find(*key).status == "SUCCEEDED"
    engine = httpx.get(base + "/sovits/state").json()
    orchestrator = httpx.get(base + "/orchestrator/state").json()
    assert [r["text"] for r in engine["tts"]][-3:] == [
        p["ttsText"] for p in THREE_PARTS["speechParts"]
    ]
    assert [r["eventType"] for r in orchestrator["callbacks"]][-5:] == [
        "SCRIPT_READY",
        "PART_READY",
        "PART_READY",
        "PART_READY",
        "COMPLETED",
    ]


@pytest.mark.skipif(
    not os.getenv("MAS_SIMULATION_BASE_URL"), reason="Postman simulation not running"
)
def test_postman_simulation_http400_diagnostics(tmp_path, caplog):
    caplog.set_level("INFO", logger="app.features.message_audio_summary")
    base = os.environ["MAS_SIMULATION_BASE_URL"].rstrip("/")
    assert (
        httpx.post(
            base + "/sovits/scenario", json={"error": "reference-unreadable"}
        ).status_code
        == 200
    )
    service, _, _ = build_service(SimpleNamespace(url=base + "/orchestrator"), tmp_path)
    service._tts.client = GptSoVitsClient(base + "/sovits/tts", timeout_seconds=2)
    key = prepare(service)
    service._tts._execute(key)
    assert service.find(*key).status == "FAILED"
    assert "http_status=400 provider_error_code=FILE_UNREADABLE" in caplog.text
    assert "private-reference.wav" not in caplog.text


def test_mariadb_tts_restart_fencing_and_final_snapshot(upstream, tmp_path):
    url, username = (
        os.getenv("TEST_DATASOURCE_URL"),
        os.getenv("TEST_DATASOURCE_USERNAME"),
    )
    if not url or not username:
        pytest.skip("MariaDB integration test datasource is not configured")
    connections = MariaDbConnections(
        url, username, os.getenv("TEST_DATASOURCE_PASSWORD", "")
    )
    executions = MariaDbExecutionRepository(connections)
    repository = MariaDbTtsRepository(connections)
    service, llm, _ = build_service(
        upstream, tmp_path, executions=executions, tts_repository=repository
    )
    request = MessageAudioSummaryRequest.model_validate(PAYLOAD).model_copy(
        update={"execution_id": "tts-test-" + uuid.uuid4().hex}
    )
    key = prepare(service, request)
    try:
        assert key in repository.recoverable()  # script persisted before audio row
        state = repository.claim(key, "old", 30, OPTIONS, 86400)
        assert state.next_index == 0
        assert repository.claim(key, "other", 30, OPTIONS, 86400) is None
        assert repository.begin_attempt(key, "old", 0, 30) == 1
        part = THREE_PARTS["speechParts"][0]
        chunk, _ = AudioStorage(tmp_path).obtain(
            state.audio_ref,
            0,
            synthesis_fingerprint(part["ttsText"], OPTIONS),
            state.expires_at,
            lambda p: p.write_bytes(wav_bytes()),
        )
        downloads = MariaDbAudioChunkRepository(connections)
        assert downloads.find_chunk(key[0], state.audio_ref, 0) is None
        with connections.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT next_index FROM omni_ai_message_audio_summary_audio
                WHERE tenant_id=%s AND execution_id=%s FOR UPDATE""",
                key,
            )
            # The result transaction can hold this row without blocking generation.
            assert repository.begin_attempt(key, "old", 1, 30) == 1
            connection.rollback()
        later, _ = AudioStorage(tmp_path).obtain(
            state.audio_ref,
            1,
            synthesis_fingerprint(THREE_PARTS["speechParts"][1]["ttsText"], OPTIONS),
            state.expires_at,
            lambda p: p.write_bytes(wav_bytes()),
        )
        assert repository.save_chunk(key, "old", later, 30)
        assert not repository.save_chunk(key, "old", later, 30)
        assert downloads.find_chunk(key[0], state.audio_ref, 1) == later
        assert downloads.find_chunk("other-tenant", state.audio_ref, 1) is None
        with connections.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT next_index FROM omni_ai_message_audio_summary_audio
                WHERE tenant_id=%s AND execution_id=%s""",
                key,
            )
            assert cursor.fetchone()["next_index"] == 0
            cursor.execute(
                """UPDATE omni_ai_message_audio_summary_tts_generation SET lease_until=0
                WHERE tenant_id=%s AND execution_id=%s""",
                key,
            )
            connection.commit()

        assert key in repository.recoverable()
        assert not repository.fail_attempt(key, "old", 1, "stale", None)
        service._tts._execute(key)
        assert service.find(*key).status == "SUCCEEDED"
        assert len(service.find(*key).result.audio[0].chunks) == 3
        assert upstream.tts == [{**OPTIONS, "text": THREE_PARTS["speechParts"][2]["ttsText"]}]
        assert downloads.find_chunk(key[0], state.audio_ref, 0) == chunk
        assert key not in repository.recoverable()
        assert len(llm.requests) == 1
        restored = MariaDbExecutionRepository(connections).find(*key)
        assert restored.status == "SUCCEEDED"
        assert [c.chunkIndex for c in restored.audio.chunks] == [0, 1, 2]
    finally:
        with connections.connection() as connection, connection.cursor() as cursor:
            for table in ("audio_chunk", "audio", "speech_part", "execution"):
                cursor.execute(
                    f"DELETE FROM omni_ai_message_audio_summary_{table} WHERE tenant_id=%s AND execution_id=%s",
                    key,
                )
            connection.commit()
