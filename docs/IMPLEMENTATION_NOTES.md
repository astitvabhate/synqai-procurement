# Implementation notes

| | |
| --- | --- |
| Deployment | Not publicly hosted by the deadline; Neon evidence in `evidence/` (see "Known limitations") |
| Code | this repository; start with the [README](../README.md) |

## What it is

A service that ingests a procurement document feed and answers "What are the
payment terms?" for a supplier, with the exact sentence and document revision
it came from. The difficult part is refusing to answer when an answer would be
wrong: stale or withdrawn documents, out-of-order and repeated events, two
companies sharing document ids, finance-only documents, and documents that
disagree.

```text
 Browser (playground at /)                                Upstream feeds
        │  POST /answers  (reader token)                     │ POST /events (feed token)
        ▼                                                    ▼
 ┌──────────────────────── FastAPI app (one Docker container) ───────────────────────┐
 │ auth.py   token → (identity, company, role); company is never read from the body  │
 │ validation.py   strict JSON + field rules, 4xx before any database work           │
 │ ingest.py  one transaction per event: claim event_id → claim (doc, revision)      │
 │            → conditional upsert of the current document → record the outcome     │
 │ answers.py  current, visible, non-withdrawn rows only → parse the terms line      │
 │            → answered / insufficient_evidence / conflicting_evidence              │
 │ main.py   routes, error mapping (409/503), JSON logs without bodies or tokens     │
 └───────────────────────────────┬───────────────────────────────────────────────────┘
                                 │ psycopg 3 pool (pooled Neon endpoint, no session state)
                                 ▼
                 Postgres 16 (Docker locally) / Neon (deployed)
     companies · api_credentials · feed_events · document_revisions · documents
     migrations applied separately (direct endpoint), never on container start
```

## What I built

| Part | Files | Notes |
| --- | --- | --- |
| Data model and migrations | `migrations/*.sql`, `app/migrate.py` | Plain SQL, checksummed, one transaction per file, advisory lock so two runners can't collide |
| Ingest | `app/ingest.py`, `app/validation.py` | applied / stale / retry / duplicate_revision, 409 for a reused event id or a conflicting revision |
| Answers | `app/answers.py` | Strict line parser, company and role filtering in SQL, no fallback to older revisions |
| Auth | `app/auth.py` | Bearer tokens stored as SHA-256 hashes, mapped to company and role |
| Web layer | `app/main.py` | Error mapping, readiness check that verifies the schema version, redacted JSON logs |
| Tests | `tests/` (83 tests) | Real Postgres, no database mocks; concurrency tests through a real HTTP server and through separate connections |
| Tooling | `scripts/` | Credential creation, fixture replay, smoke check, race demo, Neon migration rehearsal, demo link |
| Deployment | `Dockerfile`, `render.yaml`, `docs/DEPLOY.md` | Container on Render, Neon Postgres, rollback procedure |
| Browser UI | `app/static/play.html` | An interactive playground (below) |
| CI | `.github/workflows/ci.yml` | Full suite against Postgres 16, plus a Docker image build |

### The browser UI

- **`/`: playground.** The reviewer acts as a company's document feed:
  they pick a company, contract, version number, terms and visibility, then
  send, resend or withdraw. A board shows what each company has stored. All
  four teams' answers refresh after every message, with the source line, and
  an outline marks answers that changed. A 7-step guide, with a "Do it for
  me" button, walks through the interesting cases: a retry, a newer version,
  an old version arriving late, an attempt to rewrite a stored version
  (rejected with 409), a finance-only contract that operations can't see
  but finance sees as a conflict, and a withdrawal with no fallback. Each
  step advances only when the live API responds as expected. A "Behind the
  scenes" panel follows each message through the backend (key check,
  validation, the four transaction steps, commit or rollback) with the SQL
  that ran, the reply, the server's log line and each team's answer
  decision. The path is chosen from the real response, mirroring the
  branches in `app/ingest.py`. Every sandbox uses a brand-new supplier name,
  so it never changes answers for real data.

The UI is a pure client of the public API. It uses the same tokens and
endpoints as any other caller and has no special server access.

## How I used coding assistants

Where assistants helped on the core service, and which behaviour I checked
myself, is covered in my short video note.

The optional browser playground, the demo-link script, the CI workflow and
this document were drafted with Claude Code. The playground is covered by
`tests/test_frontend.py`, which checks that it is served, contains no
credentials and only calls real endpoints. I also ran its 7 guided steps
against a live server, and each produced the expected result.

## Decisions and trade-offs

**Conditional upsert instead of read-then-write.** The current document is
moved forward with `INSERT … ON CONFLICT DO UPDATE … WHERE documents.revision
< EXCLUDED.revision`. With read-then-write under READ COMMITTED, two requests
can both read revision 3, and the slower one can overwrite revision 5. I
checked this by swapping in a SELECT, a sleep and an unconditional upsert:
the race test failed with revision 13 finishing last and replacing revision
20.

**Conflict check before stale check.** A revision reused with different
content is a 409 even if that revision is already stale. Every (document,
revision) is claimed once in `document_revisions` with a hash of its business
fields before the document is touched. The same unique index also serialises
concurrent requests for one revision.

**Two hashes per event.** A hash of the whole payload tells a retry (same
JSON, any key order) from a reused event id. A hash of only the business
fields tells a duplicate revision from a conflicting one.

**Hidden and missing look identical.** An unknown supplier, another company's
supplier and finance-only evidence all return the same `200
insufficient_evidence`. Trade-off: an operations user cannot tell "nothing
exists" from "exists but restricted". In return, the response never reveals
that hidden data exists.

**Strict parsing over clever parsing.** Only `Payment terms: net N days.` is
accepted. A missed answer (`insufficient_evidence`) is visible and safe. A
wrong answer parsed from a loosely worded line is not.

**Plain SQL and psycopg, no ORM.** Locking and conflict behaviour are the core
of the problem, so I wanted every statement visible. Cost: more hand-written
SQL, no schema autogeneration.

**Synchronous psycopg in a thread pool.** It is simpler to reason about
transactions this way than with async drivers. At pilot traffic, the thread
pool and the database pool size, not the event loop, are the limits.

**Pooled endpoint for the app, direct endpoint for migrations.** Every unit of
work is one explicit transaction with no session state (no `SET`, no temp
tables, no session advisory locks), and prepared statements are off, so
PgBouncer in transaction mode is safe. DDL and the migration advisory lock
need a real session, so migrations use the direct endpoint.

**Migrations are not run on container start.** A crash-looping release can't
retry DDL against production. `/readyz` returns 503 until the schema is at the
version the code expects, so an unmigrated release never receives traffic.

**UI: one static HTML page served by the API, no build step.** Same origin, so no CORS
configuration and one thing to deploy. Trade-off: no framework, components or
type checking. That is fine for one page, but I would move to a framework if
the UI grew.

**UI: keys held in the browser.** The user loads the demo key file once, or
opens a demo link that carries the keys after `#`. Browsers never send that
part to the server, and the page removes it from the address bar right away.
This keeps the API's security model unchanged (no login endpoint, no server
sessions), at the cost of the limitations listed below.

## Known limitations

- **Not publicly hosted by the deadline.** The production container image
  ran against Neon and passed the smoke check (`evidence/neon_container_smoke.txt`),
  but I did not finish hosting it on a public sandbox. The steps are in
  `docs/DEPLOY.md`.
- **Migration rehearsal was on a disposable local database, not a Neon
  branch.** `evidence/migration_rehearsal.txt` shows it (pending, applied,
  re-run is a no-op, dropped). `scripts/rehearse_migration.sh` does the same
  on a throwaway Neon branch, but I didn't have the Neon CLI set up in time.
- **Supplier matching is exact** after trimming and case folding. "Kite
  Bearings Ltd" and "Kite Bearings" are different suppliers. A real rollout
  needs a supplier id from the source system. This is my next priority,
  because the failure is quiet: a missed answer, not an error.
- **One question, one line format.** Anything else is reported as
  insufficient evidence.
- **Rejected events (409) are logged but not stored.** A database audit trail
  of rejections would need a table written outside the main transaction.
- **No rate limiting and no metrics endpoint**, only structured logs.
- **No credential management API.** Rotation is done with a script or SQL.
- **UI keys sit in `localStorage`.** Any script running on the page could read
  them. Mitigations: there are no third-party scripts, and all data is
  HTML-escaped before rendering. There is no Content-Security-Policy header
  yet.
- **A demo link is a credential.** Anyone holding it can act as the demo
  identities. It is for a demo database only, and credentials are rotated
  afterwards.
- **Demo runs leave data behind.** Each playground sandbox adds a few records
  under unique "demo" supplier names. They don't affect other answers, but
  nothing cleans them up.
- **No automated browser tests.** The page is covered by server-side
  checks and manual use, not by a browser-automation suite.
- **Free hosting sleeps.** On Render's free plan the first request after idle
  time can take 30–60 seconds while the container and Neon compute wake up.

## Evidence

See [evidence/README.md](../evidence/README.md): the Neon fixture replay
(7 applied, 2 stale, 1 retry, 1 duplicate_revision, 1 expected 409), smoke
checks against Neon (including from the production container image), the
migration rehearsal, and the concurrency test output with final state.
