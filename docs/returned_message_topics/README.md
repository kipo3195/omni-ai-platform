# Returned Message Topics API Contract v2

이 문서는 AI Orchestrator가 Returned Message Topics 작업을 요청하고 결과를
역직렬화하기 위한 계약입니다.

## 문서 구성과 상태

- 이 문서: contract version 2의 Task input과 terminal result 데이터 schema
- [Asynchronous API Contract](api-contract.md): `202 Accepted`, status query와 callback wire contract
- [Execution Lifecycle](execution-lifecycle.md): durable execution repository, Queue와 Worker lifecycle
- [Callback Delivery](callback-delivery.md): callback outbox, 재전송과 Orchestrator polling의 관계

현재 baseline은 execution을 MariaDB에 durable하게 접수한 뒤 `202 Accepted`를 반환하고, in-process Queue Worker, callback과 status query로 완료를 전달하는 비동기형이다. Process-local Queue 등록이 유실되면 recovery worker가 저장된 `ACCEPTED` execution을 다시 등록한다. 아래 input/result v2 schema는 start, callback과 status query에서 동일하게 사용한다.

## 변경 요약

`contract_version: 2`는 v1과 호환되지 않는 변경입니다. Endpoint URL의
`/ai/v1`은 그대로 유지하고, task contract version만 `2`로 변경합니다.

- 각 토픽은 `topic`, `summary`, `messages`를 포함합니다.
- 각 메시지의 우선순위, 회신·처리 필요 여부와 reason은 `topics[].messages[]`에 포함합니다.
- 메시지 수는 `messages.length`로 계산합니다.
- LLM은 모든 reason을 생성하고, 서버는 원본 subject와 generated_at을 결합합니다.
- Orchestrator는 조건부 reason 영속화와 reason 없는 클라이언트 응답 조립을 담당합니다.
- 요청 본문의 구조는 같지만 `contract_version`이 `1`에서 `2`로 변경됩니다.
- v2 엔드포인트는 `contract_version: 1` 요청을 HTTP 422로 거부합니다.

## 내부 LLM 출력과 외부 계약

LLM에는 프롬프트로 축약 출력 형식을 지시하고 JSON object 모드로 요청합니다.
Omni AI가 응답을 축약 스키마로 검증 후 기존 분석 모델로 변환합니다.
이 형식은 LLM 전용이며 외부 응답과 callback의 contract version 2는 유지합니다.

| LLM 출력 | 분석 모델 필드 |
| --- | --- |
| `t`, `s`, `m` | `topic`, `summary`, `messages` |
| `id` | `message_ref` |
| `p` | `priority`: `U/H/N/L/X` → `URGENT/HIGH/NORMAL/LOW/UNKNOWN` |
| `p_r_y` | `priority_reason` |
| `r`, `r_r_y` | `reply_required`, `reply_reason` |
| `a`, `a_r_y` | `action_required`, `action_reason` |

LLM 입력의 `messageRef`는 요청의 `source_item_key`이며 출력 `id`에 그대로 보존합니다.
각 근거는 1~50자이고, 메시지 참조의 누락·중복·미등록 값을 검증합니다.
원본 `subject`와 `generated_at`은 기존과 동일하게 서버가 결합합니다.
빈 입력과 빈 결과는 기존 계약에 따라 허용하지 않습니다.

분류는 고객이 제목에 명시된 경우 고객 중심으로 묶을 수 있으며, 고객이 명확하지
않으면 구체적인 업무 관계를 기준으로 묶습니다. 업무 의미를 파악할 수 없는 제목은
`내용 확인 필요` 토픽으로 모읍니다. 우선순위·회신·작업 판단은 토픽과 독립적으로
각 원본 제목만을 근거로 수행합니다.

## Start Endpoint

```text
POST /ai/v1/returned-message-topics/generate
Content-Type: application/json
```

현재 구현은 이 endpoint에서 execution 접수 결과를 `202 Accepted`로 반환한다. Terminal result는 callback 또는 status query로 전달하며 중복 start 규칙은 [Asynchronous API Contract](api-contract.md)를 따른다.

## Request

```json
{
  "execution_id": "c2fcb430-54d2-4753-a4d5-6576dd24dbd1",
  "tenant_id": "tenant-1",
  "task_type": "RETURNED_MESSAGE_TOPICS",
  "contract_version": 2,
  "input": {
    "request_id": "request-1",
    "user_id": "user-1",
    "absence_period_id": "absence-period-1",
    "message_selection_ref": "selection-1",
    "selected_items": [
      {
        "source_item_key": "bad3d5489d1c4d858e78bbfa09a7956a",
        "subject": "운영 점검 사전 회의록 공유",
        "sequence": 0
      },
      {
        "source_item_key": "3564f786465a47a597b6d0f7cf8a564b",
        "subject": "금요일까지 운영 점검 체크리스트 업데이트 요청",
        "sequence": 1
      },
      {
        "source_item_key": "6058b805e7d44623bee0e8c2f58ebc87",
        "subject": "운영 점검 참석 여부 회신 요청",
        "sequence": 2
      },
      {
        "source_item_key": "ec8ae38bc30340248ab1691a5beeb3c2",
        "subject": "긴급: 메신저 로그인 장애 즉시 확인 요청",
        "sequence": 3
      }
    ]
  }
}
```

### Request 필드

| 경로 | 타입 | 필수 | 제약/의미 |
| --- | --- | --- | --- |
| `execution_id` | string | Y | Orchestrator가 생성한 실행 식별자 |
| `tenant_id` | string | Y | 테넌트 식별자 |
| `task_type` | string | Y | 항상 `RETURNED_MESSAGE_TOPICS` |
| `contract_version` | integer | Y | 항상 `2` |
| `input.request_id` | string | Y | 비즈니스 요청 식별자 |
| `input.user_id` | string | Y | 대상 사용자 식별자 |
| `input.absence_period_id` | string | Y | 부재 기간 식별자 |
| `input.message_selection_ref` | string | Y | 메시지 선택 결과 식별자 |
| `input.selected_items` | array | Y | 1~30개 |
| `selected_items[].source_item_key` | string | Y | 요청 내에서 중복 불가 |
| `selected_items[].subject` | string/null | N | 분석할 메시지 제목. 생략 시 null |
| `selected_items[].sequence` | integer | Y | 0 이상이며 요청 내에서 중복 불가 |

## Terminal Success Result

다음은 `SUCCEEDED` terminal envelope다. Callback과 GET execution status response는 동일한 result 구조를 사용한다. 같은 immutable request의 duplicate start가 이미 terminal인 execution을 조회하면 HTTP 200 응답에도 이 envelope를 사용한다.

```json
{
  "execution_id": "c2fcb430-54d2-4753-a4d5-6576dd24dbd1",
  "task_type": "RETURNED_MESSAGE_TOPICS",
  "contract_version": 2,
  "status": "SUCCEEDED",
  "result": {
    "topics": [
      {
        "topic": "운영 점검",
        "summary": "사전 회의록이 공유됐고, 체크리스트 업데이트와 참석 여부 회신이 요청됐습니다.",
        "messages": [
          {
            "message_ref": "bad3d5489d1c4d858e78bbfa09a7956a",
            "subject": "운영 점검 사전 회의록 공유",
            "priority": "NORMAL",
            "priority_reason": "정보 공유",
            "reply_required": false,
            "reply_reason": "명시적인 회신 요청 없음",
            "action_required": false,
            "action_reason": "명시적인 작업 요청 없음"
          },
          {
            "message_ref": "3564f786465a47a597b6d0f7cf8a564b",
            "subject": "금요일까지 운영 점검 체크리스트 업데이트 요청",
            "priority": "HIGH",
            "priority_reason": "금요일까지 마감",
            "reply_required": false,
            "reply_reason": "명시적인 회신 요청 없음",
            "action_required": true,
            "action_reason": "체크리스트 업데이트 요청"
          },
          {
            "message_ref": "6058b805e7d44623bee0e8c2f58ebc87",
            "subject": "운영 점검 참석 여부 회신 요청",
            "priority": "NORMAL",
            "priority_reason": "일정 확인 요청",
            "reply_required": true,
            "reply_reason": "참석 여부 회신 요청",
            "action_required": false,
            "action_reason": "명시적인 작업 요청 없음"
          }
        ]
      },
      {
        "topic": "메신저 로그인 장애",
        "summary": "메신저 로그인 장애를 즉시 확인해 달라는 요청입니다.",
        "messages": [
          {
            "message_ref": "ec8ae38bc30340248ab1691a5beeb3c2",
            "subject": "긴급: 메신저 로그인 장애 즉시 확인 요청",
            "priority": "URGENT",
            "priority_reason": "긴급 장애",
            "reply_required": false,
            "reply_reason": "명시적인 회신 요청 없음",
            "action_required": true,
            "action_reason": "장애 즉시 확인 요청"
          }
        ]
      }
    ],
    "generated_at": "2026-11-16T02:12:38.581170Z"
  }
}
```

### Response 필드

| 경로 | 타입 | 필수 | 제약/의미 |
| --- | --- | --- | --- |
| `execution_id` | string | Y | 요청의 `execution_id`와 동일 |
| `task_type` | string | Y | `RETURNED_MESSAGE_TOPICS` |
| `contract_version` | integer | Y | `2` |
| `status` | string | Y | 성공 시 `SUCCEEDED` |
| `result.topics` | array | Y | 하나 이상의 토픽 |
| `topics[].topic` | string | Y | 토픽 이름 |
| `topics[].summary` | string | Y | 그룹에 포함된 메시지 요약 |
| `topics[].messages` | array | Y | 해당 토픽에 속한 메시지별 평가. 하나 이상 |
| `topics[].messages[].message_ref` | string | Y | 요청의 `source_item_key`와 연결되는 키 |
| `topics[].messages[].subject` | string/null | Y | 해당 입력 쪽지의 원본 제목. 생략된 제목은 null |
| `topics[].messages[].priority` | enum | Y | `LOW`, `NORMAL`, `HIGH`, `URGENT`, `UNKNOWN` |
| `topics[].messages[].priority_reason` | string | Y | 1~50자 |
| `topics[].messages[].reply_required` | boolean | Y | 명시적인 회신 필요 여부 |
| `topics[].messages[].reply_reason` | string | Y | 1~50자 |
| `topics[].messages[].action_required` | boolean | Y | 명시적인 작업 필요 여부 |
| `topics[].messages[].action_reason` | string | Y | 1~50자 |
| `result.generated_at` | RFC 3339 datetime | Y | 서버가 생성한 UTC 시각 |

### 메시지 판단 기준

`priority`, `reply_required`, `action_required`는 서로 독립적으로 판단합니다.

- `priority`: 메시지의 긴급도와 중요도
- `reply_required`: 명시적인 답변, 회신 또는 정보 전달 요청 여부
- `action_required`: 확인, 검토, 수정, 보완, 참석 등 명시적인 작업 요청 여부

| 제목 의미 | `priority` 예시 | `reply_required` | `action_required` |
| --- | --- | --- | --- |
| 일반 공지 | `NORMAL` | `false` | `false` |
| 긴급 공지 | `URGENT` | `false` | `false` |
| 확인 요청 | `NORMAL` | `false` | `true` |
| 회신 요청 | `NORMAL` | `true` | `false` |
| 검토 후 회신 요청 | `NORMAL` | `true` | `true` |

긴급하거나 중요한 메시지라도 회신 요청이 없다면 `reply_required`는 `false`입니다.

## 응답 불변조건

Orchestrator는 배열 순서 대신 메시지 참조 키를 기준으로 결과를 연결해야 합니다.

1. 요청의 모든 `source_item_key`는 전체 `topics[].messages[].message_ref`에 정확히 한 번 나타납니다.
2. 요청에 없는 메시지 참조나 중복·누락된 참조는 허용하지 않습니다.
3. `message_ref`는 요청의 `source_item_key`를 변경하지 않고 그대로 사용합니다.
4. 토픽/메시지 배열 순서는 계약상 의미가 없습니다.
5. `subject`는 LLM이 생성하지 않으며 서버가 참조 키로 찾아 입력 원문을 그대로 결합합니다.

## Orchestrator 후처리 및 reason 저장

Callback의 camelCase와 조회 응답의 snake_case는 같은 중첩 구조입니다.
`contract_version`은 현재 v2 수정 작업에 맞춰 2를 유지합니다. 기존의 평면
`message_assessments` 결과와 호환되지 않으므로 두 서비스를 함께 배포해야 합니다.
기존 AI 서버 execution/outbox에 평면 v2 결과가 있다면 배포 전 완료·소진하거나 별도 마이그레이션해야 합니다.
Orchestrator 내부 기존 result_payload의 평면 모델과 legacy 읽기는 유지합니다.

1. `execution_id`, `task_type`, `contract_version`, tenant와 소유 사용자 범위를 확인합니다.
2. 토픽의 `messages`를 읽어 기존 메시지 참조 키와 결합합니다.
3. `priority != UNKNOWN || reply_required || action_required`인 메시지만 별도
   `returned_message_assessment_reason` 테이블에 저장합니다.
4. 별도 테이블의 reason은 다음 규칙으로 정규화합니다. 원본 LLM reason은 분석 결과에 유지합니다.

| 조건 | 별도 테이블에 저장되는 값 |
| --- | --- |
| `priority == UNKNOWN` | `priority_reason = null` |
| `reply_required == false` | `reply_reason = null` |
| `action_required == false` | `action_reason = null` |
| 각 판단이 유효한 나머지 경우 | 해당 LLM reason 유지 |

세 조건이 모두 부정이면 별도 테이블에 행을 만들지 않습니다. 다른 판단 때문에
행이 저장되더라도 각 reason의 null 규칙은 독립적으로 적용합니다.
`PROCESSING + executionId` 조건부 상태 전이와 reason INSERT는 같은 트랜잭션입니다.
중복 callback/polling은 재저장하지 않으며, INSERT 실패 시 상태 전이도 롤백합니다.

클라이언트에는 `topics[].messages[]`의 `messageRef`, 원본 `subject`, `priority`,
`replyRequired`, `actionRequired`만 전달합니다. `priorityReason`, `replyReason`,
`actionReason`은 클라이언트 DTO에 포함하지 않습니다. 토픽의 `topic`, `summary`와
서버 생성 `generatedAt`은 유지합니다.

Orchestrator 배포 시 `src/main/resources/db/mariadb/schema.sql`의
`returned_message_assessment_reason` 생성 DDL을 적용해야 합니다.

## Execution Delivery Contract

현재 비동기 계약은 다음 세 경로를 사용한다.

```text
POST /ai/v1/returned-message-topics/generate
  → durable acceptance와 202 ACCEPTED

POST AI Orchestrator execution-results callback
  → 정상 terminal result 전달

GET /ai/v1/returned-message-topics/executions/{executionId}
  → callback 지연·유실과 불확실 dispatch reconciliation
```

Callback과 polling은 같은 terminal envelope를 사용하고 Orchestrator의 같은 result handler로 수렴한다. Callback outbox는 발신 측 유실을 복구하고 polling은 수신 측에서 callback 장기 지연을 복구한다.

현재 baseline은 `202 Accepted`, execution ID 기반 start 멱등성, GET status query, callback outbox와 callback retry를 구현한다. 실행 Queue는 process-local이지만 MariaDB execution record와 recovery scan으로 Queue 등록 유실을 복구한다. Lease가 만료된 `RUNNING`은 중복 LLM 호출을 피하기 위해 자동 재실행하지 않고 내부 `LEASE_EXPIRED` recovery 상태로 격리한다.

HTTP schema와 세부 보장은 [Asynchronous API Contract](api-contract.md)를 따른다.

## Non-2xx 및 불확실 상태 복구 규칙

HTTP 응답을 받지 못했거나 5xx를 받았다는 사실만으로 AI 작업이
실패했다고 확정할 수 없습니다. 서버가 작업을 접수한 뒤 응답 전송에
실패했을 수 있기 때문입니다. 따라서 Orchestrator의 복구 전략인
`PROCESSING` 유지 후 재조회를 계속 사용하는 것이 의도에 맞습니다.

| 결과 | Orchestrator 처리 |
| --- | --- |
| HTTP 202 + `ACCEPTED` | 실행 접수, `PROCESSING` 유지 후 callback 대기와 reconciliation 예약 |
| 중복 start의 기존 terminal 결과 | 새 LLM 실행 없이 기존 결과 반영 |
| HTTP 422 | 요청 계약 오류. payload 수정 없이 재시도하지 않고 실패 처리 |
| HTTP 400/401/403 | 요청·인증·권한 문제로 실패 처리 |
| timeout/연결 오류/HTTP 408/429/5xx | 결과 불확실. `PROCESSING` 유지, backoff 후 `executionId`로 재조회 |
| GET 404 | 초기 visibility 지연을 고려해 유한 횟수 재조회. 복구 기한 초과 시 `EXECUTION_STATUS_UNRESOLVED` 등으로 실패 종료 |
| GET 200 + terminal `FAILED`/`CANCELLED` | envelope에 따라 terminal 상태로 종료 |
| callback 또는 GET 200 + `SUCCEEDED` | v2 `result`를 멱등 저장하고 delivery 단계로 전이 |

Omni AI Server baseline은 다음 서버 측 구성을 구현합니다.

1. `executionId`별 내구성 있는 execution 상태·결과 저장
2. execution record의 durable commit, 즉시 Queue 등록과 `ACCEPTED` recovery 후 `202 Accepted`
3. `GET /ai/v1/returned-message-topics/executions/{executionId}`
4. terminal result와 callback outbox의 atomic 저장 및 재전송
5. `ACCEPTED`, `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED` envelope 스키마
6. `SUCCEEDED.result`는 이 문서의 contract version 2 result와 동일하다는 보장

404 visibility grace period, polling backoff와 최종 복구 deadline은 AI Orchestrator가 이 계약으로 전환하면서 구현해야 하는 reconciliation 책임입니다.

POST transport retry는 최초 요청과 동일한 execution ID와 immutable request를 사용한다. Status query의 단일 404도 새 execution ID 생성이나 변경된 요청의 POST 호출로 연결하지 않는다.

## Java 수신 DTO 예시

Java 17 record와 Jackson을 사용하는 예시입니다. 프로젝트의 ObjectMapper에
snake case 정책이 이미 설정되어 있다면 각 DTO의 `@JsonNaming`은 공통 설정으로
대체할 수 있습니다.

```java
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import java.time.OffsetDateTime;
import java.util.List;

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageTopicsSuccessResponse(
    String executionId,
    String taskType,
    int contractVersion,
    String status,
    ReturnedMessageTopicsResult result
) {}

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageTopicsResult(
    List<ReturnedMessageTopic> topics,
    OffsetDateTime generatedAt
) {}

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageTopic(
    String topic,
    String summary,
    List<ReturnedMessageAssessment> messages
) {}

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageAssessment(
    String messageRef,
    String subject,
    ReturnedMessagePriority priority,
    String priorityReason,
    boolean replyRequired,
    String replyReason,
    boolean actionRequired,
    String actionReason
) {}

public enum ReturnedMessagePriority {
    LOW,
    NORMAL,
    HIGH,
    URGENT,
    UNKNOWN
}
```

요청 DTO에서 바뀌는 값은 `contractVersion = 2`입니다. 전체 요청 DTO 예시는
다음과 같습니다.

```java
import com.fasterxml.jackson.databind.PropertyNamingStrategies;
import com.fasterxml.jackson.databind.annotation.JsonNaming;
import java.util.List;

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageTopicsRequest(
    String executionId,
    String tenantId,
    String taskType,
    int contractVersion,
    ReturnedMessageTopicsInput input
) {}

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageTopicsInput(
    String requestId,
    String userId,
    String absencePeriodId,
    String messageSelectionRef,
    List<ReturnedMessageSelectedItem> selectedItems
) {}

@JsonNaming(PropertyNamingStrategies.SnakeCaseStrategy.class)
public record ReturnedMessageSelectedItem(
    String sourceItemKey,
    String subject,
    int sequence
) {}
```

수신 직후에는 최소한 다음 값을 확인하는 것을 권장합니다.

```java
if (!"RETURNED_MESSAGE_TOPICS".equals(response.taskType())
        || response.contractVersion() != 2
        || !"SUCCEEDED".equals(response.status())) {
    throw new IllegalStateException("Unsupported returned-message response contract");
}
```

## 이전 평면 구조에서 변경된 필드

`topics[].source_message_refs`와 최상위 `message_assessments`는 제거되었습니다.
모든 메시지별 판단은 `topics[].messages[]`에 포함됩니다. `message_count`가 필요하면
`topics[].messages.size()`로 계산합니다.
