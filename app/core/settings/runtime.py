from dataclasses import dataclass

from app.core.settings.env import env_str


@dataclass(frozen=True)
class RuntimeSettings:
    # 개발 환경에서만 상세 LLM 입력/출력 추적을 허용한다.
    app_env: str = env_str("APP_ENV", "development")

    @property
    def is_development(self) -> bool:
        return self.app_env.strip().lower() in {"dev", "development", "local"}
