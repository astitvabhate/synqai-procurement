-- Support "show me every event we received for this document" during support
-- calls without scanning the whole event table.
CREATE INDEX feed_events_by_document
    ON feed_events (company_id, document_id, revision);
