import json

import pytest

from tests.conftest import current, upsert, withdraw


def test_new_document_is_applied(api, db):
    r = api.event("alder_feed", **upsert("e1", "D1", 1))
    assert r.status_code == 200
    assert r.json()["status"] == "applied"
    assert current(db, "alder", "D1") == (1, False, "Payment terms: net 30 days.")


def test_higher_withdrawal_then_stale_update_stays_withdrawn(api, db):
    assert api.event("alder_feed", **upsert("e1", "D1", 1)).json()["status"] == "applied"
    assert api.event("alder_feed", **withdraw("e3", "D1", 3)).json()["status"] == "applied"

    # Delayed revision 2 arrives after the withdrawal at revision 3.
    r = api.event("alder_feed", **upsert("e2", "D1", 2, excerpt="Payment terms: net 60 days."))
    assert r.status_code == 200
    assert r.json()["status"] == "stale"
    assert r.json()["current_revision"] == 3

    assert current(db, "alder", "D1") == (3, True, None)
    assert api.ask("alder_finance", "Kite Bearings").json()["status"] == "insufficient_evidence"


def test_withdrawal_arriving_first_blocks_older_upsert(api, db):
    assert api.event("alder_feed", **withdraw("w5", "D1", 5)).json()["status"] == "applied"
    assert api.event("alder_feed", **upsert("u4", "D1", 4)).json()["status"] == "stale"
    assert current(db, "alder", "D1") == (5, True, None)


def test_higher_upsert_restores_withdrawn_document(api, db):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    api.event("alder_feed", **withdraw("e2", "D1", 2))
    r = api.event("alder_feed", **upsert("e3", "D1", 3, excerpt="Payment terms: net 45 days."))
    assert r.json()["status"] == "applied"
    assert current(db, "alder", "D1") == (3, False, "Payment terms: net 45 days.")
    assert api.ask("alder_operations", "Kite Bearings").json()["net_days"] == 45


def test_older_revision_is_recorded_as_stale(api, db):
    api.event("alder_feed", **upsert("e2", "D1", 2, excerpt="Payment terms: net 60 days."))
    r = api.event("alder_feed", **upsert("e1", "D1", 1))
    assert r.json()["status"] == "stale"
    assert current(db, "alder", "D1")[0] == 2
    (outcome,) = db.execute("SELECT outcome FROM feed_events WHERE event_id = 'e1'").fetchone()
    assert outcome == "stale"


def test_retry_with_same_payload_is_not_reapplied(api, db):
    first = api.event("alder_feed", **upsert("e1", "D1", 1))
    api.event("alder_feed", **upsert("e2", "D1", 2, excerpt="Payment terms: net 60 days."))
    retry = api.event("alder_feed", **upsert("e1", "D1", 1))

    assert first.json()["status"] == "applied"
    assert retry.status_code == 200
    assert retry.json()["status"] == "retry"
    assert retry.json()["original_status"] == "applied"
    assert current(db, "alder", "D1")[0] == 2
    assert db.execute("SELECT count(*) FROM feed_events").fetchone()[0] == 2


def test_retry_ignores_json_key_order(api):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    reordered = json.dumps(dict(reversed(list(upsert("e1", "D1", 1).items()))))
    r = api.raw_event("alder_feed", reordered)
    assert r.json()["status"] == "retry"


def test_same_event_id_with_changed_contents_is_409(api, db):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    r = api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Payment terms: net 90 days."))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "event_id_reused"
    assert current(db, "alder", "D1")[2] == "Payment terms: net 30 days."


def test_new_event_id_same_revision_same_fields_is_duplicate_revision(api, db):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    r = api.event("alder_feed", **upsert("e1-copy", "D1", 1))
    assert r.status_code == 200
    assert r.json()["status"] == "duplicate_revision"
    # and retrying the duplicate is a retry of that event
    assert api.event("alder_feed", **upsert("e1-copy", "D1", 1)).json()["status"] == "retry"


def test_new_event_id_same_revision_different_fields_is_409(api, db):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    r = api.event("alder_feed", **upsert("e1-other", "D1", 1, visibility="finance"))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "revision_conflict"
    # the rejected event is not recorded, so nothing about it can leak later
    assert db.execute("SELECT count(*) FROM feed_events WHERE event_id = 'e1-other'").fetchone()[0] == 0


def test_conflicting_stale_revision_is_still_409(api, db):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    api.event("alder_feed", **upsert("e2", "D1", 2))
    r = api.event("alder_feed", **upsert("e1-other", "D1", 1, excerpt="Payment terms: net 7 days."))
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "revision_conflict"


def test_withdraw_duplicate_revision(api):
    api.event("alder_feed", **withdraw("w1", "D1", 1))
    assert api.event("alder_feed", **withdraw("w1-again", "D1", 1)).json()["status"] == "duplicate_revision"
    r = api.event("alder_feed", **upsert("u1", "D1", 1))
    assert r.status_code == 409


@pytest.mark.parametrize(
    "body",
    [
        "not json",
        "[]",
        '{"event_id": "x"}',
        json.dumps({**upsert("x", "D1", 1), "revision": 0}),
        json.dumps({**upsert("x", "D1", 1), "revision": -3}),
        json.dumps({**upsert("x", "D1", 1), "revision": "2"}),
        json.dumps({**upsert("x", "D1", 1), "revision": 1.5}),
        json.dumps({**upsert("x", "D1", 1), "revision": True}),
        json.dumps({**upsert("x", "D1", 1), "revision": 2**63}),
        json.dumps({**upsert("x", "D1", 1), "event_id": ""}),
        json.dumps({**upsert("x", "D1", 1), "document_id": "  "}),
        json.dumps({**upsert("x", "D1", 1), "operation": "delete"}),
        json.dumps({**upsert("x", "D1", 1), "visibility": "public"}),
        json.dumps({**upsert("x", "D1", 1), "company": "birch"}),
        json.dumps({k: v for k, v in upsert("x", "D1", 1).items() if k != "excerpt"}),
        json.dumps({**withdraw("x", "D1", 1), "supplier": "Kite Bearings"}),
        json.dumps({**withdraw("x", "D1", 1), "excerpt": None}),
        '{"event_id": "x", "event_id": "y", "document_id": "D1", "revision": 1, "operation": "withdraw"}',
    ],
)
def test_malformed_input_is_4xx_and_changes_nothing(api, db, body):
    api.event("alder_feed", **upsert("good", "D1", 1))
    r = api.raw_event("alder_feed", body)
    assert 400 <= r.status_code < 500, r.text
    assert current(db, "alder", "D1") == (1, False, "Payment terms: net 30 days.")
    assert db.execute("SELECT count(*) FROM feed_events").fetchone()[0] == 1


def test_database_error_mid_transaction_rolls_back_and_retry_works(api, db, monkeypatch):
    """Simulate the connection failing after the event row was written."""
    import psycopg

    from app import ingest

    real = ingest.normalize_supplier
    calls = {"n": 0}

    def flaky(name):
        calls["n"] += 1
        if calls["n"] == 1:
            raise psycopg.OperationalError("simulated connection loss")
        return real(name)

    monkeypatch.setattr(ingest, "normalize_supplier", flaky)

    r = api.event("alder_feed", **upsert("e1", "D1", 1))
    assert r.status_code == 503
    assert r.json()["error"]["retryable"] is True
    assert db.execute("SELECT count(*) FROM feed_events").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM document_revisions").fetchone()[0] == 0

    r = api.event("alder_feed", **upsert("e1", "D1", 1))
    assert r.json()["status"] == "applied"
    assert current(db, "alder", "D1")[0] == 1
