# Operations note

## Is it ready?

- `GET /healthz`: the process is up. It does not touch the database.
- `GET /readyz`: runs `SELECT 1` through the pool and checks that
  `schema_migrations` is at the version the code expects. 200 means ready.
  503 with `not_ready` means the database cannot be reached or the schema is
  behind. This is the health check the host uses, so a release is not sent
  traffic until it passes.
- `python -m scripts.smoke --base-url <url>` after every deploy: readiness,
  one answer per reader role, and a check that a reader token is refused on
  `/events`.

## Repeated errors after a deploy

Every request writes one JSON log line with `request_id`, `path`, `status`,
`identity` and `ms`. Events also log `event_id`, `document_id`, `revision` and
the outcome. Bodies, excerpts and tokens are never logged.

1. Group by status. A run of `503 database_unavailable` means a connection
   problem: check `/readyz`, the Neon console (is the compute suspended or
   over its connection limit?) and that `DATABASE_URL` is the pooled URL. The
   feed can safely retry these.
2. A run of `401` from the feed after a deploy usually means credentials were
   rotated or disabled. Check `api_credentials.disabled_at`.
3. A run of `409` is a data problem upstream, not a service fault. Pull the
   history for that document:
   ```sql
   SELECT event_id, revision, operation, outcome, received_at
   FROM feed_events WHERE company_id = '<company>' AND document_id = '<doc>'
   ORDER BY revision, received_at;
   ```
   Rejected events are not stored, so the log line for the 409 (event_id,
   revision, code) is the record of the rejection.
4. If errors began with the release, roll back (DEPLOY.md, section 6), then
   reproduce with the failing request against a local stack or a Neon branch.

## Helping the customer verify an answer

Every answer lists, for each supporting line, the document ID, the revision
and the exact line text. To check one with someone in procurement:

1. Open the document in their source system using the document ID.
2. Confirm the revision shown is the latest one there. If the source system
   has a newer revision we do not, the feed is behind; look at
   `feed_events` for that document.
3. Find the quoted line in that revision. It is copied verbatim.
4. `conflicting_evidence` means two current documents disagree, for example a
   master agreement at net 30 and an addendum at net 60. The service will not
   pick one. Procurement decides which governs, and the source system should
   withdraw or update the other.
5. `insufficient_evidence` covers three cases that deliberately look the
   same: no such supplier, no visible document with a terms line, or the only
   evidence is restricted to Finance. An operations user who expects an
   answer should ask a Finance colleague to run the same question.

## Known gaps

- Supplier names must match exactly after trim and case folding. "Kite
  Bearings Ltd" and "Kite Bearings" are different suppliers. A real rollout
  needs a supplier master id from the source system.
- Only one question and one line format are supported. A line like
  "Payment terms: 30 days net." is ignored on purpose instead of guessed at.
- There is no endpoint to list or rotate credentials; that is done with the
  script or SQL.
- No rate limiting, and no metrics endpoint beyond the logs.
- Rejected (409) events are logged but not stored. If the customer wants an
  audit trail of rejected events in the database, that needs a separate table
  written outside the main transaction.

## Next priority

Supplier identity. Exact name matching is the weakest point for real
procurement data, and getting it wrong fails quietly (an
`insufficient_evidence` that should have been an answer). I would add a
supplier id to the feed contract and keep the name only for display.

## One implementation decision

I check "is this the same revision with different content?" before "is this
revision stale?". The brief says a conflicting revision is a 409 even when it
is already stale, and it would be easy to short-circuit on staleness first. I
store every (document, revision) once in `document_revisions` with a hash of
the business fields, and claim that row with `INSERT ... ON CONFLICT DO
NOTHING` before touching the document. A side effect is that concurrent
requests for the same revision queue up on the unique index, so this one
table handles both the rule and the race.

The current state is updated with `INSERT ... ON CONFLICT DO UPDATE ... WHERE
documents.revision < EXCLUDED.revision`. I chose this over "SELECT the
current revision, compare in Python, then UPDATE" because under READ COMMITTED
two requests can both read revision 3, and the slower one (say revision 4)
can then overwrite revision 5. With the conditional upsert Postgres locks the
row and re-checks the condition against the latest committed version.

## A test that catches my own mistake

`test_connection_race` and `test_http_race` in `tests/test_concurrency.py`.
They send 20 revisions of one document, a withdrawal racing ten upserts of
another, duplicate copies and a conflicting revision, twice each, in random
order, from many threads with separate Postgres connections. They then assert
that revision 20 is current, the withdrawal held, every event id was
processed once, and exactly one of the two conflicting revision-7 events won.
If someone replaces the conditional upsert with a read-then-write, these
tests fail with the wrong final revision. A mocked database cannot show that.

I checked this by swapping the conditional upsert for a SELECT, a short
sleep and an unconditional upsert. `test_connection_race` failed with
`assert (13, False, '...net 13 days.') == (20, False, '...net 20 days.')`:
revision 13 finished last and overwrote revision 20.

`test_conflicting_stale_revision_is_still_409` catches the ordering mistake
described above.
