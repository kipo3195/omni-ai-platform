"""Verify the HTTP contract against real, atomically published WAV files."""

import io
import wave
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from types import SimpleNamespace

import pymysql
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.features.message_audio_summary.audio_storage import AudioStorage
from app.features.message_audio_summary.download import (
    AudioChunkDownloadService,
    MariaDbAudioChunkRepository,
    create_audio_chunk_download_router,
)

AUDIO_REF = "audio-" + "a" * 32
URL = f"/ai/v1/message-audio-summary/audio/{AUDIO_REF}/chunks/0"
HEADERS = {"X-Tenant-Id": "tenant-1"}


@pytest.fixture
def setup(tmp_path):
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 1600)
    body = data.getvalue()
    storage = AudioStorage(tmp_path / "storage")
    chunk, _ = storage.obtain(
        AUDIO_REF,
        0,
        "fingerprint",
        (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        lambda path: path.write_bytes(body),
    )
    records = {("tenant-1", AUDIO_REF, 0): chunk}
    repository = SimpleNamespace(find_chunk=lambda *key: records.get(key))
    service = AudioChunkDownloadService(repository, storage)
    return SimpleNamespace(
        body=body,
        storage=storage,
        chunk=chunk,
        records=records,
        service=service,
        repository=repository,
    )


def client_for(setup, **auth):
    app = FastAPI()
    app.include_router(
        create_audio_chunk_download_router(setup.service, **auth), prefix="/ai/v1"
    )
    return TestClient(app)


def assert_problem(response, status):
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["status"] == status
    assert response.json()["type"] == "about:blank"
    assert response.json()["title"] == HTTPStatus(status).phrase
    assert "private" not in response.text


def test_download_committed_chunk_without_waiting_for_execution_completion(setup):
    with client_for(setup) as client:
        response = client.get(URL, headers=HEADERS)
    assert response.status_code == 200
    assert response.content == setup.body
    assert response.headers["content-type"] == "audio/wav"
    assert int(response.headers["content-length"]) == setup.chunk.sizeBytes
    assert response.headers["cache-control"] == "no-store"
    assert b"fingerprint" not in response.content


def test_range_still_returns_complete_file(setup):
    with client_for(setup) as client:
        response = client.get(URL, headers={**HEADERS, "Range": "bytes=0-10"})
    assert response.status_code == 200
    assert response.content == setup.body


@pytest.mark.parametrize(
    "headers,url",
    [
        ({"X-Tenant-Id": "other"}, URL),
        (HEADERS, URL[:-1] + "1"),
    ],
)
def test_tenant_isolation_and_uncommitted_chunk(setup, headers, url):
    with client_for(setup) as client:
        assert_problem(client.get(url, headers=headers), 404)


@pytest.mark.parametrize(
    "headers,url",
    [
        ({}, URL),
        ({"X-Tenant-Id": " "}, URL),
        ({"X-Tenant-Id": " tenant-1"}, URL),
        (HEADERS, URL[:-1] + "-1"),
        (HEADERS, URL[:-1] + "invalid"),
        (HEADERS, URL.replace(AUDIO_REF, "invalid")),
    ],
)
def test_request_validation(setup, headers, url):
    with client_for(setup) as client:
        assert_problem(client.get(url, headers=headers), 400)


def test_authentication_custom_header_and_no_database_access_on_failure(setup):
    def unexpected(*args):
        pytest.fail("unauthenticated request accessed DB")

    original = setup.repository.find_chunk
    setup.repository.find_chunk = unexpected
    with client_for(setup, auth_header="X-Service-Key", auth_value="secret") as client:
        for key in (None, "wrong"):
            headers = dict(HEADERS)
            if key:
                headers["X-Service-Key"] = key
            assert_problem(client.get(URL, headers=headers), 403)
        setup.repository.find_chunk = original
        assert (
            client.get(URL, headers={**HEADERS, "X-Service-Key": "secret"}).content
            == setup.body
        )


@pytest.mark.parametrize(
    "expiry,status",
    [
        ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), 410),
        ("invalid", 503),
        ("2030-01-01T00:00:00", 503),
    ],
)
def test_expiry(setup, expiry, status):
    setup.records[("tenant-1", AUDIO_REF, 0)] = setup.chunk.model_copy(
        update={"expiresAt": expiry}
    )
    with client_for(setup) as client:
        assert_problem(client.get(URL, headers=HEADERS), status)


@pytest.mark.parametrize(
    "failure", ["missing", "truncated", "symlink", "reference", "database", "metadata"]
)
def test_unavailable_storage_does_not_expose_internal_details(setup, tmp_path, failure):
    path = setup.storage.download_path(AUDIO_REF, 0, setup.chunk.sizeBytes)
    if failure == "missing":
        path.unlink()
    elif failure == "truncated":
        path.write_bytes(b"bad")
    elif failure == "symlink":
        outside = tmp_path / "private.wav"
        outside.write_bytes(setup.body)
        path.unlink()
        path.symlink_to(outside)
    elif failure == "reference":
        setup.records[("tenant-1", AUDIO_REF, 0)] = setup.chunk.model_copy(
            update={"chunkRef": "../../private.wav"}
        )
    elif failure == "database":

        def fail(*args):
            raise pymysql.OperationalError("private database detail")

        setup.repository.find_chunk = fail
    else:

        def fail(*args):
            from app.features.message_audio_summary.schemas import AudioChunk

            return AudioChunk.model_validate_json("private invalid payload")

        setup.repository.find_chunk = fail
    with client_for(setup) as client:
        assert_problem(client.get(URL, headers=HEADERS), 503)


def test_repository_uses_tenant_scoped_join_and_closes_connection(setup):
    from contextlib import contextmanager

    calls = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params):
            assert "c.tenant_id=a.tenant_id" in sql
            assert "c.execution_id=a.execution_id" in sql
            assert "a.tenant_id=%s AND a.audio_ref=%s AND c.chunk_index=%s" in sql
            calls.append(params)

        def fetchone(self):
            return {"chunk_payload": setup.chunk.model_dump_json()}

    @contextmanager
    def connection():
        yield SimpleNamespace(cursor=Cursor)
        calls.append("closed")

    repo = MariaDbAudioChunkRepository(SimpleNamespace(connection=connection))
    assert repo.find_chunk("tenant-1", AUDIO_REF, 0) == setup.chunk
    assert calls == [("tenant-1", AUDIO_REF, 0), "closed"]
