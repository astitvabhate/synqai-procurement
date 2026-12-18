"""Apply versioned SQL migrations from ./migrations.

Usage:
    python -m app.migrate               # apply pending migrations
    python -m app.migrate --status      # list applied / pending, change nothing

Reads MIGRATION_DATABASE_URL, falling back to DATABASE_URL. On Neon use the
direct (non-pooler) endpoint for migrations.

Each file runs in its own transaction together with its row in
schema_migrations, so a failed file leaves nothing half applied. A
transaction-scoped advisory lock stops two runners from racing.
"""

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
FILENAME_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
LOCK_KEY = 72_310_001  # arbitrary constant, only used by this runner


def discover(directory: Path = MIGRATIONS_DIR) -> list[tuple[int, str, str, str]]:
    found = []
    for path in sorted(directory.iterdir()):
        if path.suffix != ".sql":
            continue
        match = FILENAME_RE.match(path.name)
        if not match:
            raise SystemExit(f"bad migration filename: {path.name}")
        sql = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        found.append((int(match.group(1)), path.name, checksum, sql))
    versions = [v for v, *_ in found]
    if len(versions) != len(set(versions)):
        raise SystemExit("duplicate migration version numbers")
    return found


def ensure_table(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version     integer PRIMARY KEY,
                filename    text NOT NULL,
                checksum    text NOT NULL,
                applied_at  timestamptz NOT NULL DEFAULT now()
            )
            """
        )


def applied_versions(conn: psycopg.Connection) -> dict[int, tuple[str, str]]:
    rows = conn.execute("SELECT version, filename, checksum FROM schema_migrations").fetchall()
    return {v: (f, c) for v, f, c in rows}


def latest_version(directory: Path = MIGRATIONS_DIR) -> int:
    files = discover(directory)
    return files[-1][0] if files else 0


def run(database_url: str, status_only: bool = False, out=sys.stdout) -> int:
    files = discover()
    with psycopg.connect(database_url, autocommit=True, prepare_threshold=None) as conn:
        ensure_table(conn)
        done = applied_versions(conn)

        for version, name, checksum, _ in files:
            if version in done and done[version][1] != checksum:
                raise SystemExit(
                    f"{name} was edited after it was applied. "
                    "Add a new migration instead of changing an old one."
                )

        pending = [f for f in files if f[0] not in done]
        for version, name, _, _ in files:
            state = "applied" if version in done else "pending"
            print(f"  {state:8} {name}", file=out)

        if status_only or not pending:
            print("nothing to apply" if not pending else f"{len(pending)} pending", file=out)
            return len(pending)

        for version, name, checksum, sql in pending:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
                # Someone else may have applied it while we waited for the lock.
                already = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version = %s", (version,)
                ).fetchone()
                if already:
                    continue
                conn.execute(sql)
                conn.execute(
                    "INSERT INTO schema_migrations (version, filename, checksum) VALUES (%s, %s, %s)",
                    (version, name, checksum),
                )
            print(f"applied {name}", file=out)
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--status", action="store_true", help="show state without applying")
    parser.add_argument("--database-url", help="override MIGRATION_DATABASE_URL / DATABASE_URL")
    args = parser.parse_args()

    url = args.database_url or os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("set MIGRATION_DATABASE_URL or DATABASE_URL")
    run(url, status_only=args.status)


if __name__ == "__main__":
    main()
