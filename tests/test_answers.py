import pytest

from app.answers import supporting_lines
from tests.conftest import upsert, withdraw


def test_answered_with_citation(api):
    api.event("alder_feed", **upsert("e1", "D1", 2, excerpt="Agreement v2\nPayment terms: net 30 days.\nIncoterms: FCA"))
    r = api.ask("alder_operations", "Kite Bearings")
    assert r.status_code == 200
    assert r.json() == {
        "status": "answered",
        "supplier": "Kite Bearings",
        "question": "What are the payment terms?",
        "net_days": 30,
        "citations": [{"document_id": "D1", "revision": 2, "line": "Payment terms: net 30 days.", "net_days": 30}],
    }


def test_question_and_supplier_matching_ignores_case_and_whitespace(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, supplier="Kite Bearings"))
    r = api.ask("alder_operations", "  kite BEARINGS ", question="  what ARE the payment terms?  ")
    assert r.json()["status"] == "answered"


def test_supplier_match_is_exact_not_partial(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, supplier="Kite Bearings International"))
    assert api.ask("alder_operations", "Kite Bearings").json()["status"] == "insufficient_evidence"


def test_other_questions_are_rejected(api):
    r = api.ask("alder_operations", "Kite Bearings", question="Who is the account manager?")
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "unsupported_question"


def test_agreeing_documents_cite_all_lines(api):
    api.event("alder_feed", **upsert("e1", "D1", 1))
    api.event("alder_feed", **upsert("e2", "D2", 4))
    body = api.ask("alder_operations", "Kite Bearings").json()
    assert body["status"] == "answered"
    assert [(c["document_id"], c["revision"]) for c in body["citations"]] == [("D1", 1), ("D2", 4)]


def test_conflicting_documents(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e2", "D2", 1, excerpt="Payment terms: net 60 days."))
    body = api.ask("alder_operations", "Kite Bearings").json()
    assert body["status"] == "conflicting_evidence"
    assert body["net_days"] is None
    assert {c["net_days"] for c in body["citations"]} == {30, 60}


def test_conflict_inside_one_document(api):
    api.event("alder_feed", **upsert("e1", "D1", 1,
                                     excerpt="Payment terms: net 30 days.\nPayment terms: net 45 days."))
    assert api.ask("alder_operations", "Kite Bearings").json()["status"] == "conflicting_evidence"


def test_newer_revision_replaces_only_its_own_document(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e2", "D2", 1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e3", "D2", 9, excerpt="Payment terms: net 60 days."))
    body = api.ask("alder_operations", "Kite Bearings").json()
    # D2 rev 9 does not overrule D1 rev 1.
    assert body["status"] == "conflicting_evidence"
    assert {(c["document_id"], c["revision"]) for c in body["citations"]} == {("D1", 1), ("D2", 9)}


def test_newer_revision_without_terms_removes_old_terms(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e2", "D1", 2, excerpt="Terms under renegotiation."))
    assert api.ask("alder_operations", "Kite Bearings").json()["status"] == "insufficient_evidence"


def test_withdrawn_document_never_contributes(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e2", "D2", 1, excerpt="Payment terms: net 60 days."))
    api.event("alder_feed", **withdraw("e3", "D2", 2))
    body = api.ask("alder_operations", "Kite Bearings").json()
    assert body["status"] == "answered"
    assert body["net_days"] == 30


def test_restricted_latest_revision_does_not_fall_back_to_older(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, visibility="operations", excerpt="Payment terms: net 30 days."))
    api.event("alder_feed", **upsert("e2", "D1", 2, visibility="finance", excerpt="Payment terms: net 45 days."))
    ops = api.ask("alder_operations", "Kite Bearings").json()
    fin = api.ask("alder_finance", "Kite Bearings").json()
    assert ops["status"] == "insufficient_evidence"
    assert ops["citations"] == []
    assert (fin["status"], fin["net_days"]) == ("answered", 45)


def test_document_without_terms_line_is_ignored_when_others_answer(api):
    api.event("alder_feed", **upsert("e1", "D1", 1, excerpt="Quality certificate. No commercial terms."))
    api.event("alder_feed", **upsert("e2", "D2", 1, excerpt="Payment terms: net 30 days."))
    body = api.ask("alder_operations", "Kite Bearings").json()
    assert body["status"] == "answered"
    assert len(body["citations"]) == 1


@pytest.mark.parametrize(
    "excerpt, expected",
    [
        ("Payment terms: net 30 days.", [30]),
        ("  Payment terms: net 30 days.  ", [30]),
        ("Header\r\nPayment terms: net 15 days.\r\nFooter", [15]),
        ("Payment terms: net 0 days.", []),
        ("Payment terms: net -5 days.", []),
        ("Payment terms: net 30 days", []),          # no full stop
        ("Payment terms: net thirty days.", []),
        ("payment terms: net 30 days.", []),          # wrong case
        ("Payment terms: net 30 days. Late fee 2%.", []),  # not the whole line
        ("Old: Payment terms: net 30 days.", []),
        ("Payment terms: net ３０ days.", []),         # full-width digits
        ("Payment terms: net 30 days.\nPayment terms: net 30 days.", [30, 30]),
    ],
)
def test_supporting_line_format(excerpt, expected):
    assert [d for _, d in supporting_lines(excerpt)] == expected


def test_citation_line_is_exact_source_text():
    assert supporting_lines("x\n  Payment terms: net 30 days.\ny") == [("  Payment terms: net 30 days.", 30)]
