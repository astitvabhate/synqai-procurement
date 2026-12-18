"""Startup checks and log redaction. No database needed."""

import pytest

from app.config import Settings, check_database_url
from app.main import create_app, redact


@pytest.mark.parametrize(
    "url",
    [
        "$env:DATABASE_URL",            # PowerShell variable passed through literally
        ":DATABASE_URL",                # same mistake in bash
        "",
        "mysql://u:p@host/db",
        "postgresql://u:p@host/db?nosuchoption=1",
    ],
)
def test_bad_database_url_fails_at_startup(url):
    with pytest.raises(RuntimeError) as exc:
        create_app(Settings(database_url=url))
    assert "p@host" not in str(exc.value)


def test_good_database_url_passes():
    check_database_url("postgresql://user:secret@ep-x-pooler.region.aws.neon.tech/neondb?sslmode=require")


@pytest.mark.parametrize(
    "text, secret",
    [
        ("could not connect to postgresql://neondb_owner:npg_Secret123@ep-x.neon.tech/db", "npg_Secret123"),
        ("bad conninfo postgres://u:pa:ss@h/db", "pa:ss"),
        ("conninfo: host=h user=u password=hunter2 dbname=d", "hunter2"),
        ("conninfo: password = 'two words'", "two words"),
    ],
)
def test_logs_never_contain_passwords(text, secret):
    out = redact(text)
    assert secret not in out
    assert "***" in out
