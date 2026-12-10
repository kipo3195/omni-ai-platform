# 이미지 생성 
docker build --platform linux/amd64 -t messenger-ai-platform-v1:latest .

# 이미지 -> tar 
docker save -o ./omni-ai-platform-latest.tar omni-ai-platform:latest

# 서비스 실행 
docker run -d \
  --name omni-ai-platform \
  --env-file .env \
  --add-host=host.docker.internal:host-gateway  \
  -p 8000:8000 \
  omni-ai-platform:latest

# 개발환경의 Returned Message Topics prompt/결과 payload 로그 활성화
# prompt에 메시지 제목이 포함되므로 운영환경에서는 반드시 production으로 설정한다.
APP_ENV=development

# API contracts

- [Returned Message Topics API Contract v2](docs/returned_message_topics/README.md)
- [Message Audio Summary v2 — SpeechParts preparation](docs/message_audio_summary/README.md)

# OpenRouter LLM 설정

의존성을 설치한 뒤 `.env` 또는 컨테이너 환경 변수에 다음을 설정한다.
설정 정의는 `app/core/settings/`에서 실행 환경, 공통 LLM, 데이터베이스로,
`app/core/settings/features/`에서 Trending과 Returned Message Topics로 나뉜다.
`app/core/config.py`가 `.env`를 읽고 `settings.xxx`로 조립한다.

```dotenv
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=your-openrouter-api-key
OPENROUTER_MODEL=google/gemini-3.5-flash-lite
OPENROUTER_PROVIDER_ORDER=
OPENROUTER_ALLOW_FALLBACKS=true
```

`OPENROUTER_PROVIDER_ORDER`는 쉼표로 구분하며 지정한 순서로 제공자를 시도한다.
빈 값이면 OpenRouter 기본 라우팅을 사용한다.
`OPENROUTER_ALLOW_FALLBACKS` 기본값은 `true`이며, `false`이면 지정한 목록 밖의
제공자를 사용하지 않는다. 모델과 제공자는 OpenRouter에서 지원하는 조합이어야 한다.
기본 LLM provider는 `openrouter`, 모델은 `google/gemini-3.5-flash-lite`이다.
LLM 호출 단계마다 별도 클라이언트 인스턴스를 생성한다. 설정은 **단계별 → 기능 공통 → 서비스 공통**
순서로 적용한다. 단계에서 provider만 바꾸고 모델을 비우면
새 provider의 기본 모델(`OPENROUTER_MODEL` 또는 `GROQ_MODEL`)을 사용한다.

```dotenv
TRENDING_LLM_PROVIDER=
TRENDING_LLM_MODEL=
RETURNED_MESSAGE_TOPICS_LLM_PROVIDER=
RETURNED_MESSAGE_TOPICS_LLM_MODEL=

TRENDING_TOPIC_EVALUATION_LLM_PROVIDER=
TRENDING_TOPIC_EVALUATION_LLM_MODEL=
TRENDING_NEWS_CONTEXT_EVALUATION_LLM_PROVIDER=
TRENDING_NEWS_CONTEXT_EVALUATION_LLM_MODEL=
TRENDING_BASE_QUESTION_GENERATION_LLM_PROVIDER=
TRENDING_BASE_QUESTION_GENERATION_LLM_MODEL=
RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_PROVIDER=
RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_MODEL=
```

Trending 경로는 토픽 평가, 뉴스 맥락 평가, 기본 질문 생성으로 나뉜다.
Conversation Start의 Trending 경로도 이 세 클라이언트를 사용한다.
Returned Message Topics는 메시지 분석 클라이언트를 사용한다.
지원 provider는 `openrouter`와 `groq`이며, OpenRouter의
provider 순서와 fallback 설정은 모든 OpenRouter 기능에 공통 적용된다.
기존 환경 변수에 다른 provider, 모델 또는 제공자 순서가 설정되어 있다면 위 값으로 변경한다.
OpenRouter SDK 자동 재시도는 0회이며 reasoning은 응답에서 제외한다(추론 자체를 끄는 설정은 아님).
Returned Message Topics는 `temperature=0.1`, `max_tokens=10000`,
`response_format={"type":"json_object"}`로 요청한다. 필드 구조는 서버에서
축약 출력 모델로 검증하고 기존 외부 v2 계약으로 변환한다.

# Returned Message Topics 비동기 실행 설정

Execution, result와 callback outbox는 MariaDB에 저장한다. Python 서비스는
Spring 형식의 `jdbc:mariadb://` URL에서 `jdbc:` 접두사를 제거해 연결한다.

```bash
docker run \
  --restart unless-stopped \
  --env-file .env \
  -e RETURNED_MESSAGE_CALLBACK_BASE_URL=http://ai-orchestrator:8080 \
  -p 8000:8000 \
  omni-ai-platform:latest
```

| 환경 변수 | 기본값 | 의미 |
| --- | --- | --- |
| `DATASOURCE_URL` | 없음 | `jdbc:mariadb://host:3306/database` 형식의 MariaDB URL |
| `DATASOURCE_USERNAME` | 없음 | MariaDB 사용자 |
| `DATASOURCE_PASSWORD` | 없음 | MariaDB 비밀번호 |
| `RETURNED_MESSAGE_WORKER_COUNT` | `2` | 비동기 LLM 실행 worker 수 |
| `RETURNED_MESSAGE_EXECUTION_LEASE_SECONDS` | `900` | 실행 worker claim lease |
| `RETURNED_MESSAGE_RECOVERY_POLL_INTERVAL_SECONDS` | `5` | 미처리·lease 만료 실행 복구 주기 |
| `RETURNED_MESSAGE_CALLBACK_BASE_URL` | 빈 값 | AI Orchestrator base URL. 빈 값이면 callback worker를 시작하지 않음 |
| `RETURNED_MESSAGE_CALLBACK_TIMEOUT_SECONDS` | `5` | callback HTTP timeout |
| `RETURNED_MESSAGE_CALLBACK_POLL_INTERVAL_SECONDS` | `1` | outbox 확인 주기 |
| `RETURNED_MESSAGE_CALLBACK_MAX_ATTEMPTS` | `3` | callback 실패 후 dead-letter 전환 전 최대 시도 수 |

애플리케이션 계정에는 두 Returned Message 테이블을 생성·조회·갱신할 권한이 필요하다. 운영에서 DDL 권한을 분리한다면 배포 전에 동일 schema를 migration으로 생성해야 한다.
DDL은 [`deployment/mariadb/returned_message_topics.sql`](deployment/mariadb/returned_message_topics.sql)에 있다.
