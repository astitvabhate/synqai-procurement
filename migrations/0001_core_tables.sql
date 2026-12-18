-- Core tables for the supplier document feed.
--
-- feed_events        one row per accepted event_id (retries reuse the row)
-- document_revisions one row per (document, revision); used to spot duplicate
--                    and conflicting revisions even when the revision is stale
-- documents          current state per document: the highest revision seen,
--                    including withdrawal markers

CREATE TABLE companies (
    company_id  text PRIMARY KEY,
    name        text NOT NULL
);

CREATE TABLE api_credentials (
    identity      text PRIMARY KEY,
    token_sha256  text NOT NULL UNIQUE,
    company_id    text NOT NULL REFERENCES companies (company_id),
    role          text NOT NULL CHECK (role IN ('feed', 'operations', 'finance')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    disabled_at   timestamptz
);

CREATE TABLE feed_events (
    company_id      text        NOT NULL REFERENCES companies (company_id),
    event_id        text        NOT NULL,
    document_id     text        NOT NULL,
    revision        bigint      NOT NULL CHECK (revision > 0),
    operation       text        NOT NULL CHECK (operation IN ('upsert', 'withdraw')),
    payload         jsonb       NOT NULL,
    payload_sha256  text        NOT NULL,
    outcome         text        NOT NULL
                    CHECK (outcome IN ('pending', 'applied', 'stale', 'duplicate_revision')),
    received_by     text        NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, event_id)
);

CREATE TABLE document_revisions (
    company_id       text        NOT NULL REFERENCES companies (company_id),
    document_id      text        NOT NULL,
    revision         bigint      NOT NULL CHECK (revision > 0),
    operation        text        NOT NULL CHECK (operation IN ('upsert', 'withdraw')),
    supplier         text,
    visibility       text        CHECK (visibility IN ('operations', 'finance')),
    excerpt          text,
    business_sha256  text        NOT NULL,
    first_event_id   text        NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, document_id, revision)
);

CREATE TABLE documents (
    company_id       text        NOT NULL REFERENCES companies (company_id),
    document_id      text        NOT NULL,
    revision         bigint      NOT NULL CHECK (revision > 0),
    withdrawn        boolean     NOT NULL,
    supplier         text,
    supplier_key     text,
    visibility       text        CHECK (visibility IN ('operations', 'finance')),
    excerpt          text,
    source_event_id  text        NOT NULL,
    updated_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (company_id, document_id),
    CONSTRAINT documents_withdrawn_has_no_content CHECK (
        (withdrawn AND supplier IS NULL AND supplier_key IS NULL
                   AND visibility IS NULL AND excerpt IS NULL)
        OR
        (NOT withdrawn AND supplier IS NOT NULL AND supplier_key IS NOT NULL
                       AND visibility IS NOT NULL AND excerpt IS NOT NULL)
    )
);

CREATE INDEX documents_supplier_lookup
    ON documents (company_id, supplier_key)
    WHERE NOT withdrawn;
