import os
from dataclasses import dataclass

import psycopg
from psycopg.conninfo import conninfo_to_dict


@dataclass(frozen=True)
class Settings:
    # Runtime traffic. On Neon this should be the pooled (-pooler) endpoint.
    database_url: str
    pool_min_size: int = 1
    pool_max_size: int = 10
    log_level: str = "INFO"


def check_database_url(url: str) -> None:
    """Fail at startup on a URL psycopg cannot parse, instead of starting a
    pool that retries forever. The message never includes the URL itself,
    because it holds the password."""
    if not url.startswith(("postgresql://", "postgres://")):
        raise RuntimeError(
            "DATABASE_URL must start with postgresql:// "
            "(was the variable passed through literally, e.g. '$env:DATABASE_URL'?)"
        )
    try:
        conninfo_to_dict(url)
    except psycopg.ProgrammingError:
        raise RuntimeError("DATABASE_URL is not a valid Postgres connection string") from None


def load_settings() -> Settings:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    check_database_url(url)
    return Settings(
        database_url=url,
        pool_min_size=int(os.environ.get("DB_POOL_MIN", "1")),
        pool_max_size=int(os.environ.get("DB_POOL_MAX", "10")),
        log_level=os.environ.get("LOG_LEVEL", "INFO"),
    )
