"""Race tests against real Postgres.

test_http_race:        every event of fixtures/concurrency_events.jsonl, sent
                       twice, from 32 threads released together, through the
                       real HTTP server and its connection pool.
test_connection_race:  the same rules checked one level down, with one
                       dedicated psycopg connection per thread, so the test
                       does not depend on the web layer at all.

Both print the statuses and final state so the output can be pasted as
evidence (run with -s).
"""

import json
import random
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psycopg

from app.auth import Credential
from app.ingest import EventConflict, record_event
from app.validation import validate_event

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "concurrency_events.jsonl"
ALDER_FEED = Credential("alder_feed", "alder", "feed")


def load_fixture():
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines() if line.strip()]


def check_final_state(db, outcomes_by_event):
    print("\nfinal state:")
    for row in db.execute(
        "SELECT document_id, revision, withdrawn, excerpt FROM documents WHERE company_id='alder' ORDER BY 1"
    ):
        print("  ", row)

    # Highest revision wins, whatever the arrival order.
    assert db.execute("SELECT revision, withdrawn, excerpt FROM documents WHERE document_id='RACE-1'").fetchone() == (
        20, False, "Supplier agreement revision 20\nPayment terms: net 20 days.")
    assert db.execute("SELECT revision, withdrawn FROM documents WHERE document_id='RACE-2'").fetchone() == (11, True)

    # Every event id was processed for real exactly once; the second copy is a retry
    # (or a second 409 for whichever rev-7 event lost the race).
    for event_id, results in outcomes_by_event.items():
        firsts = [s for s in results if s != "retry"]
        if "409" in results:
            assert results == ["409", "409"], (event_id, results)
        else:
            assert len(firsts) == 1 and results.count("retry") == 1, (event_id, results)

    # Exactly one of the two rev-7 variants won; the other got 409.
    rev7 = [outcomes_by_event["race-1-r7"], outcomes_by_event["race-1-r7-conflict"]]
    assert sorted("409" in r for r in rev7) == [False, True]

    # The copies with new ids but identical content: one per pair is duplicate_revision.
    for r in (5, 20):
        pair = [s for e in (f"race-1-r{r}", f"race-1-r{r}-copy") for s in outcomes_by_event[e] if s != "retry"]
        assert pair.count("duplicate_revision") == 1, (r, pair)

    # One revision row per (document, revision), one event row per accepted id.
    assert db.execute("SELECT count(*) FROM document_revisions").fetchone()[0] == 31
    assert db.execute("SELECT count(*) FROM feed_events WHERE outcome = 'pending'").fetchone()[0] == 0


def test_http_race(live_server, tokens, db):
    lines = load_fixture()
    jobs = lines + lines
    random.Random(42).shuffle(jobs)

    barrier = threading.Barrier(32)
    client = httpx.Client(base_url=live_server, timeout=60, limits=httpx.Limits(max_connections=64))

    def send(job):
        try:
            barrier.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        r = client.post("/events", content=json.dumps(job["event"]),
                        headers={"Authorization": f"Bearer {tokens[job['feed']]}",
                                 "Content-Type": "application/json"})
        status = "409" if r.status_code == 409 else r.json()["status"]
        assert r.status_code in (200, 409), r.text
        return job["event"]["event_id"], status

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(send, jobs))

    by_event = defaultdict(list)
    for event_id, status in results:
        by_event[event_id].append(status)
    print("\nstatus counts:", dict(Counter(s for _, s in results)))
    check_final_state(db, by_event)

    answer = client.post("/answers", json={"supplier": "Race Supplier", "question": "What are the payment terms?"},
                         headers={"Authorization": f"Bearer {tokens['alder_operations']}"}).json()
    print("answer:", answer)
    assert answer["status"] == "answered" and answer["net_days"] == 20
    assert answer["citations"] == [{"document_id": "RACE-1", "revision": 20,
                                    "line": "Payment terms: net 20 days.", "net_days": 20}]
    client.close()


def test_connection_race(database_url, tokens, db):
    events = [validate_event(line["event"]) for line in load_fixture()]
    jobs = events + events
    random.Random(7).shuffle(jobs)

    threads = 16
    barrier = threading.Barrier(threads)
    chunks = [jobs[i::threads] for i in range(threads)]

    def worker(chunk):
        out = []
        with psycopg.connect(database_url, autocommit=True) as conn:
            barrier.wait(timeout=10)
            for ev in chunk:
                try:
                    out.append((ev.event_id, record_event(conn, ALDER_FEED, ev).status))
                except EventConflict:
                    out.append((ev.event_id, "409"))
        return out

    with ThreadPoolExecutor(max_workers=threads) as pool:
        results = [r for chunk in pool.map(worker, chunks) for r in chunk]

    by_event = defaultdict(list)
    for event_id, status in results:
        by_event[event_id].append(status)
    print("\nstatus counts:", dict(Counter(s for _, s in results)))
    check_final_state(db, by_event)


def test_same_event_id_hammered_concurrently(live_server, tokens, db):
    """32 identical requests at once: exactly one applies, the rest are retries."""
    event = {"event_id": "hammer-1", "document_id": "H-1", "revision": 1, "operation": "upsert",
             "supplier": "Hammer Co", "visibility": "operations", "excerpt": "Payment terms: net 10 days."}
    barrier = threading.Barrier(32)
    client = httpx.Client(base_url=live_server, timeout=60, limits=httpx.Limits(max_connections=64))

    def send(_):
        barrier.wait(timeout=10)
        r = client.post("/events", json=event, headers={"Authorization": f"Bearer {tokens['alder_feed']}"})
        return r.json()["status"]

    with ThreadPoolExecutor(max_workers=32) as pool:
        statuses = Counter(pool.map(send, range(32)))
    print("\nstatuses:", dict(statuses))
    assert statuses == {"applied": 1, "retry": 31}
    assert db.execute("SELECT count(*) FROM feed_events WHERE event_id='hammer-1'").fetchone()[0] == 1
    client.close()
