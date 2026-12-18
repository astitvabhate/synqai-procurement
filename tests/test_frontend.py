"""The browser playground: served by the app, no secrets inside, and it only
calls endpoints the API really has. These tests need no database."""

import base64
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, parse_playground_keys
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
    called = set(re.findall(r'call\("(/[a-z-]+)"', text))
    assert called, "expected the page to call the API"
    assert called <= {"/events", "/answers", "/readyz", "/playground-keys"}


def test_demo_link_round_trips_keys():
    tokens = {"alder_feed": "t1", "birch_finance": "t2", "not_an_identity": "x"}
    link = build_link("https://demo.example/", tokens)
    base, fragment = link.split("#k=")
    assert base == "https://demo.example/"
    decoded = json.loads(base64.urlsafe_b64decode(fragment + "=" * (-len(fragment) % 4)))
    assert decoded == {"alder_feed": "t1", "birch_finance": "t2"}


def test_no_public_sandbox_unless_configured(http):
    assert http.get("/playground-keys").status_code == 404


def test_public_sandbox_keys_are_served_when_configured():
    keys = {"alder_feed": "pt_sandbox_1", "birch_finance": "pt_sandbox_2"}
    app = create_app(Settings(database_url="postgresql://nobody:nothing@127.0.0.1:1/none",
                              log_level="WARNING", playground_keys=keys))
    with TestClient(app) as c:
        r = c.get("/playground-keys")
    assert r.status_code == 200
    assert r.json() == keys
    assert r.headers["cache-control"] == "no-store"


def test_playground_keys_setting_is_checked():
    assert parse_playground_keys(None) is None
    assert parse_playground_keys('{"alder_feed": "x"}') == {"alder_feed": "x"}
    with pytest.raises(RuntimeError):
        parse_playground_keys("not json")
    with pytest.raises(RuntimeError):
        parse_playground_keys('{"alder_feed": 1}')
