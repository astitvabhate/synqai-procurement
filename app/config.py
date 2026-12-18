import json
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
    # Keys for the public sandbox companies only (sandbox_alder, sandbox_birch),
    # handed to the browser playground so visitors need no setup. Never put
    # the real pilot companies' keys here.
    playground_keys: dict | None = None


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


def parse_playground_keys(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        keys = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("PLAYGROUND_KEYS is not valid JSON") from None
    if not isinstance(keys, dict) or not all(isinstance(v, str) for v in keys.values()):
        raise RuntimeError("PLAYGROUND_KEYS must be a JSON object of strings")
    return keys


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
        playground_keys=parse_playground_keys(os.environ.get("PLAYGROUND_KEYS")),
    )
