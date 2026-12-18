# Procurement evidence service

A small Python service for a procurement pilot. It ingests a supplier document
feed (`POST /events`) and answers "What are the payment terms?" for a supplier
with cited evidence (`POST /answers`). It is careful about the cases where a
confident answer would be wrong: retries, out-of-order revisions, withdrawals,
conflicts, two companies with the same document ids, and finance-only documents.

| | |
| --- | --- |
| **Deployment** | Not publicly hosted by the deadline. The production container ran against Neon and passed the smoke check; replay, smoke, migration rehearsal and concurrency outputs are in [evidence/](evidence/). Steps: [docs/DEPLOY.md](docs/DEPLOY.md); offline fallback below. |
| **Optional UI** | An interactive playground at `/` (not required by the brief; the API is the deliverable) |
| **Implementation notes** | [docs/IMPLEMENTATION_NOTES.md](docs/IMPLEMENTATION_NOTES.md): what I built, trade-offs, known limitations |

Stack: Python 3.12, FastAPI, psycopg 3 + psycopg_pool, Postgres 16 locally,
Neon Postgres when deployed. Plain SQL migrations in `migrations/`.

```
app/
  main.py          routes, auth check, error mapping, JSON logs
  ingest.py        the /events transaction
  answers.py       the /answers logic and the "Payment terms" line parser
  validation.py    request parsing and validation
  auth.py          bearer token -> (identity, company, role)
  migrate.py       migration runner (python -m app.migrate)
  static/          browser UI: play.html, the playground served at /
migrations/        0001_core_tables.sql, 0002_event_audit_index.sql
scripts/           create_credentials, replay, smoke, race_demo, demo_link, rehearse_migration.sh
tests/             pytest suite, runs against real Postgres
fixtures/          concurrency_events.jsonl (race test), demo_events.jsonl (local demo)
docs/              IMPLEMENTATION_NOTES.md, DEPLOY.md, OPERATIONS.md, CODE_WALKTHROUGH.md
.github/workflows/ CI: full test suite on Postgres 16 + Docker image build
```

## Quick start (local, from a clean checkout)

Needs Docker and Python 3.11+.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     # Linux/macOS: .venv/bin/python

docker compose up -d db                                         # Postgres 16 on localhost:5433
docker compose --profile tools run --rm migrate                 # apply migrations
DATABASE_URL=postgresql://procurement:localdev@localhost:5433/procurement \
  .venv/Scripts/python -m scripts.create_credentials            # writes .secrets/demo_tokens.json
docker compose up -d --build api                                # API on http://localhost:8000
curl localhost:8000/readyz
```

PowerShell: set variables with `$env:DATABASE_URL = "..."` before the command
instead of the `VAR=value command` prefix.

## Live demo in the browser

- http://localhost:8000/ is an interactive playground. Load the keys once
  (choose `.secrets/demo_tokens.json`, or open a demo link from
  `python -m scripts.demo_link`). Then act as a company's feed: send
  contracts with any version, terms and visibility, resend them, or withdraw
  them. The board shows what each company has stored, and all four teams'
  answers refresh live after every message. A 7-step guide ("Do it for me")
  walks through retries, a newer version, a late older version, a rejected
  rewrite, a finance-only contract that creates a conflict, and a
  withdrawal. Each step advances only when the live API responds as
  expected. A "Behind the scenes" panel shows, for every message, the path
  it took through the backend (key check, validation, the four
  transaction steps, commit or rollback) with the SQL that ran, the reply,
  the server's log line, and how each team's answer was decided. Each
  sandbox uses a brand-new supplier name, so real data is not affected.

It is one plain HTML file, `app/static/play.html`. Tokens stay in the
browser. To send your own files or raw requests, use the scripts
(`scripts/replay.py`, `scripts/api.ps1`) or `curl` as shown below.

## Fixture replay

Put the supplied `events.jsonl` in `fixtures/`, start from a fresh database,
then:

```bash
python -m scripts.replay fixtures/events.jsonl --base-url http://localhost:8000 --results replay_results.jsonl
```

Each line's `event` is sent on its own under the token of its `feed`
(`alder_feed` belongs to Alder, `birch_feed` to Birch). The script prints one
line per request and a summary, and keeps going after expected errors. The 409
on the last Alder event is intentional. Running it a second time should
produce `retry` for everything that was accepted the first time, and the same
409s.

`fixtures/demo_events.jsonl` is a small fixture of my own that covers the
same kinds of cases and is handy for a quick demo.

## Tests

```bash
docker compose up -d db
TEST_DATABASE_URL=postgresql://procurement:localdev@localhost:5433/procurement_test \
  .venv/Scripts/python -m pytest
```

The test database is wiped and rebuilt from the migrations at the start of each
run (the fixture refuses to run unless the database name contains `test`).
There are no mocks of the database.

| File | Covers |
| --- | --- |
| `test_ingest.py` | applied / stale / retry / duplicate_revision, withdrawal at a higher revision followed by a stale update, restore by a higher upsert, 409 for a reused event id, 409 for a conflicting revision even when stale, 18 malformed bodies that must not change state, rollback after a simulated database error and a clean retry |
| `test_answers.py` | answered, insufficient and conflicting evidence, matching rules, a newer revision replacing only its own document, no fallback to older revisions, the exact line format |
| `test_isolation.py` | same document ids in both companies, cross-company reads, operations vs finance, readers cannot ingest, feeds cannot read, bad or disabled tokens |
| `test_fixture_replay.py` | replays the supplied `events.jsonl`, checks all 12 statuses, 9 answers and a second replay |
| `test_frontend.py` | the browser pages are served, contain no credentials and only call real endpoints; the demo link round-trips |
| `test_concurrency.py` | the concurrency fixture sent twice in random order from 32 threads through a real HTTP server, the same with 16 separate psycopg connections, and 32 identical requests at once |

Show the race output with `pytest -s tests/test_concurrency.py`. Example from my run:

```
status counts: {'stale': 27, 'retry': 33, 'applied': 4, 'duplicate_revision': 2, '409': 2}
final state:
   ('RACE-1', 20, False, 'Supplier agreement revision 20\nPayment terms: net 20 days.')
   ('RACE-2', 11, True, None)
```

## API

All requests use `Authorization: Bearer <token>`. Tokens are mapped on the
server to an identity, a company and a role (`feed`, `operations`, `finance`).
The company is never read from the request body.

### POST /events (feed tokens only)

```bash
curl -s localhost:8000/events -H "Authorization: Bearer $ALDER_FEED" -H "Content-Type: application/json" \
  -d '{"event_id":"e1","document_id":"DOC-1","revision":1,"operation":"upsert","supplier":"Kite Bearings","visibility":"operations","excerpt":"Payment terms: net 30 days."}'
```

| Case | HTTP | Body |
| --- | --- | --- |
| new highest revision | 200 | `{"status":"applied", ..., "current_revision":1}` |
| older than current | 200 | `{"status":"stale", ...}` |
| same event_id, same JSON (any key order) | 200 | `{"status":"retry","original_status":"applied", ...}` |
| new event_id, same document + revision + business fields | 200 | `{"status":"duplicate_revision", ...}` |
| same event_id, different JSON | 409 | `{"error":{"code":"event_id_reused"}}` |
| same document + revision, different business fields | 409 | `{"error":{"code":"revision_conflict"}}` |
| malformed JSON | 400 | `{"error":{"code":"malformed_json"}}` |
| invalid or unknown fields | 422 | `{"error":{"code":"invalid_request"}}` |
| missing / unknown token | 401 | |
| reader token | 403 | |
| database problem | 503 | `{"error":{"code":"database_unavailable","retryable":true}}` |

Rejected (4xx) events are not stored, so they never change state.

### POST /answers (operations and finance tokens only)

```bash
curl -s localhost:8000/answers -H "Authorization: Bearer $ALDER_FINANCE" -H "Content-Type: application/json" \
  -d '{"supplier":"Kite Bearings","question":"What are the payment terms?"}'
```

```json
{
  "status": "answered",
  "supplier": "Kite Bearings",
  "question": "What are the payment terms?",
  "net_days": 30,
  "citations": [{"document_id": "DOC-1", "revision": 1, "line": "Payment terms: net 30 days.", "net_days": 30}]
}
```

`status` is `answered`, `insufficient_evidence` or `conflicting_evidence`.
`net_days` is null unless answered. An unknown supplier, a supplier that
exists only in another company and a supplier whose only evidence is
finance-only all return the same 200 `insufficient_evidence` with no citations.
Any other question returns 400 `unsupported_question`.

Rules I applied:

- Supplier match: trim, then case-insensitive exact match (`casefold`). The
  same normalisation runs at ingest (stored in `supplier_key`) and at query
  time, so they cannot drift apart.
- Question match: trim and lowercase, must equal `what are the payment terms?`.
- A supporting line must be exactly `Payment terms: net N days.` once
  surrounding whitespace is ignored, with N an ASCII positive integer. It is
  case-sensitive and needs the full stop. The citation returns the line as it
  appears in the excerpt.
- Only the current row for each document is read. Withdrawn documents and
  documents whose latest revision the reader cannot see are filtered out in
  SQL, so nothing can fall back to an older revision.

## Databases, connections and secrets

| Used by | Variable | Neon endpoint |
| --- | --- | --- |
| API at runtime | `DATABASE_URL` | pooled (`-pooler` host) |
| `python -m app.migrate` | `MIGRATION_DATABASE_URL` (falls back to `DATABASE_URL`) | direct |
| `scripts/create_credentials.py` | `DATABASE_URL` | either |
| tests | `TEST_DATABASE_URL` | local Docker Postgres only |

Why pooled for the app: each request holds a connection only for one short
transaction, and Neon's PgBouncer in transaction mode lets many app
connections share a few Postgres backends. That is safe here because nothing
depends on session state. Every write is a single explicit transaction; locks
come from row and unique-index locks inside that transaction (no session
advisory locks, no `SET`, no temp tables); and server-side prepared statements
are switched off (`prepare_threshold=None`).

Why direct for migrations: DDL and the migration runner's
`pg_advisory_xact_lock` belong on a real session, and migrations are rare, so
they do not need pooling.

Secrets: `.env` (git-ignored, template in `.env.example`) locally, the
platform's secret settings when deployed. Demo tokens are generated by
`scripts/create_credentials.py`, written only to `.secrets/` (git-ignored)
and stored in the database as SHA-256 hashes. Logs carry identities, ids,
statuses and counts, never tokens, request bodies or excerpts.

## Code walkthrough

[docs/CODE_WALKTHROUGH.md](docs/CODE_WALKTHROUGH.md) explains each file, the
request flow and what happens to every line of `events.jsonl`.

## Deploying

See [docs/DEPLOY.md](docs/DEPLOY.md) for the Neon setup, the migration
rehearsal on a Neon branch, the container deploy, the smoke check and how to
stop a bad release without losing ingested records.

## Operations

See [docs/OPERATIONS.md](docs/OPERATIONS.md) for readiness checks, diagnosing
errors after a deploy, helping the customer verify an answer, known gaps and
next steps.
