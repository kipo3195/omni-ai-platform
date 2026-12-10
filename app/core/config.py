"""로컬 .env를 읽고 영역별 설정을 하나의 Settings로 조립한다."""

import os
from dataclasses import dataclass
from pathlib import Path

from app.core.settings.database import DatabaseSettings
from app.core.settings.features.message_audio_summary import MessageAudioSummarySettings
from app.core.settings.features.returned_message import ReturnedMessageSettings
from app.core.settings.features.trending import TrendingSettings
from app.core.settings.llm import LlmSettings
from app.core.settings.runtime import RuntimeSettings


def _load_dotenv() -> None:
    # 로컬 .env는 기본값으로만 사용한다. 이미 설정된 프로세스 환경 변수가 우선한다.
    env_path = Path(__file__).resolve().parents[2] / ".env"
    if not env_path.exists():
        return

    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key, value)


_load_dotenv()


@dataclass(frozen=True)
class Settings(
    RuntimeSettings,
    LlmSettings,
    TrendingSettings,
    ReturnedMessageSettings,
    DatabaseSettings,
    MessageAudioSummarySettings,
):
    """공통/기능별 파일의 필드를 기존 settings.xxx 형태로 조립한다.

    설정 파일은 app.core.settings와 app.core.settings.features에 둔다.
    환경 변수는 Settings() 생성 시 읽는다.
    """


settings = Settings()
