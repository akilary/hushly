import os
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotenv import dotenv_values
from flask_migrate import upgrade
from sqlalchemy import text

from app import create_app
from app.config import ENV_FILE
from app.extensions import db
from app.models import Group, Membership, User, utc_now
from tests.db_safety import find_test_database_problem

MIGRATIONS = str(ENV_FILE.parent / "migrations")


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
    return create_app(make_test_config("sqlite://"))


@pytest.fixture
def client(app):
    return app.test_client()


def read_setting(name: str) -> str:
    # Пустая переменная окружения тоже отменяет значение из .env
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


def clear_tables() -> None:
    tables = ", ".join(table.name for table in db.metadata.sorted_tables)
    db.session.execute(text(f"TRUNCATE {tables}"))
    db.session.commit()


@pytest.fixture
def pg_app(test_database_url):
    # Данные коммитятся по-настоящему (транзакции и блокировки проверяются между соединениями),
    # поэтому таблицы очищаются до и после теста. lock_timeout не дает зависшему тесту ждать вечно.
    config = make_test_config(test_database_url) | {
        "SQLALCHEMY_ENGINE_OPTIONS": {"connect_args": {"connect_timeout": 5, "options": "-c lock_timeout=10s"}}
    }
    app = create_app(config)
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        clear_tables()
    yield app
    with app.app_context():
        clear_tables()
        db.engine.dispose()


@pytest.fixture
def connection(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        with db.engine.connect() as connection:
            transaction = connection.begin()
            yield connection
            transaction.rollback()


def add_group(names: list[str]) -> SimpleNamespace:
    """Создает группу, где первый участник — организатор; нужен контекст приложения"""
    group = Group(name="Отдел", budget=Decimal("5000"), draw_at=utc_now(), exchange_at=utc_now())
    users = [User(email=f"{uuid.uuid4().hex}@example.test", password_hash="hash", display_name=name) for name in names]
    members = [
        Membership(group=group, user=user, role="organizer" if index == 0 else "member")
        for index, user in enumerate(users)
    ]
    db.session.add_all(members)
    db.session.commit()
    return SimpleNamespace(id=group.id, members=[member.id for member in members], users=[user.id for user in users])
