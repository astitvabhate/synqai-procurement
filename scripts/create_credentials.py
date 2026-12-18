"""Create the pilot companies and demo credentials.

    python -m scripts.create_credentials                 # create anything missing
    python -m scripts.create_credentials --rotate        # replace every token
    python -m scripts.create_credentials --sandbox       # public playground companies

--sandbox creates two separate companies, sandbox_alder and sandbox_birch,
which share no data with the pilot companies. Their keys go to
.secrets/playground_tokens.json; put that file's contents in the server's
PLAYGROUND_KEYS variable to let anyone use the playground without setup.

Plaintext tokens are written once to .secrets/demo_tokens.json (git-ignored)
and are never stored in the database; only their SHA-256 is. The script
prints identities, not tokens.
"""

import argparse
import json
import os
import secrets
from pathlib import Path

import psycopg

from app.auth import hash_token

COMPANIES = {"alder": "Alder", "birch": "Birch"}

IDENTITIES = [
    # identity, company, role
    ("alder_feed", "alder", "feed"),
    ("birch_feed", "birch", "feed"),
    ("alder_operations", "alder", "operations"),
    ("alder_finance", "alder", "finance"),
    ("birch_operations", "birch", "operations"),
    ("birch_finance", "birch", "finance"),
]

DEFAULT_OUT = Path(".secrets/demo_tokens.json")
SANDBOX_OUT = Path(".secrets/playground_tokens.json")


def new_token() -> str:
    return "pt_" + secrets.token_urlsafe(32)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--sandbox", action="store_true", help="create the public sandbox companies instead")
    parser.add_argument("--rotate", action="store_true", help="issue new tokens for existing identities")
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit("set DATABASE_URL or pass --database-url")

    companies, identities = COMPANIES, [(i, i, c, r) for i, c, r in IDENTITIES]
    if args.sandbox:
        # Same six roles, separate companies. The file keeps the short names the
        # playground expects (alder_feed, ...); the database identity is prefixed.
        companies = {f"sandbox_{c}": f"{n} (sandbox)" for c, n in COMPANIES.items()}
        identities = [(i, f"sandbox_{i}", f"sandbox_{c}", r) for i, c, r in IDENTITIES]
    args.out = args.out or (SANDBOX_OUT if args.sandbox else DEFAULT_OUT)

    tokens = {}
    if args.out.exists():
        tokens = json.loads(args.out.read_text(encoding="utf-8"))

    with psycopg.connect(args.database_url, prepare_threshold=None) as conn:
        with conn.transaction():
            for company_id, name in companies.items():
                conn.execute(
                    "INSERT INTO companies (company_id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (company_id, name),
                )
            for key, identity, company_id, role in identities:
                exists = conn.execute(
                    "SELECT 1 FROM api_credentials WHERE identity = %s", (identity,)
                ).fetchone()
                if exists and not args.rotate:
                    if key not in tokens:
                        print(f"  {identity}: exists, token not in {args.out}; use --rotate to reissue")
                    else:
                        print(f"  {identity}: exists, kept")
                    continue
                token = new_token()
                conn.execute(
                    """
                    INSERT INTO api_credentials (identity, token_sha256, company_id, role)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (identity) DO UPDATE
                        SET token_sha256 = EXCLUDED.token_sha256, disabled_at = NULL, created_at = now()
                    """,
                    (identity, hash_token(token), company_id, role),
                )
                tokens[key] = token
                print(f"  {identity}: {'rotated' if exists else 'created'} ({company_id}, {role})")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(tokens, indent=2), encoding="utf-8")
    print(f"tokens written to {args.out} (keep this file private)")


if __name__ == "__main__":
    main()
