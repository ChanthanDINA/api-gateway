import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy import URL


@dataclass(frozen=True)
class Settings:
    jwt_issuer: str
    jwt_audience: str
    jwt_active_kid: str
    jwt_private_key: str
    access_token_minutes: int
    refresh_token_hours: int
    max_failed_logins: int
    lockout_minutes: int


def database_url() -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )


@lru_cache
def get_settings() -> Settings:
    kid = os.environ["JWT_ACTIVE_KID"]
    return Settings(
        jwt_issuer=os.environ["JWT_ISSUER"],
        jwt_audience=os.environ["JWT_AUDIENCE"],
        jwt_active_kid=kid,
        jwt_private_key=(Path(os.environ["JWT_PRIVATE_KEY_DIR"]) / f"{kid}.pem").read_text("utf-8"),
        access_token_minutes=int(os.getenv("JWT_EXPIRE_MINUTES", "15")),
        refresh_token_hours=int(os.getenv("REFRESH_TOKEN_EXPIRE_HOURS", "12")),
        max_failed_logins=int(os.getenv("MAX_FAILED_LOGINS", "5")),
        lockout_minutes=int(os.getenv("LOCKOUT_MINUTES", "15")),
    )
