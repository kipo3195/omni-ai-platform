# 설정 구조

이 디렉터리는 환경 변수별 설정 필드를 정의한다. `app/core/config.py`가 로컬 `.env`를 읽고 `Settings`와 `settings`를 만든다. 기능별 파일은 `features/`에 두며, 사용처에서는 `settings.trending_topic_evaluation_llm_model`처럼 접근한다. 이미 설정된 프로세스 환경 변수가 `.env`보다 우선한다.

| 파일 | 담당 설정 |
| --- | --- |
| `runtime.py` | 실행 환경(`APP_ENV`) |
| `llm.py` | 공통 LLM provider, API 키, 기본 모델, OpenRouter 라우팅 |
| `features/trending.py` | Trending 기본값과 토픽 평가·뉴스 맥락 평가·질문 생성 단계 |
| `features/returned_message.py` | Returned Message Topics LLM, worker, callback |
| `database.py` | MariaDB 연결 |
| `env.py` | `Settings()` 생성 시 환경 변수를 읽는 필드 헬퍼 |

## 설정 추가 규칙

1. 해당 영역의 dataclass에 필드를 추가하고 `env_str`, `env_int`, `env_float`, `env_bool`, `env_csv` 중 맞는 헬퍼를 사용한다. 새 기능이면 `features/`에 파일을 만들고 `config.py`의 `Settings`에 상속시킨다.
2. 필드 이름과 환경 변수 이름을 일치시킨다. 예: `trending_topic_evaluation_llm_model` ↔ `TRENDING_TOPIC_EVALUATION_LLM_MODEL`.
3. 새 LLM 호출 단계를 추가하면 `app/shared/llm/factory.py`의 `LlmFeature`와 상위 기능 매핑을 추가하고 `app/bootstrap.py`에서 해당 클라이언트를 생성·주입한다.

## LLM 설정 우선순위

**단계별 → 기능 공통 → 서비스 공통** 순으로 빈 값을 건너뛰며 선택한다. Returned Message Topics의 메시지 분석은 다음과 같다.

| 항목 | 단계별 | 기능 공통 | 서비스 공통 |
| --- | --- | --- | --- |
| provider | `RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_PROVIDER` | `RETURNED_MESSAGE_TOPICS_LLM_PROVIDER` | `LLM_PROVIDER` |
| 모델 | `RETURNED_MESSAGE_TOPICS_ANALYSIS_LLM_MODEL` | `RETURNED_MESSAGE_TOPICS_LLM_MODEL` | 선택된 provider의 `OPENROUTER_MODEL` 또는 `GROQ_MODEL` |

단계별 provider를 상위 provider와 다르게 지정하고 단계별 모델을 비우면, 기능 공통 모델을 건너뛰고 새 provider의 기본 모델을 사용한다. API 키는 환경 변수나 로컬 `.env`로 전달하며 저장소에 기록하지 않는다.

Message Audio Summary의 LLM·실행 복구·callback 설정은 `features/message_audio_summary.py`에 정의한다. API와 기본값은 [기능 문서](../../../docs/message_audio_summary/README.md)를 참고한다.
