"""Company and role boundaries. Both companies use the same supplier names
and document ids on purpose."""

from tests.conftest import current, upsert


def test_same_document_id_in_two_companies_is_independent(api, db):
    api.event("alder_feed", **upsert("e1", "DOC-1", 5, excerpt="Payment terms: net 30 days."))
    r = api.event("birch_feed", **upsert("e1", "DOC-1", 1, excerpt="Payment terms: net 60 days."))

    # Same event_id and document_id, lower revision, but a different company:
    # it must be applied, not stale or retry.
    assert r.json()["status"] == "applied"
    assert current(db, "alder", "DOC-1") == (5, False, "Payment terms: net 30 days.")
    assert current(db, "birch", "DOC-1") == (1, False, "Payment terms: net 60 days.")


def test_reader_only_sees_own_company(api):
    api.event("alder_feed", **upsert("a1", "DOC-1", 1, excerpt="Payment terms: net 30 days."))
    api.event("birch_feed", **upsert("b1", "DOC-1", 1, excerpt="Payment terms: net 60 days."))

    alder = api.ask("alder_operations", "Kite Bearings").json()
    birch = api.ask("birch_operations", "Kite Bearings").json()
    assert (alder["status"], alder["net_days"]) == ("answered", 30)
    assert (birch["status"], birch["net_days"]) == ("answered", 60)
    assert "60" not in str(alder)
    assert "30" not in str(birch)


def test_supplier_only_in_other_company_looks_absent(api):
    api.event("birch_feed", **upsert("b1", "DOC-1", 1, supplier="Birch Only Ltd"))
    absent = api.ask("alder_finance", "Birch Only Ltd")
    nonexistent = api.ask("alder_finance", "No Such Supplier")
    assert absent.status_code == nonexistent.status_code == 200
    assert absent.json()["citations"] == nonexistent.json()["citations"] == []
    assert absent.json()["status"] == nonexistent.json()["status"] == "insufficient_evidence"


def test_operations_reader_cannot_see_finance_documents(api):
    api.event("alder_feed", **upsert("a1", "F-1", 1, visibility="finance", excerpt="Payment terms: net 45 days."))
    ops = api.ask("alder_operations", "Kite Bearings")
    fin = api.ask("alder_finance", "Kite Bearings")
    missing = api.ask("alder_operations", "Nobody")

    assert fin.json()["net_days"] == 45
    # Restricted-only evidence looks exactly like no evidence.
    assert ops.status_code == missing.status_code == 200
    assert ops.json() | {"supplier": None} == missing.json() | {"supplier": None}
    assert "45" not in ops.text


def test_feed_credential_is_scoped_to_its_company(api, db):
    # There is no company field; sending one is rejected, not obeyed.
    r = api.event("alder_feed", **upsert("x", "DOC-1", 1), company="birch")
    assert r.status_code == 422
    assert current(db, "birch", "DOC-1") is None


def test_reader_cannot_ingest(api, db):
    for reader in ("alder_operations", "alder_finance", "birch_finance"):
        r = api.event(reader, **upsert("x", "DOC-1", 1))
        assert r.status_code == 403
    assert db.execute("SELECT count(*) FROM feed_events").fetchone()[0] == 0


def test_feed_cannot_read_answers(api):
    assert api.ask("alder_feed", "Kite Bearings").status_code == 403


def test_missing_or_bad_token(client):
    assert client.post("/events", json={}).status_code == 401
    assert client.post("/answers", json={}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/answers", json={}, headers={"Authorization": "Basic abc"}).status_code == 401


def test_disabled_credential_is_refused(api, db):
    db.execute("UPDATE api_credentials SET disabled_at = now() WHERE identity = 'birch_feed'")
    try:
        assert api.event("birch_feed", **upsert("x", "DOC-1", 1)).status_code == 401
    finally:
        db.execute("UPDATE api_credentials SET disabled_at = NULL WHERE identity = 'birch_feed'")
