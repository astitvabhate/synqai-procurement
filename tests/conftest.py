"""Test fixtures. These tests need a real Postgres (see README):

    docker compose up -d db
    set TEST_DATABASE_URL=postgresql://procurement:localdev@localhost:5433/procurement_test

The schema in that database is dropped and rebuilt from the migrations at the
start of the session, so the migrations themselves are exercised every run.
"""

import io
import os
import secrets
import socket
import threading
import time

import httpx
import psycopg
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import migrate
from app.auth import hash_token
from app.config import Settings
from app.main import create_app

IDENTITIES = [
    ("alder_feed", "alder", "feed"),
    ("birch_feed", "birch", "feed"),
    ("alder_operations", "alder", "operations"),
    ("alder_finance", "alder", "finance"),
    ("birch_operations", "birch", "operations"),
    ("birch_finance", "birch", "finance"),
]

QUESTION = "What are the payment terms?"


@pytest.fixture(scope="session")
def database_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    dbname = psycopg.conninfo.conninfo_to_dict(url).get("dbname", "")
    if "test" not in dbname:
        raise RuntimeError(f"refusing to wipe database {dbname!r}: name must contain 'test'")
    return url


@pytest.fixture(scope="session")
def tokens(database_url):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate.run(database_url, out=io.StringIO())

    issued = {}
    with psycopg.connect(database_url) as conn:
        conn.execute("INSERT INTO companies VALUES ('alder', 'Alder'), ('birch', 'Birch')")
        for identity, company, role in IDENTITIES:
            token = "test_" + secrets.token_urlsafe(24)
            conn.execute(
                "INSERT INTO api_credentials (identity, token_sha256, company_id, role) VALUES (%s, %s, %s, %s)",
                (identity, hash_token(token), company, role),
            )
            issued[identity] = token
    return issued


@pytest.fixture
def db(database_url, tokens):
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("TRUNCATE feed_events, document_revisions, documents")
        yield conn


@pytest.fixture
def client(database_url, db):
    app = create_app(Settings(database_url=database_url, pool_max_size=20, log_level="WARNING"))
    with TestClient(app) as c:
        yield c


class Api:
    """Small helper so tests read like the scenario they check."""

    def __init__(self, http, tokens):
        self.http = http
        self.tokens = tokens

    def event(self, feed, **event):
        return self.http.post("/events", json=event, headers=self.auth(feed))

    def raw_event(self, feed, body: str):
        return self.http.post("/events", content=body,
                              headers={**self.auth(feed), "Content-Type": "application/json"})

    def ask(self, reader, supplier, question=QUESTION):
        return self.http.post("/answers", json={"supplier": supplier, "question": question},
                              headers=self.auth(reader))

    def auth(self, identity):
        return {"Authorization": f"Bearer {self.tokens[identity]}"}


@pytest.fixture
def api(client, tokens):
    return Api(client, tokens)


def upsert(event_id, document_id, revision, supplier="Kite Bearings", visibility="operations",
           excerpt="Payment terms: net 30 days."):
    return dict(event_id=event_id, document_id=document_id, revision=revision, operation="upsert",
                supplier=supplier, visibility=visibility, excerpt=excerpt)


def withdraw(event_id, document_id, revision):
    return dict(event_id=event_id, document_id=document_id, revision=revision, operation="withdraw")


def current(db, company, document_id):
    return db.execute(
        "SELECT revision, withdrawn, excerpt FROM documents WHERE company_id = %s AND document_id = %s",
        (company, document_id),
    ).fetchone()


@pytest.fixture
def live_server(database_url, db):
    """The real app on a real port, so concurrent requests go through HTTP,
    the threadpool and separate pooled Postgres connections."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    app = create_app(Settings(database_url=database_url, pool_min_size=4, pool_max_size=32, log_level="WARNING"))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    httpx.get(base + "/readyz", timeout=10)
    yield base
    server.should_exit = True
    thread.join(timeout=10)
