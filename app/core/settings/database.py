from dataclasses import dataclass

from app.core.settings.env import env_str


@dataclass(frozen=True)
class DatabaseSettings:
    """Returned Message Topics 실행 상태와 callback outbox의 MariaDB 연결."""

    datasource_url: str = env_str("DATASOURCE_URL")
    datasource_username: str = env_str("DATASOURCE_USERNAME")
    datasource_password: str = env_str("DATASOURCE_PASSWORD")
