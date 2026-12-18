"""Replay the supplied fixtures/events.jsonl and check every status and answer."""

import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "events.jsonl"

EXPECTED_STATUSES = [
    (200, "applied"),             # evt-001 alder terms-01 r1
    (200, "applied"),             # evt-001 birch terms-01 r1 (same ids, other company)
    (200, "applied"),             # evt-002 terms-01 r3 finance
    (200, "stale"),               # evt-003 terms-01 r2 arrives late
    (200, "retry"),               # evt-002 again
    (200, "duplicate_revision"),  # evt-004 same r2 content, new id
    (200, "applied"),             # evt-005 terms-02 r1
    (200, "applied"),             # evt-006 terms-03 withdraw r4
    (200, "stale"),               # evt-007 terms-03 r3 after withdrawal
    (200, "applied"),             # evt-008 terms-04, no terms line
    (200, "applied"),             # evt-009 terms-05 finance only
    (409, "revision_conflict"),   # evt-010 terms-01 r2 with different content
]

# (supplier, reader) -> (status, net_days, [(document_id, revision)])
EXPECTED_ANSWERS = {
    ("Kite Bearings", "alder_operations"): ("answered", 30, [("terms-02", 1)]),
    ("Kite Bearings", "alder_finance"): ("conflicting_evidence", None, [("terms-01", 3), ("terms-02", 1)]),
    ("Kite Bearings", "birch_operations"): ("answered", 90, [("terms-01", 1)]),
    ("Kite Bearings", "birch_finance"): ("answered", 90, [("terms-01", 1)]),
    ("Finch Metals", "alder_finance"): ("insufficient_evidence", None, []),
    ("Cedar Components", "alder_finance"): ("insufficient_evidence", None, []),
    ("Wren Plastics", "alder_operations"): ("insufficient_evidence", None, []),
    ("Wren Plastics", "alder_finance"): ("answered", 75, [("terms-05", 2)]),
    ("Wren Plastics", "birch_finance"): ("insufficient_evidence", None, []),
}


def replay(api):
    out = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            r = api.event(row["feed"], **row["event"])
            body = r.json()
            out.append((r.status_code, body.get("status") or body["error"]["code"]))
    return out


@pytest.mark.skipif(not FIXTURE.exists(), reason="fixtures/events.jsonl not present")
def test_supplied_fixture(api):
    assert replay(api) == EXPECTED_STATUSES

    for (supplier, reader), (status, net_days, cites) in EXPECTED_ANSWERS.items():
        body = api.ask(reader, supplier).json()
        got = (body["status"], body["net_days"], [(c["document_id"], c["revision"]) for c in body["citations"]])
        assert got == (status, net_days, cites), (supplier, reader, body)

    # Second replay: everything accepted before is a retry, the conflict stays a conflict.
    assert replay(api) == [(200, "retry")] * 11 + [(409, "revision_conflict")]
