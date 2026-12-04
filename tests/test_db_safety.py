import pytest

from tests import conftest
from tests.db_safety import find_test_database_problem

LOCAL = "postgresql+psycopg://tester:pw@localhost:5432/hushly_test"
WORKING = "postgresql+psycopg://postgres.ref:pw@aws-0-eu.pooler.supabase.com:5432/postgres?sslmode=require"


@pytest.mark.parametrize("url", [LOCAL, LOCAL.replace("localhost", "127.0.0.1"), LOCAL.replace("localhost", "[::1]")])
@pytest.mark.parametrize("working", [WORKING, ""])
def test_local_test_database_is_allowed(url, working):
    assert find_test_database_problem(url, working, {}) is None


@pytest.mark.parametrize(
    "url",
    [
        "",
        WORKING,
        # та же рабочая БД: кодированный логин, прямой адрес, другая роль, transaction pooler
        WORKING.replace("postgres.ref", "postgres%2Eref"),
        "postgresql+psycopg://postgres:pw@db.ref.supabase.co:5432/postgres",
        "postgresql+psycopg://other.ref:pw@aws-0-eu.pooler.supabase.com:6543/hushly_test",
        LOCAL.replace("localhost", "db.internal"),
        LOCAL.replace("localhost", "localhost.example.org"),
        LOCAL.replace(":5432", ""),
        LOCAL.replace(":5432", ":abc"),
        LOCAL.replace("hushly_test", "hushly"),
        LOCAL.replace("+psycopg", ""),
        LOCAL + "?host=aws-0-eu.pooler.supabase.com",
        LOCAL + "?hostaddr=203.0.113.5",
        LOCAL + "?dbname=postgres",
        LOCAL + "?service=production",
        LOCAL.replace("hushly_test", "host=db.example.org dbname=hushly_test"),
        "postgresql+psycopg://tester:pw@/hushly_test?host=localhost",
        "not a url",
    ],
)
def test_unconfirmed_target_is_rejected(url):
    assert find_test_database_problem(url, WORKING, {})


@pytest.mark.parametrize(
    "working",
    [LOCAL, LOCAL.replace("localhost", "127.0.0.1").replace("tester", "owner"), "not a url"],
)
def test_same_or_unreadable_working_database_is_rejected(working):
    assert find_test_database_problem(LOCAL, working, {})


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_libpq_overrides_are_rejected(variable):
    assert find_test_database_problem(LOCAL, WORKING, {variable: "x"})


def test_rejection_does_not_reveal_url():
    url = "postgresql+psycopg://tester:hidden-password@localhost:abc/hushly_test"
    assert "hidden-password" not in find_test_database_problem(url, WORKING, {})


def test_empty_environment_variable_overrides_env_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"TEST_DATABASE_URL={LOCAL}\n", encoding="utf-8")
    monkeypatch.setattr(conftest, "ENV_FILE", env_file)

    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    assert conftest.read_setting("TEST_DATABASE_URL") == LOCAL
    monkeypatch.setenv("TEST_DATABASE_URL", "")
    assert conftest.read_setting("TEST_DATABASE_URL") == ""
