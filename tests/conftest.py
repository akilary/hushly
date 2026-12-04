import os

import pytest
from dotenv import dotenv_values

from app import create_app
from app.config import ENV_FILE
from tests.db_safety import find_test_database_problem


def pytest_addoption(parser):
    parser.addoption(
        "--integration",
        action="store_true",
        help="выполнить тесты на локальной тестовой PostgreSQL",
    )


def make_test_config(database_url: str) -> dict:
    return {"TESTING": True, "SECRET_KEY": "test-only-key", "SQLALCHEMY_DATABASE_URI": database_url}


@pytest.fixture
def app():
    """Приложение без внешней БД (SQLite в памяти, только для быстрых тестов)."""
    return create_app(make_test_config("sqlite://"))


@pytest.fixture
def client(app):
    return app.test_client()


def read_setting(name: str) -> str:
    # Заданная пустой переменная окружения отменяет значение из .env.
    # .env читается без записи в окружение.
    if name in os.environ:
        return os.environ[name].strip()
    return (dotenv_values(ENV_FILE).get(name) or "").strip()


@pytest.fixture
def test_database_url(request) -> str:
    if not request.config.getoption("--integration"):
        pytest.skip("тесты PostgreSQL выполняются только с --integration")
    url = read_setting("TEST_DATABASE_URL")
    problem = find_test_database_problem(url, read_setting("DATABASE_URL"), os.environ)
    if problem:
        pytest.fail(problem, pytrace=False)
    return url
