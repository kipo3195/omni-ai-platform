"""Settings 인스턴스를 만들 때 환경 변수를 읽는 dataclass 필드 헬퍼."""

import os
from dataclasses import field


def env_str(name: str, default: str = ""):
    return field(default_factory=lambda: os.getenv(name, default))


def env_int(name: str, default: str):
    return field(default_factory=lambda: int(os.getenv(name, default)))


def env_float(name: str, default: str):
    return field(default_factory=lambda: float(os.getenv(name, default)))


def env_csv(name: str):
    return field(
        default_factory=lambda: tuple(
            item.strip() for item in os.getenv(name, "").split(",") if item.strip()
        )
    )


def env_bool(name: str, default: str):
    return field(
        default_factory=lambda: os.getenv(name, default).strip().lower() == "true"
    )
