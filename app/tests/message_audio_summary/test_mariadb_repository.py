"""Optional integration checks against a real MariaDB test datasource."""

import os
import uuid

import pytest

from app.features.message_audio_summary.repository import (
    ExecutionConflictError,
    MariaDbExecutionRepository,
)
from app.features.message_audio_summary.schemas import (
    MessageAudioSummaryRequest,
    SpeechParts,
)
from app.shared.mariadb import MariaDbConnections
from app.tests.message_audio_summary.test_script_preparation import PARTS, PAYLOAD


def test_mariadb_immutable_parts_claim_fencing_and_restart():
    url = os.getenv("TEST_DATASOURCE_URL")
    username = os.getenv("TEST_DATASOURCE_USERNAME")
    if not url or not username:
        pytest.skip("MariaDB integration test datasource is not configured")
    connections = MariaDbConnections(
        url, username, os.getenv("TEST_DATASOURCE_PASSWORD", "")
    )
    repository = MariaDbExecutionRepository(connections)
    request = MessageAudioSummaryRequest.model_validate(PAYLOAD).model_copy(
        update={"execution_id": "mas-test-" + uuid.uuid4().hex}
    )
    key = request.tenant_id, request.execution_id
    try:
        assert repository.accept(request).status == "ACCEPTED"
        assert repository.accept(request).attempt_count == 0
        changed = request.model_copy(
            update={
                "input": request.input.model_copy(
                    update={
                        "message": request.input.message.model_copy(
                            update={"message_ref": "different"}
                        )
                    }
                )
            }
        )
        with pytest.raises(ExecutionConflictError):
            repository.accept(changed)
        assert repository.find("other-tenant", key[1]) is None
        assert repository.claim(*key, "owner-1", 180, 3).attempt_count == 1
        assert repository.claim(*key, "owner-2", 180, 3) is None
        parts = SpeechParts.model_validate(PARTS)
        assert not repository.save_parts(*key, "stale-owner", parts)
        # Simulate an expired process, then reclaim with a new fencing owner.
        with connections.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                "UPDATE omni_ai_message_audio_summary_execution SET lease_until = 0 WHERE tenant_id = %s AND execution_id = %s",
                key,
            )
            connection.commit()
        assert key in repository.recoverable()
        assert repository.claim(*key, "owner-2", 180, 3).attempt_count == 2
        assert not repository.save_parts(*key, "owner-1", parts)
        assert repository.save_parts(*key, "owner-2", parts)
        restored = MariaDbExecutionRepository(connections)
        record = restored.find(*key)
        assert record.status == "RUNNING"
        assert record.parts == tuple(parts.speechParts)
        assert key not in restored.recoverable()
        assert restored.claim(*key, "owner-3", 180, 3) is None
    finally:
        with connections.connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM omni_ai_message_audio_summary_speech_part WHERE tenant_id = %s AND execution_id = %s",
                key,
            )
            cursor.execute(
                "DELETE FROM omni_ai_message_audio_summary_execution WHERE tenant_id = %s AND execution_id = %s",
                key,
            )
            connection.commit()
