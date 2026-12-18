"""The browser playground: served by the app, no secrets inside, and it only
calls endpoints the API really has. These tests need no database."""

import base64
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from scripts.demo_link import build_link

PAGES = ["/"]


@pytest.fixture(scope="module")
def http():
    # The pool opens lazily, so an unreachable database is fine for static pages.
    app = create_app(Settings(database_url="postgresql://nobody:nothing@127.0.0.1:1/none", log_level="WARNING"))
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize("path", PAGES)
def test_page_is_served_as_html(http, path):
    r = http.get(path)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "<script>" in r.text


@pytest.mark.parametrize("path", PAGES)
def test_page_contains_no_credentials(http, path):
    text = http.get(path).text
    assert not re.search(r"Bearer [A-Za-z0-9_-]{8,}", text)
    assert not re.search(r"postgres(ql)?://\w+:[^@\s*]+@", text)


@pytest.mark.parametrize("path", PAGES)
def test_page_only_calls_real_endpoints(http, path):
    text = http.get(path).text
    called = set(re.findall(r'call\("(/[a-z]+)"', text))
    assert called, "expected the page to call the API"
    assert called <= {"/events", "/answers", "/readyz"}


def test_demo_link_round_trips_keys():
    tokens = {"alder_feed": "t1", "birch_finance": "t2", "not_an_identity": "x"}
    link = build_link("https://demo.example/", tokens)
    base, fragment = link.split("#k=")
    assert base == "https://demo.example/"
    decoded = json.loads(base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)))
    assert decoded == {"alder_feed": "t1", "birch_finance": "t2"}
