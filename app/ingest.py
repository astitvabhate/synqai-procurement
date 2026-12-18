"""Recording one feed event.

Everything for one event happens in a single transaction, in this order:

  1. Claim the event_id in feed_events (INSERT ... ON CONFLICT DO NOTHING).
     If the id already exists, compare payload hashes: same payload -> retry,
     different payload -> 409. A concurrent request with the same event_id
     blocks on the primary key until the first one commits or rolls back.

  2. Claim (document_id, revision) in document_revisions. If that revision was
     already recorded under another event_id, compare business-field hashes:
     same -> duplicate_revision, different -> 409. This check runs before the
     staleness check on purpose, so a conflicting stale revision is still 409.

  3. Move the current document state forward with
     INSERT ... ON CONFLICT DO UPDATE ... WHERE documents.revision < new revision.
     Postgres re-checks the WHERE against the latest committed row, so two
     concurrent revisions cannot overwrite a higher one with a lower one.

  4. Store the outcome on the feed_events row.

Any exception rolls the whole transaction back, so a caller can retry the same
event after a database error and get a clean result.

Nothing here depends on session state (no session advisory locks, no SET,
no temp tables), so it works through Neon's transaction-mode pooler.
"""

from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

from app.auth import Credential
from app.validation import FeedEvent, normalize_supplier


class EventConflict(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class IngestResult:
    status: str  # applied | stale | retry | duplicate_revision
    event_id: str
    document_id: str
    revision: int
    original_status: str | None = None  # set for retries
    current_revision: int | None = None


def record_event(conn: psycopg.Connection, cred: Credential, event: FeedEvent) -> IngestResult:
    company = cred.company_id
    payload_hash = event.payload_sha256
    business_hash = event.business_sha256

    with conn.transaction():
        cur = conn.cursor()

        # 1. event_id
        cur.execute(
            """
            INSERT INTO feed_events
                (company_id, event_id, document_id, revision, operation,
                 payload, payload_sha256, outcome, received_by)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', %s)
            ON CONFLICT (company_id, event_id) DO NOTHING
            """,
            (company, event.event_id, event.document_id, event.revision, event.operation,
             Jsonb(event.payload), payload_hash, cred.identity),
        )
        if cur.rowcount == 0:
            existing_hash, existing_outcome = cur.execute(
                "SELECT payload_sha256, outcome FROM feed_events WHERE company_id = %s AND event_id = %s",
                (company, event.event_id),
            ).fetchone()
            if existing_hash != payload_hash:
                raise EventConflict(
                    "event_id_reused",
                    "this event_id was already recorded with different contents",
                )
            return IngestResult("retry", event.event_id, event.document_id, event.revision,
                                original_status=existing_outcome)

        # 2. (document_id, revision)
        cur.execute(
            """
            INSERT INTO document_revisions
                (company_id, document_id, revision, operation, supplier, visibility,
                 excerpt, business_sha256, first_event_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (company_id, document_id, revision) DO NOTHING
            """,
            (company, event.document_id, event.revision, event.operation, event.supplier,
             event.visibility, event.excerpt, business_hash, event.event_id),
        )
        if cur.rowcount == 0:
            (existing_business,) = cur.execute(
                """
                SELECT business_sha256 FROM document_revisions
                WHERE company_id = %s AND document_id = %s AND revision = %s
                """,
                (company, event.document_id, event.revision),
            ).fetchone()
            if existing_business != business_hash:
                raise EventConflict(
                    "revision_conflict",
                    "this document revision was already recorded with different contents",
                )
            outcome = "duplicate_revision"
        else:
            # 3. current state
            withdrawn = event.operation == "withdraw"
            cur.execute(
                """
                INSERT INTO documents
                    (company_id, document_id, revision, withdrawn, supplier, supplier_key,
                     visibility, excerpt, source_event_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (company_id, document_id) DO UPDATE SET
                    revision        = EXCLUDED.revision,
                    withdrawn       = EXCLUDED.withdrawn,
                    supplier        = EXCLUDED.supplier,
                    supplier_key    = EXCLUDED.supplier_key,
                    visibility      = EXCLUDED.visibility,
                    excerpt         = EXCLUDED.excerpt,
                    source_event_id = EXCLUDED.source_event_id,
                    updated_at      = now()
                WHERE documents.revision < EXCLUDED.revision
                RETURNING revision
                """,
                (company, event.document_id, event.revision, withdrawn, event.supplier,
                 None if withdrawn else normalize_supplier(event.supplier),
                 event.visibility, event.excerpt, event.event_id),
            )
            outcome = "applied" if cur.fetchone() else "stale"

        # 4. outcome
        cur.execute(
            "UPDATE feed_events SET outcome = %s WHERE company_id = %s AND event_id = %s",
            (outcome, company, event.event_id),
        )
        (current_revision,) = cur.execute(
            "SELECT revision FROM documents WHERE company_id = %s AND document_id = %s",
            (company, event.document_id),
        ).fetchone()

    return IngestResult(outcome, event.event_id, event.document_id, event.revision,
                        current_revision=current_revision)
