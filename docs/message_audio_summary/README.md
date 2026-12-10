# Message Audio Summary v2 — script preparation

This increment accepts only DEFAULT (`D`) and stops after durable SpeechParts
preparation. It does not synthesize audio or report SUCCEEDED. SCRIPT_READY is
RUNNING; a later TTS implementation will finish the execution.

## Request

`POST /ai/v1/message-audio-summary/generate`, `X-Tenant-Id: tenant-1`

```json
{
  "execution_id": "execution-1",
  "tenant_id": "tenant-1",
  "task_type": "MESSAGE_AUDIO_SUMMARY",
  "contract_version": 2,
  "input": {
    "request_id": "request-1",
    "type": "MESSAGE",
    "message": {"message_ref": "message-1", "subject": "업무 요청", "body": "오후 3시까지 API 테스트 결과를 회신해 주세요.", "body_format": "TEXT"},
    "voice": {"type": "D"},
    "audio_options": {"language": "ko", "format": "wav"}
  }
}
```

`input.message.message_ref` is required; `input.message_ref` is not accepted.
The same value is returned as `result.messageRef` in status and callbacks.

New/active executions return 202, terminal replay returns 200. Identical retries
reuse the execution; a changed immutable request returns 409. Header/body tenant
mismatch returns 403. Validation returns 400. Storage unavailability returns 503.
Errors use `application/problem+json` with matching HTTP/body status.

## Status and callbacks

`GET /ai/v1/message-audio-summary/executions/{executionId}` requires X-Tenant-Id.
Unknown execution within that tenant returns 404. Status is camelCase:

```json
{
  "executionId": "execution-1",
  "taskType": "MESSAGE_AUDIO_SUMMARY",
  "contractVersion": 2,
  "status": "RUNNING",
  "result": {"messageRef": "message-1", "uiParts": [{"chunkIndex": 0, "uiText": "오후 3시까지 API 테스트 결과를 회신해 주세요."}]}
}
```

Before preparation, `result` is omitted. Exhausted preparation errors return
FAILED with a safe failureReason. No ttsText, internal retry/lease data or original
body appears in either status or callbacks. SpeechParts are immutable individual
rows, with both uiText and ttsText retained internally.

After commit, SCRIPT_READY (or final FAILED) is posted to the configured
Orchestrator base URL + `/api/v1/message-audio-summaries/execution-results`, with
X-Tenant-Id and the status envelope plus eventId, tenantId, eventType. Retries in
one send use the same eventId. No callback outbox or persistent resend worker.
Callback loss is recovered through status, never by regenerating SpeechParts.

## Configuration

Uses existing DATASOURCE_URL / DATASOURCE_USERNAME / DATASOURCE_PASSWORD.
Apply `deployment/mariadb/message_audio_summary.sql` before deployment if the
application account does not have CREATE TABLE privilege.
Omni owns `omni_ai_message_audio_summary_execution` and
`omni_ai_message_audio_summary_speech_part`. These names are intentionally distinct
from Orchestrator's `message_audio_summary_execution` when sharing a database.
Do not alter Orchestrator's execution table to match Omni's schema. Upgrading from
the earlier unprefixed Omni tables does not automatically migrate existing rows;
retain them until any required recovery or data migration has been completed.

| Environment variable | Default |
| --- | --- |
| MESSAGE_AUDIO_SUMMARY_LLM_PROVIDER / MESSAGE_AUDIO_SUMMARY_LLM_MODEL | inherit common LLM settings |
| MESSAGE_AUDIO_SUMMARY_LLM_TIMEOUT_SECONDS | 120 |
| MESSAGE_AUDIO_SUMMARY_EXECUTION_LEASE_SECONDS | 180 |
| MESSAGE_AUDIO_SUMMARY_RECOVERY_POLL_INTERVAL_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_MAX_ATTEMPTS | 3 |
| MESSAGE_AUDIO_SUMMARY_RETRY_INITIAL_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_BASE_URL | empty (disabled) |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_TIMEOUT_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_MAX_ATTEMPTS | 3 |

Lease must exceed LLM timeout. Single process, single script worker. PENDING
retries use bounded exponential backoff; expired claims are reclaimed. After a
script commit the LLM is never called again, including after restart. File paths,
TTS, retention/deletion and Client delivery are outside this increment.

## Verification

Run the script/API/lifecycle and shared contract tests:

```sh
python -m pytest app/tests/message_audio_summary app/tests/test_bootstrap.py app/tests/test_config.py app/tests/ai_task -q
```

Local verification: 23 passed, 2 skipped (real MariaDB datasource not configured).
The LLM and callback transport are test doubles; this does not verify live model
quality, real MariaDB transactions or Orchestrator interoperability.

Regression run (dummy provider keys, no real LLM calls): 81 passed, 18 skipped,
2 deselected. The two existing news batching tests contain rate-limit waits;
they passed in an earlier regression run. Ruff checks passed for new Python files.
