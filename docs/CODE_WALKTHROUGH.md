# Code walkthrough

What every file does, how a request moves through the code, and what happens
to each line of the supplied `fixtures/events.jsonl`.

## 1. How a request flows

```text
client
  │  POST /events  (Authorization: Bearer <token>, JSON body)
  ▼
app/main.py  post_event()
  │  reads raw body, hands work to a thread (run_in_threadpool)
  ▼
app/main.py  run_db()           takes one connection from the pool,
  │                             turns exceptions into HTTP errors
  ▼
app/main.py  authenticate()  ──► app/auth.py  lookup_credential()
  │                                   SELECT ... FROM api_credentials
  │                                   WHERE token_sha256 = sha256(token)
  ▼
app/validation.py  parse_json_object() + validate_event()   (no DB, 4xx on failure)
  ▼
app/ingest.py  record_event()   ONE transaction:
  │   1. INSERT feed_events         ON CONFLICT DO NOTHING  -> retry / 409 event_id_reused
  │   2. INSERT document_revisions  ON CONFLICT DO NOTHING  -> duplicate_revision / 409 revision_conflict
  │   3. INSERT documents ON CONFLICT DO UPDATE WHERE old.revision < new.revision -> applied / stale
  │   4. UPDATE feed_events SET outcome = ...
  ▼
JSON response {"status": "applied", ...} + one JSON log line
```

`POST /answers` follows the same path, but after validation it calls
`app/answers.py answer_payment_terms()`, which runs one SELECT and works out
the answer in Python.

## 2. Files

### Application (`app/`)

**`app/config.py`**
Reads settings from environment variables into a `Settings` object:
`DATABASE_URL` (required), `DB_POOL_MIN`, `DB_POOL_MAX` and `LOG_LEVEL`.
`load_settings()` fails early if `DATABASE_URL` is missing.

**`app/main.py`** (the web layer)
- `create_app()` builds the FastAPI app. Start it with
  `uvicorn app.main:create_app --factory`. Tests call it directly with their
  own `Settings`.
- Creates the psycopg `ConnectionPool`. It is opened when the app starts and
  closed when it stops (`lifespan`). Settings and why:
  - `autocommit=True`: a single query commits on its own, and anything with
    several statements uses an explicit `conn.transaction()` block.
  - `prepare_threshold=None`: no server-side prepared statements, which is
    required behind Neon's transaction-mode pooler.
  - `check=check_connection`: Neon drops idle connections when it scales to
    zero, so each connection is tested before use.
- `JsonFormatter`, `configure_logging()`, `log_event()`: every log line is one
  JSON object. Only ids, statuses and counts are logged, never tokens, request
  bodies or excerpts.
- `access_log` middleware: gives each request a `request_id` (or uses the
  caller's `X-Request-Id`), times it, logs one line and returns the id in the
  response header.
- `authenticate()`: reads the bearer token and looks it up. Missing or
  unknown gives 401; the wrong role for this endpoint gives 403.
- `run_db()`: borrows a pooled connection, runs the handler, and maps
  exceptions to responses:
  - `AuthError` becomes 401 or 403
  - `EventConflict` becomes 409
  - connection problems, pool timeout, deadlock or serialization failure
    become 503 `database_unavailable` with `retryable: true`
- Routes:
  - `GET /healthz`: the process is alive. No database call.
  - `GET /readyz`: runs `SELECT 1` and compares the highest version in
    `schema_migrations` with the newest migration file. Returns 503 if the
    database is unreachable or the schema is behind.
  - `POST /events`: feed role only. Validates, calls `ingest.record_event`,
    logs and returns the status.
  - `POST /answers`: operations or finance role only. Validates, calls
    `answers.answer_payment_terms`, logs and returns the answer.

**`app/auth.py`**
- `Credential(identity, company_id, role)`, where `visible_levels` gives
  finance `("operations", "finance")` and operations `("operations",)`.
- `hash_token()`: SHA-256 of the token. The database only stores this hash.
- `extract_bearer()`: parses `Authorization: Bearer <token>`.
- `lookup_credential()`: finds the identity, company and role for the token
  hash, skipping disabled credentials. This is the only place a company id
  comes from.

**`app/validation.py`** (all request rules, no database)
- `parse_json_object()`: rejects bodies over 256 KB (413), invalid UTF-8 or
  JSON (400), duplicate keys (400), NaN or Infinity (400) and anything that is
  not an object (400).
- `validate_event()` returns 422 for:
  - unknown fields, including `company`
  - a blank `event_id` or `document_id`
  - a `revision` that is not an `int` (so `"2"`, `1.5` and `true` are
    rejected), is below 1, or is too big for a bigint
  - an `operation` other than `upsert` or `withdraw`
  - an `upsert` missing `supplier`, `visibility` or `excerpt`, or with an
    invalid visibility
  - a `withdraw` that includes any of those three fields

  It returns a `FeedEvent`.
- `FeedEvent.payload_sha256`: hash of the whole event as canonical JSON
  (sorted keys), so key order does not matter. Used to detect retries.
- `FeedEvent.business_sha256`: hash of only `operation`, `supplier`,
  `visibility` and `excerpt`. Used to tell a duplicate revision from a
  conflicting one.
- `normalize_supplier()`: `strip().casefold()`. Used at ingest time (stored
  as `documents.supplier_key`) and at question time, so both sides match the
  same way.
- `validate_answer_request()`: only `supplier` and `question` are allowed.
  The question must equal "what are the payment terms?" after trimming and
  lowercasing, or it gets 400 `unsupported_question`.

**`app/ingest.py`** (the core transaction)
- `record_event(conn, cred, event)` runs everything inside
  `with conn.transaction()`. An exception anywhere rolls all of it back.
  1. **Claim the event id.** `INSERT INTO feed_events ... ON CONFLICT DO
     NOTHING`. Zero rows means the id is already known. Same payload hash
     returns `retry` (with the original status); a different hash raises
     `EventConflict("event_id_reused")`. A second request with the same id
     waits on the primary key until the first one finishes.
  2. **Claim the revision.** `INSERT INTO document_revisions ... ON CONFLICT
     DO NOTHING`. Zero rows means that document+revision already exists. Same
     business hash gives `duplicate_revision`; a different one raises
     `EventConflict("revision_conflict")`. This runs before the staleness
     check, so a conflicting stale revision is still a 409.
  3. **Move the document forward.** `INSERT INTO documents ... ON CONFLICT
     DO UPDATE ... WHERE documents.revision < EXCLUDED.revision RETURNING`.
     A returned row gives `applied`; no row means it was older and gives
     `stale`. Postgres locks the row and re-checks the WHERE against the
     latest committed version, which is why concurrent requests cannot make
     a lower revision win. A withdrawal is written as `withdrawn = true` with
     no content, so it acts as a marker.
  4. **Store the outcome.** Updates `feed_events.outcome` and reads back the
     document's current revision for the response.
- `EventConflict`: raised for the two 409 cases. Raising it inside the
  transaction means the rejected event is never stored.

**`app/answers.py`**
- `TERMS_LINE`: the regex `Payment terms: net ([0-9]+) days\.`, used with
  `fullmatch` on each line after trimming. Case-sensitive, the full stop is
  required and only ASCII digits count.
- `supporting_lines(excerpt)`: splits on `\r\n`, `\r` or `\n` and returns
  `(original line, days)` for lines that match with days > 0.
- `answer_payment_terms(conn, cred, supplier)`: one query against
  `documents`, filtered on the caller's company, `supplier_key`,
  `NOT withdrawn` and `visibility = ANY(caller's levels)`. Since `documents`
  only holds the latest revision, a hidden or withdrawn latest revision
  simply drops out, with no fallback. Then:
  - no lines gives `insufficient_evidence`
  - one distinct value gives `answered`
  - more than one value gives `conflicting_evidence`

  The response has the same shape and a 200 in every case.

**`app/migrate.py`** (migration runner, `python -m app.migrate`)
- Finds `migrations/NNNN_name.sql` files, sorted, and computes a SHA-256 of
  each.
- Creates `schema_migrations` if it is missing. It refuses to run if an
  already-applied file has been edited (the checksum changed).
- Applies each pending file in its own transaction, together with its
  `schema_migrations` row, under `pg_advisory_xact_lock` so two runners
  cannot clash.
- `--status` lists the files without applying anything. It uses
  `MIGRATION_DATABASE_URL`, falling back to `DATABASE_URL`.

### Database (`migrations/`)

**`0001_core_tables.sql`**
| Table | Key | Purpose |
| --- | --- | --- |
| `companies` | `company_id` | alder, birch |
| `api_credentials` | `identity` | token hash → company + role; `disabled_at` to switch one off |
| `feed_events` | `(company_id, event_id)` | every accepted event, its payload, payload hash and outcome |
| `document_revisions` | `(company_id, document_id, revision)` | each revision once, with a business-field hash; catches duplicates and conflicts |
| `documents` | `(company_id, document_id)` | current state = highest revision; a CHECK forces withdrawn rows to carry no content |

Every key starts with `company_id`, which is why the two companies can use
the same event and document ids without clashing. The partial index
`documents_supplier_lookup` serves `/answers`.

**`0002_event_audit_index.sql`**
Adds an index on `feed_events (company_id, document_id, revision)` for "show
me all events for this document" during support. It is a separate file to
show an incremental migration in the rehearsal.

### Scripts (`scripts/`)

| File | Run as | Does |
| --- | --- | --- |
| `create_credentials.py` | `python -m scripts.create_credentials [--rotate] [--out file]` | inserts the two companies and six identities, generates tokens, stores only hashes, writes plain tokens to `.secrets/demo_tokens.json` |
| `replay.py` | `python -m scripts.replay fixtures/events.jsonl --base-url URL` | sends each line's `event` with its feed's token, in file order, prints status per line and a summary, never stops on errors |
| `smoke.py` | `python -m scripts.smoke --base-url URL` | `/readyz`, one answer per reader, reader refused on `/events`; non-zero exit on failure |
| `race_demo.py` | `python -m scripts.race_demo --base-url URL` | fires `fixtures/concurrency_events.jsonl` twice from 32 threads and prints counts and final answer |
| `rehearse_migration.sh` | `./scripts/rehearse_migration.sh` | creates a Neon branch, applies migrations there, re-runs (no-op), prints counts, deletes the branch |

### Tests (`tests/`)

**`conftest.py`**: Wipes the test database (only if its name contains
"test"), rebuilds it from the migrations and creates the six test
credentials. It also provides:
- `db`: a raw connection that truncates the data tables before each test
- `client` / `api`: a FastAPI TestClient with helpers like `api.event(...)`
  and `api.ask(...)`
- `live_server`: the real app on a real port, used by the race tests

**`test_ingest.py`**: Covers the feed rules: applied, stale, withdrawal
followed by a stale update, restore by a higher upsert, retry (including
different key order), 409 for a reused id, `duplicate_revision`, 409 for a
conflicting revision (also when stale), 18 malformed bodies that must not
change state, and a simulated database error mid-transaction followed by a
successful retry.

**`test_answers.py`**: Covers answered, insufficient and conflicting evidence,
matching rules, a newer revision replacing only its own document, a
withdrawn document, no fallback past a restricted latest revision, and the
exact line format (12 cases).

**`test_isolation.py`**: Covers the same ids in both companies, readers seeing
only their own company, operations vs finance, readers cannot ingest, feeds
cannot read, and bad or disabled tokens.

**`test_concurrency.py`**: Contains the race tests:
- the concurrency fixture through HTTP from 32 threads
- the same with 16 separate psycopg connections
- 32 identical requests at once, where exactly 1 is `applied` and 31 are
  `retry`

**`test_fixture_replay.py`**: Replays the supplied `events.jsonl` and checks
every status, nine answers and a second replay.

### Fixtures (`fixtures/`)

- `events.jsonl`: the supplied fixture (see section 3).
- `concurrency_events.jsonl`: my own race fixture: RACE-1 revisions 1-20,
  two duplicate copies, one conflicting revision 7, and RACE-2 revisions 1-10
  plus a withdrawal at 11.
- `demo_events.jsonl`: a small extra demo fixture.

### Deployment and config files

| File | Purpose |
| --- | --- |
| `Dockerfile` | python:3.12-slim, installs pinned requirements, runs as a non-root user, starts uvicorn on `$PORT`. Does not run migrations. |
| `docker-compose.yml` | `db` (Postgres 16 on port 5433), `migrate` (one-off, `--profile tools`), `api` (port 8000) |
| `docker/initdb/01_test_db.sql` | creates the `procurement_test` database the first time the container starts |
| `render.yaml` | Render blueprint: Docker web service, health check `/readyz`, `DATABASE_URL` set in the dashboard |
| `requirements.txt` / `requirements-dev.txt` | every version pinned, so local and container match |
| `.env.example` | template for `.env` (placeholders only) |
| `.gitignore` / `.dockerignore` | keep `.env`, `.secrets/`, `.venv/` out of git and the image |
| `pytest.ini` | test path and options |

## 3. The supplied fixture, line by line

| # | Feed | Event | Result | Why |
| --- | --- | --- | --- | --- |
| 1 | alder | evt-001 terms-01 r1 ops, net 30 | 200 applied | new document |
| 2 | birch | evt-001 terms-01 r1 ops, net 90 | 200 applied | same ids but Birch, so a separate row (keys start with company_id) |
| 3 | alder | evt-002 terms-01 r3 **finance**, net 45 | 200 applied | 3 > 1 |
| 4 | alder | evt-003 terms-01 r2 ops, net 60 | 200 stale | 2 < 3; recorded but the state is unchanged |
| 5 | alder | evt-002 again, same JSON | 200 retry | same id, same payload hash |
| 6 | alder | evt-004 terms-01 r2, same content as evt-003 | 200 duplicate_revision | new id, revision 2 already recorded with the same business fields |
| 7 | alder | evt-005 terms-02 r1 ops, net 30 | 200 applied | new document |
| 8 | alder | evt-006 terms-03 r4 withdraw | 200 applied | writes a withdrawal marker at revision 4 |
| 9 | alder | evt-007 terms-03 r3 upsert (Finch) | 200 stale | 3 < 4, the withdrawal holds |
| 10 | alder | evt-008 terms-04 Cedar, "10 days ago" | 200 applied | stored, but no valid terms line |
| 11 | alder | evt-009 terms-05 Wren r2 **finance**, net 75 | 200 applied | new document |
| 12 | alder | evt-010 terms-01 r2, net **61** | **409 revision_conflict** | revision 2 already exists with net 60; still 409 even though r2 is stale |

Answers after the replay:

| Question | Reader | Result | Reason |
| --- | --- | --- | --- |
| Kite Bearings | alder_operations | answered, 30 (terms-02 r1) | terms-01's latest (r3) is finance-only, so it is hidden, with no fallback to r1 or r2 |
| Kite Bearings | alder_finance | conflicting (terms-01 r3 = 45, terms-02 r1 = 30) | two current documents disagree |
| Kite Bearings | birch_* | answered, 90 | only Birch's own terms-01 |
| Finch Metals | any | insufficient_evidence | terms-03 is withdrawn |
| Cedar Components | any | insufficient_evidence | "10 days ago" is not a terms line |
| Wren Plastics | alder_operations | insufficient_evidence | finance-only, looks the same as "no evidence" |
| Wren Plastics | alder_finance | answered, 75 | |
| Wren Plastics | birch_* | insufficient_evidence | Alder's document, never visible to Birch |

A second replay returns `retry` for the 11 accepted events and the same 409
for line 12.
