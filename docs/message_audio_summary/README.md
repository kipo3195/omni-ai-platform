# 쪽지 음성 요약 v2 — 스크립트 준비 및 TTS 처리

기본 음성 DEFAULT(`D`)를 지원합니다. TTS Worker는 저장된 `ttsText`를 설정한 GPT-SoVITS 또는 Qwen API에 전송합니다.
WAV가 저장되면 Scheduler가 다음 청크를 배정하고, Result Worker가 독립적으로 청크를 DB에 반영합니다.
Result Worker가 커밋을 마치면 `PART_READY`를 별도 콜백 워커에 넘깁니다.
모든 청크를 저장하면 `SUCCEEDED`를 커밋하고 `COMPLETED`를 전달합니다.
`MESSAGE_AUDIO_SUMMARY_TTS_URL`이 없으면 기존 스크립트 준비까지만 처리하며,
`SCRIPT_READY` 시점의 실행 상태는 `RUNNING`으로 유지됩니다.
맥의 서비스·모델·참조 파일·역방향 터널은 별도로 관리합니다.

## 처리 흐름

```text
LLM → SpeechParts 커밋 → SCRIPT_READY 콜백 요청
→ READY 이벤트 → Scheduler가 실행을 활성화 (기본 3개)
→ TTS Worker가 실행 소유권을 확보할 때 전체 Part와 저장된 nextIndex를 한 번 읽음
→ parts[nextIndex].ttsText → POST TTS_URL → WAV 데이터 수신
→ WAV 완전성 검증 → Omni에 파일과 복구용 메타데이터를 원자적으로 확정
├─ CHUNK_GENERATED → 다음 청크를 FIFO 큐 끝에 배정하거나 활성 슬롯 반환
└─ Result Queue → 청크 DB 반영 → PART_READY 콜백 요청
                 → 모든 청크 DB 반영 완료 → SUCCEEDED → COMPLETED 콜백 요청
```

동일 실행에서는 한 번에 한 청크를 생성합니다. 활성 슬롯은 마지막 WAV 생성 시 반환합니다.
결과는 각자의 `chunkIndex`에 저장하며, `nextIndex`는 0번부터 이어지는 연속 저장 구간의 다음 번호입니다.
예를 들어 1번이 먼저 저장돼도 `nextIndex`는 0이고, 0번까지 저장되면 2가 됩니다.
생성 소유권과 청크별 시도 횟수는 별도 DB 행에서 관리하므로 결과 저장 트랜잭션의 행 잠금이 다음 청크 합성을 막지 않습니다.
활성 실행 수와 TTS Worker 수는 프로세스 단위입니다. 현재 배포는 프로세스·복제본 1개를 전제로 합니다.
Result Queue가 가득 차면 결과 슬롯이 생길 때까지 생성 워커가 기다립니다.
재시도 가능한 오류가 발생하면 현재 인덱스를 유지한 채 소유권을 해제합니다.
복구 처리가 재시도 시각에 맞춰 다시 enqueue하며, 그동안 다른 실행을 처리할 수 있습니다.

## 요청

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

`input.message.message_ref`는 필수이며, `input.message_ref`는 허용하지 않습니다.
같은 값을 상태 조회와 callback의 `result.messageRef`로 반환합니다.

신규 실행 또는 진행 중인 실행의 접수는 202, 이미 종료된 실행의 재접수는 200을 반환합니다.
동일한 요청을 재시도하면 기존 실행을 재사용하고, 같은 실행 식별자로 변경된 요청을 보내면
409를 반환합니다. 헤더와 본문의 tenant가 다르면 403, 입력 검증 실패는 400,
저장소를 사용할 수 없으면 503을 반환합니다.
오류 응답은 `application/problem+json` 형식이며 HTTP 상태 코드와 본문의 상태 코드가 일치합니다.

## 상태 조회 및 callback

`GET /ai/v1/message-audio-summary/executions/{executionId}` 요청에는 `X-Tenant-Id`가 필요합니다.
해당 tenant에 실행이 없으면 404를 반환합니다. 상태 응답 필드명은 camelCase를 사용합니다.

```json
{
  "executionId": "execution-1",
  "taskType": "MESSAGE_AUDIO_SUMMARY",
  "contractVersion": 2,
  "status": "RUNNING",
  "result": {"messageRef": "message-1", "uiParts": [{"chunkIndex": 0, "uiText": "오후 3시까지 API 테스트 결과를 회신해 주세요."}]}
}
```

스크립트 준비 전에는 `result`를 생략합니다. 준비 단계에서 재시도를 소진하면
민감한 내용을 포함하지 않는 `failureReason`과 함께 `FAILED`를 반환합니다.
상태 조회와 callback에는 `ttsText`·내부 재시도 및 lease 정보·원문 본문을 포함하지 않습니다.
SpeechParts는 변경 불가능한 개별 행으로 저장하며, 내부적으로 `uiText`와 `ttsText`를 모두 보존합니다.

커밋 후 설정된 Orchestrator 기본 URL에 `/api/v1/message-audio-summaries/execution-results`를
붙인 주소로 `SCRIPT_READY` 또는 최종 `FAILED`를 POST합니다.
`X-Tenant-Id` 헤더와 상태 응답 구조에 `eventId`·`tenantId`·`eventType`을 추가해 전송합니다.
한 이벤트를 전송하는 동안의 재시도는 같은 `eventId`를 사용합니다.
callback Outbox나 영속 재전송 Worker는 두지 않습니다.
callback 유실은 상태 조회로 복구하며, 이를 위해 SpeechParts를 다시 생성하지 않습니다.

TTS를 처리하면 누적 상태 조회와 최종 callback에 `result.audio[]`가 추가됩니다.

```json
{
  "executionId": "execution-1",
  "taskType": "MESSAGE_AUDIO_SUMMARY",
  "contractVersion": 2,
  "status": "SUCCEEDED",
  "result": {
    "messageRef": "message-1",
    "uiParts": [{"chunkIndex": 0, "uiText": "결과를 회신해 주세요."}],
    "audio": [{
      "requestedVoiceType": "D", "voiceType": "D",
      "audioRef": "audio-0123456789abcdef0123456789abcdef",
      "status": "SUCCEEDED",
      "chunks": [{
        "chunkIndex": 0,
        "chunkRef": "audio-0123456789abcdef0123456789abcdef/000000/audio.wav",
        "format": "wav", "durationMs": 1200, "sizeBytes": 38444,
        "expiresAt": "2099-01-01T00:00:00Z"
      }]
    }]
  }
}
```

`PART_READY`는 같은 응답 구조에 `eventId`·`tenantId`·`eventType`을 추가하고,
상태는 `RUNNING`으로 전송합니다. `audio[0].chunks`에는 새로 저장한 청크만 포함하며
`uiParts`는 생략합니다. `COMPLETED`는 전체 `uiParts`와 청크 목록의 스냅샷을 포함하고,
실행과 음성 결과의 상태를 모두 `SUCCEEDED`로 전송합니다.
`FAILED`도 이미 완료한 청크를 보존하며, 민감한 내용을 제외한 실행·음성 유형별 실패 사유를 포함합니다.
Orchestrator용 내부 다운로드 endpoint를 제공합니다. `chunkRef`는 설정된 Omni 저장소 루트를 기준으로 한
상대 경로이며, 맥의 파일 경로나 공개 URL이 아닙니다.

## 청크 다운로드

`GET /ai/v1/message-audio-summary/audio/{audioRef}/chunks/{chunkIndex}`

Orchestrator가 `X-Tenant-Id`와 설정된 서비스 인증 헤더를 보내면, 해당 tenant에 속한
커밋된 WAV 청크 하나를 반환합니다. `chunkIndex`는 0부터 시작하는 정수입니다.
전체 실행이 `RUNNING`이어도 커밋된 청크는 다운로드할 수 있습니다.
준비 여부 polling과 사용자별 쪽지 접근 권한 확인은 Orchestrator가 담당합니다.
Omni의 GET은 합성을 시작하거나 청크 준비를 기다리지 않습니다.

성공 응답은 `200`, `Content-Type: audio/wav`, 실제 파일 크기의 `Content-Length`,
`Cache-Control: no-store`와 WAV 원본 바이너리입니다. Range 헤더가 있어도 전체 청크를
200으로 반환하며, JSON·Base64·multipart·redirect를 사용하지 않습니다.

| 상황 | HTTP 상태 |
| --- | --- |
| 식별자 또는 tenant 헤더가 잘못됨/누락됨 | 400 |
| 설정된 서비스 API key 불일치/누락 | 403 |
| tenant에 속한 audio 또는 커밋된 청크 없음 | 404 |
| 청크 expiresAt 만료 | 410 |
| DB 조회 실패, 메타데이터 손상, 파일 누락 또는 크기 불일치 | 503 |

오류는 `application/problem+json`으로 반환합니다. 저장소 경로와 DB 오류 상세는 노출하지 않습니다.
파일이 존재해도 청크 DB 커밋 전에는 제공하지 않으며, 파일 경로는 검증한 audioRef와
chunkIndex로 계산합니다. manifest와 저장소 루트 밖을 가리키는 파일은 제공하지 않습니다.

서비스 인증 설정은 다음 두 환경변수를 사용합니다.

- `MESSAGE_AUDIO_SUMMARY_DOWNLOAD_AUTH_HEADER`: 기본값 `X-API-Key`.
- `MESSAGE_AUDIO_SUMMARY_DOWNLOAD_AUTH_VALUE`: 기본값 빈 값. 빈 값이면 endpoint 자체의
  API key 검증을 생략합니다. 운영에서는 Orchestrator의 `service-api-keys.ai` 설정과 맞추거나,
  인증을 수행하는 내부 프록시 뒤에서만 접근하도록 배포합니다.

TTS Worker와 다운로드 API는 동일한 `MESSAGE_AUDIO_SUMMARY_AUDIO_STORAGE_ROOT`를 사용해야 합니다.
TTS가 비활성화되어 있어도 기존 파일 다운로드는 가능합니다. 복제본을 늘리면 모든 API 인스턴스가
동일한 파일을 읽을 수 있는 공유 저장소가 필요합니다. 만료된 파일은 디스크에 남아 있어도 반환하지 않습니다.

## 설정

기존 `DATASOURCE_URL`·`DATASOURCE_USERNAME`·`DATASOURCE_PASSWORD`를 사용합니다.
애플리케이션 계정에 `CREATE TABLE` 권한이 없으면 배포 전에
`deployment/mariadb/message_audio_summary.sql`을 적용해야 합니다.
Omni는 기존 `omni_ai_message_audio_summary_execution`·`omni_ai_message_audio_summary_speech_part`와
`omni_ai_message_audio_summary_audio`·`omni_ai_message_audio_summary_audio_chunk`·
`omni_ai_message_audio_summary_tts_generation` 테이블을 관리합니다.
업데이트된 DDL을 적용하면 신규 테이블이 추가되며, 기존 스크립트는 LLM을 다시 호출하지 않고 복구합니다.
같은 DB를 사용하더라도 Orchestrator의 `message_audio_summary_execution`과 구분되도록 이름을 정했습니다.
Orchestrator의 실행 테이블을 Omni 스키마에 맞춰 변경하면 안 됩니다.
이전의 접두사 없는 Omni 테이블에서 기존 행을 자동으로 이관하지 않으므로,
필요한 복구나 데이터 이관이 끝날 때까지 해당 테이블을 보존해야 합니다.

| 환경변수 | 기본값 및 설명 |
| --- | --- |
| MESSAGE_AUDIO_SUMMARY_LLM_PROVIDER / MESSAGE_AUDIO_SUMMARY_LLM_MODEL | 공통 LLM 설정 상속 |
| MESSAGE_AUDIO_SUMMARY_LLM_TIMEOUT_SECONDS | 120 |
| MESSAGE_AUDIO_SUMMARY_EXECUTION_LEASE_SECONDS | 180 |
| MESSAGE_AUDIO_SUMMARY_RECOVERY_POLL_INTERVAL_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_MAX_ATTEMPTS | 3 |
| MESSAGE_AUDIO_SUMMARY_RETRY_INITIAL_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_BASE_URL | 빈 값이면 callback 비활성화 |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_TIMEOUT_SECONDS | 5 |
| MESSAGE_AUDIO_SUMMARY_CALLBACK_MAX_ATTEMPTS | 3 |
| MESSAGE_AUDIO_SUMMARY_TTS_URL | 기본값은 빈 값. 활성화하려면 `/tts`를 포함한 전체 터널 URL 지정 |
| MESSAGE_AUDIO_SUMMARY_TTS_PROVIDER | `GPTSOVITS` 또는 `QWEN`. 기본값은 `GPTSOVITS` |
| MESSAGE_AUDIO_SUMMARY_TTS_MAX_ACTIVE_EXECUTIONS | 3 |
| MESSAGE_AUDIO_SUMMARY_TTS_WORKER_COUNT | 2. 실제 동시 TTS 요청 상한 |
| MESSAGE_AUDIO_SUMMARY_TTS_MAX_CHUNK_CHARS | 100. 신규 LLM 결과의 `ttsText` 길이 상한. 초과 결과는 기존 LLM 재시도 정책 적용 |
| MESSAGE_AUDIO_SUMMARY_TTS_MAX_CHUNKS | 5. 신규 LLM 결과의 실행당 최대 청크 수 |
| MESSAGE_AUDIO_SUMMARY_TTS_AUTH_HEADER | Authorization |
| MESSAGE_AUDIO_SUMMARY_TTS_AUTH_VALUE | 기본값은 빈 값. 인증이 필요하면 `Bearer ...` 등 지정 |
| MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS | false. true이면 오류 응답의 진단 필드를 마스킹 후 최대 1000자로 기록. 진단 후 비활성화 |
| MESSAGE_AUDIO_SUMMARY_TTS_REF_AUDIO_PATH | GPT-SoVITS에 필수. TTS 서버에서 읽을 수 있는 참조 음성 경로 |
| MESSAGE_AUDIO_SUMMARY_TTS_PROMPT_TEXT | GPT-SoVITS에 필수. 참조 음성에 실제 녹음된 대본 |
| MESSAGE_AUDIO_SUMMARY_TTS_PROMPT_LANGUAGE | ko |
| MESSAGE_AUDIO_SUMMARY_TTS_TIMEOUT_SECONDS | 300 |
| MESSAGE_AUDIO_SUMMARY_TTS_LEASE_SECONDS | 900 |
| MESSAGE_AUDIO_SUMMARY_TTS_MAX_ATTEMPTS | 청크별 3회 |
| MESSAGE_AUDIO_SUMMARY_TTS_MAX_RESPONSE_BYTES | 67108864 (64 MiB) |
| MESSAGE_AUDIO_SUMMARY_AUDIO_STORAGE_ROOT | ./data/message-audio-summary |
| MESSAGE_AUDIO_SUMMARY_AUDIO_RETENTION_SECONDS | 86400초. 메타데이터 유효기간이며 파일을 자동 삭제하지 않음 |

LLM이 짧게 나눈 인접 청크는 저장 전에 `uiText`와 `ttsText`를 함께 묶습니다. 합친 `ttsText`는 설정 길이 안에 유지하고, 저장할 청크의 `chunkIndex`는 0부터 다시 부여합니다.
LLM은 [음성 요약 프롬프트](../../app/features/message_audio_summary/speech_parts_prompt.md)에 따라 핵심 정보와 맥락을 먼저 선별하고, 발화 표기를 기준으로 전체 분량을 계획합니다. 기본 설정에서는 100자, 200자, 300자 같은 청크 단위에 가깝게 작성합니다.

[TTS 설정 예시](tts.env.example)를 참고하세요. 컨테이너에서는
`MESSAGE_AUDIO_SUMMARY_AUDIO_STORAGE_ROOT`에 영속 볼륨을 연결해야 합니다.
WAV는 `<root>/<audioRef>/<0으로 자릿수를 채운 chunkIndex>/audio.wav` 경로에 저장합니다.
같은 디렉터리의 내부 메타데이터 파일(manifest)에는 입력 지문·SHA-256·청크 메타데이터를 저장합니다.
DB 커밋 성공 여부가 불확실한 경우에도 저장이 완전히 확정된 파일 묶음만 재사용합니다.
manifest는 Client에 노출하면 안 됩니다.

GPT-SoVITS 요청은 [api_v2.py 규격](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py)을 따릅니다.
`text`·`text_lang=ko`·`ref_audio_path`·`prompt_text`·`prompt_lang`과
`text_split_method=cut0`·`batch_size=1`·`media_type=wav`·`streaming_mode=false`·`parallel_infer=false`를 전달합니다.
참조 음성 옵션은 `audioRef`별로 스냅샷을 저장합니다. 환경변수를 변경해도 기존 결과를 복구할 때는
저장된 옵션을 사용하며, 새 음성 결과부터 변경한 옵션을 적용합니다.
Qwen은 `/tts`에 `text`만 POST하며 서버의 `runtime.env` 기본 음성·언어를 사용합니다. 기본 서버 포트는 9884입니다.
진행 중인 오디오 실행은 최초 Provider 설정으로만 재개되므로 Provider 전환은 기존 실행을 완료한 뒤 적용합니다.

LLM lease는 LLM timeout보다 길어야 합니다. TTS lease는 TTS timeout의 두 배와 저장 여유 시간을 합한 값보다 길어야 합니다.
HTTP 읽기 timeout은 데이터 수신이 없는 시간을 기준으로 적용하고,
데이터를 받는 동안 전체 경과 시간도 추가로 확인합니다.
참조 음성·모델 선택과 CPU 설정은 맥에서 관리합니다.

HTTP 429·503 및 파일시스템 오류는 기존 재시도 초기 간격을 사용해 제한된 횟수만큼 재시도합니다.
잘못된 WAV·응답 크기 초과·그 외 HTTP 오류·결과가 불확실한 통신 오류 및 timeout은
실행을 종료하며, 뒤 청크는 실행하지 않습니다. 터널 timeout·502·504가 발생해도
맥에서는 추론이 계속될 수 있으므로 무조건 재시도하지 않습니다.
새 실행을 요청하기 전에 맥의 상태를 확인해야 합니다.
프로세스가 강제로 중단되면 저장하지 못한 청크의 원격 연산이 반복될 수 있습니다.
이 API에는 원격 작업 상태 조회나 멱등성 보장 계약이 없기 때문입니다.
로컬에 저장이 완료된 파일은 재사용합니다.

복구 처리는 스크립트만 저장되고 음성 행이 아직 없는 실행과,
음성 처리 소유권이 만료되었거나 처리가 미완료인 실행을 찾습니다.
저장된 `nextIndex` 이후부터 이어서 처리합니다. 먼저 커밋된 청크는 건너뛰고 WAV만 저장된 청크는 manifest를 검증해 DB에 반영합니다.
따라서 큐 이벤트를 잃거나 DB 커밋 전에 재시작해도 파일이 확정된 청크를 다시 합성할 필요가 없습니다.
callback 실패로 진행 상태를 되돌리거나 합성을 다시 시작하지 않으며,
누락된 결과는 상태 조회 GET을 기준으로 복구합니다.
별도 콜백 워커가 메모리 큐에서 이벤트를 가져와 제한된 횟수만큼 전송을 시도합니다.
Orchestrator는 큐 포화나 재시작으로 전달되지 않은 이벤트도 상태 조회 polling으로 복구합니다.
S/A 음성·정리 스케줄링·Client 직접 전달은 이번 구현 범위에 포함하지 않습니다.

## 로그

`TTS timing`은 새로 합성하고 검증한 WAV마다 기록합니다. `request_rtf`는 Omni의 HTTP 요청 소요 시간을 WAV 길이로 나눈 값입니다.
Qwen은 응답 헤더의 `provider_audio_seconds`, `provider_token_seconds`, `provider_decode_seconds`, `provider_encode_seconds`,
`provider_total_seconds`, `provider_queue_seconds`, `provider_rtf`도 기록합니다. 동시성 조정 시 `worker_count`별 `provider_rtf`와 `provider_queue_seconds` 추이를 비교합니다.

`execution_id`로 조회한 뒤 `audio_ref`·`chunk_index`로 범위를 좁힐 수 있습니다.
INFO 로그 예시는 다음과 같습니다.

```text
TTS execution claimed ... next_index=0 part_count=3
TTS request started ... chunk_index=0 attempt=1 text_chars=...
TTS response headers ... http_status=200 content_type='audio/wav'
TTS response received ... size_bytes=... elapsed_ms=...
TTS file ready ... chunk_ref=... size_bytes=... duration_ms=... reused=False
TTS chunk committed ... next_index=1
Callback prepared ... event_id=... event_type=PART_READY chunk_index=0
Callback response ... event_type=PART_READY attempt=1 http_status=200 elapsed_ms=...
Callback acknowledged ... event_type=PART_READY applied=True
TTS execution completed ... chunk_count=3
```

실패 시 민감한 내용을 제외한 사유·재시도 대기 시간 또는 오류 유형을 기록합니다.
callback을 전달하지 못하면 `recovery=status`를 기록합니다.
기본 설정에서는 쪽지 원문·`uiText`·`ttsText`·참조 음성 대본·인증값·외부 API 오류 본문·WAV 내용은 기록하지 않습니다.

HTTP 오류가 발생하면 adapter는 응답 본문을 최대 8 KiB까지 읽고,
민감한 내용을 제외한 `provider_error_code`를 기록합니다.
예를 들어 `MISSING_REFERENCE_AUDIO`·`UNSUPPORTED_TEXT_LANGUAGE`·`UNSUPPORTED_REFERENCE_LANGUAGE`·
`FILE_UNREADABLE`·`REFERENCE_DURATION_INVALID` 등으로 구분합니다.
알 수 없는 오류·JSON이 아닌 본문·크기를 초과한 본문은 `UNCLASSIFIED`로 표시하며,
외부 API가 반환한 원문은 출력하지 않습니다.
추론 예외는 `DEVICE_MEMORY_EXHAUSTED`·`DEVICE_MISMATCH`·`DTYPE_MISMATCH`·
`MODEL_SHAPE_MISMATCH`·`DEVICE_UNSUPPORTED`·`NO_AUDIO_GENERATED`로도 분류합니다.
`TTS chunk failed` 로그에도 `http_status`·`provider_error_code`·`error_body_state`와
고정된 점검 안내인 `diagnostic_hint`를 함께 기록하므로, adapter 로그를 찾지 않아도
청크 실패 로그에서 원인 분류를 확인할 수 있습니다. 분류는 알려진 오류 문구를 기준으로 하며,
`UNCLASSIFIED`이면 아래 진단 옵션으로 응답의 예외 필드를 확인할 수 있습니다.
요청 로그에는 참조 경로의 설정 여부와 참조 대본의 길이만 기록하고 실제 내용은 기록하지 않습니다.

분류되지 않은 오류를 Omni AI에서 진단하려면
`MESSAGE_AUDIO_SUMMARY_TTS_LOG_ERROR_DETAILS=true`로 설정하고 재시작한 뒤 새 실행을 요청합니다.
`TTS provider error details ... provider_error_detail='...'` 로그에서
JSON의 `message`·`Exception`·`detail` 문자열을 확인할 수 있습니다.
알려진 합성 텍스트·참조 대본·참조 경로·인증값·endpoint URL과 이 값들의 JSON 이스케이프 표현을
`[REDACTED]`로 치환한 뒤 최대 1000자만 출력합니다. 줄바꿈 등은 이스케이프해 한 줄로 기록합니다.
이 마스킹은 알 수 없는 민감 정보나 서버가 변형해서 반환한 입력까지 보장하지 않습니다.
이 옵션은 일시적인 진단용이며, 진단 후 false로 되돌려 재시작해야 합니다.
JSON이 아니거나 8 KiB를 초과하는 오류 본문은 진단 옵션을 켜도 출력하지 않습니다.

GPT-SoVITS를 Docker에서 실행하면 `MESSAGE_AUDIO_SUMMARY_TTS_REF_AUDIO_PATH`에는
맥 호스트 경로가 아니라 컨테이너 안에서 접근 가능한 경로를 지정해야 합니다.
예를 들어 호스트의 참조 음성 폴더를 `/reference`에 마운트했다면 `/reference/<file>.wav`를 사용합니다.
이미 `FAILED`인 실행은 종료 상태를 유지하므로, 설정을 수정한 뒤에는
같은 실행 ID를 재전송하지 말고 새 실행으로 요청해야 합니다.

## 검증

스크립트·API·실행 수명주기 및 공통 계약 테스트는 다음 명령으로 실행합니다.

```sh
python -m pytest app/tests/message_audio_summary app/tests/test_bootstrap.py app/tests/test_config.py app/tests/ai_task -q
```

실제 MariaDB의 트랜잭션·재시작 복구를 테스트하려면
`TEST_DATASOURCE_URL`·`TEST_DATASOURCE_USERNAME`·`TEST_DATASOURCE_PASSWORD`를 설정합니다.
TTS 테스트는 루프백 HTTP 서버를 실행하므로 로컬 소켓 접근 권한이 필요합니다.
WAV 순차 생성·재시도 순서·최종 실패·DB 오류 후 기존 파일 재사용·callback 유실 및 재시도·
누적 상태 조회·민감 정보 로그 제외를 검증합니다.
LLM은 테스트 대체 구현을 사용하며, WAV 테스트 데이터로 실제 음성 품질을 검증하지는 않습니다.

Postman HTTP 시뮬레이션은 다음 명령으로 실행합니다.

```sh
postman simulation run postman/simulations/message-audio-summary.sim.yaml --port 4018 --no-history --output ndjson
# 다른 터미널에서 실행:
MAS_SIMULATION_BASE_URL=http://127.0.0.1:4018 python -m pytest app/tests/message_audio_summary/test_tts.py::test_postman_simulation_tts_and_callbacks -q
```

실제 주소와 참조 음성 설정을 적용하기 전까지 맥·역방향 터널·실제 Orchestrator 연동은 미검증 상태입니다.
검증 근거와 알려진 한계는 시뮬레이션 context 문서를 참고하세요.
테스트 대체 서버는 실제 음성 모델이 아닙니다.

2026-12-10 검증 기록: 실제 MariaDB 11.4와 Postman 시뮬레이션을 사용한 대상 테스트
48개를 통과했습니다. 전체 회귀 검증은 123개를 통과했으며,
호출 제한 대기 시간이 있는 기존 뉴스 배치 테스트 2개는 실행 대상에서 제외했습니다.
Ruff 검사와 diff 공백 검사를 통과했습니다.
로컬 실행 환경은 Python 3.14와 저장소에 버전이 고정된 의존성을 사용했습니다.
Postman workspace 조회·초기화·상태 확인은 macOS Keychain의
`SecItemCopyMatching failed -50` 오류로 실행하지 못했습니다.
workspace 연결이나 게시 없이 로컬 시뮬레이션은 정상 실행했습니다.
Orbit 검색은 DNS 문제로 사용할 수 없어, GPT-SoVITS 공식 소스에서 API 규격을 직접 확인했습니다.
