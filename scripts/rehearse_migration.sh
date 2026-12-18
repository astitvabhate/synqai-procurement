#!/usr/bin/env bash
# Rehearse pending migrations on a throwaway Neon branch before touching main.
#
#   export NEON_PROJECT_ID=<project id>          # neonctl projects list
#   ./scripts/rehearse_migration.sh
#
# Needs: neonctl (npm i -g neonctl, then `neonctl auth`), the project venv.
# The branch is a copy-on-write clone of main, so it has real data and real
# schema state, and deleting it afterwards costs nothing.
set -euo pipefail

: "${NEON_PROJECT_ID:?set NEON_PROJECT_ID}"
PARENT="${NEON_PARENT_BRANCH:-main}"
BRANCH="rehearsal-$(date +%Y%m%d-%H%M%S)"
PY="${PYTHON:-.venv/Scripts/python}"
[ -x "$PY" ] || PY=".venv/bin/python"

echo "== creating branch $BRANCH from $PARENT"
neonctl branches create --project-id "$NEON_PROJECT_ID" --name "$BRANCH" --parent "$PARENT" --output json >/dev/null

cleanup() {
  echo "== deleting branch $BRANCH"
  neonctl branches delete "$BRANCH" --project-id "$NEON_PROJECT_ID" >/dev/null || true
}
trap cleanup EXIT

# Direct (non-pooled) connection for DDL.
URL="$(neonctl connection-string "$BRANCH" --project-id "$NEON_PROJECT_ID")"

echo "== before"
"$PY" -m app.migrate --database-url "$URL" --status

echo "== apply"
time "$PY" -m app.migrate --database-url "$URL"

echo "== after (running again must be a no-op)"
"$PY" -m app.migrate --database-url "$URL"

echo "== sanity query on the branch"
"$PY" - "$URL" <<'EOF'
import sys, psycopg
with psycopg.connect(sys.argv[1]) as conn:
    print("schema_migrations:", conn.execute("SELECT version, filename FROM schema_migrations ORDER BY 1").fetchall())
    for t in ("feed_events", "document_revisions", "documents", "api_credentials"):
        print(f"{t}: {conn.execute(f'SELECT count(*) FROM {t}').fetchone()[0]} rows")
EOF

echo "== rehearsal OK; now run: python -m app.migrate   (with MIGRATION_DATABASE_URL pointing at $PARENT)"
