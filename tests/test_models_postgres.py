import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from flask_migrate import upgrade
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app import create_app
from app.config import ENV_FILE
from app.extensions import db
from app.models import Group, Invitation, Membership, User
from tests.conftest import make_test_config

pytestmark = pytest.mark.integration

MIGRATIONS = str(ENV_FILE.parent / "migrations")
NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


@pytest.fixture
def connection(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        with db.engine.connect() as connection:
            # Данные тестов не сохраняются: внешняя транзакция всегда откатывается
            transaction = connection.begin()
            yield connection
            transaction.rollback()


def insert(connection, model, **values):
    statement = db.insert(model.__table__).values(**values).returning(model.__table__.c.id)
    return connection.execute(statement).scalar_one()


def add_user(connection, **changes):
    email = f"{uuid.uuid4().hex}@example.test"
    values = {"email": email, "password_hash": "hash", "display_name": "Анна"} | changes
    return insert(connection, User, **values)


def add_group(connection, **changes):
    values = {"name": "Отдел", "budget": Decimal("100"), "draw_at": NOW, "exchange_at": NOW} | changes
    return insert(connection, Group, **values)


def add_invitation(connection, group_id, **changes):
    values = {"group_id": group_id, "token_hash": uuid.uuid4().hex, "expires_at": NOW} | changes
    return insert(connection, Invitation, **values)


def assert_violation(connection, constraint, action):
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        action()
    assert error.value.orig.diag.constraint_name == constraint


def test_schema_matches_models(connection):
    context = MigrationContext.configure(connection, opts={"compare_type": True, "compare_server_default": True})
    assert compare_metadata(context, db.metadata) == []


def test_column_types_and_server_defaults(connection):
    inspector = inspect(connection)
    for table in db.metadata.sorted_tables:
        columns = {column["name"]: column for column in inspector.get_columns(table.name)}
        assert set(columns) == set(table.columns.keys())
        for model_column in table.columns:
            column = columns[model_column.name]
            expected = model_column.type.compile(dialect=connection.dialect)
            assert column["type"].compile(dialect=connection.dialect) == expected
            assert column["nullable"] == model_column.nullable
            if model_column.server_default is None:
                assert column["default"] is None
            else:
                assert column["default"] == "now()"


def test_check_and_unique_constraints_exist(connection):
    inspector = inspect(connection)
    checks = {item["name"] for table in db.metadata.tables for item in inspector.get_check_constraints(table)}
    uniques = {item["name"] for table in db.metadata.tables for item in inspector.get_unique_constraints(table)}
    assert checks == {
        "ck_users_email_normalized",
        "ck_groups_status",
        "ck_groups_budget_range",
        "ck_groups_dates_order",
        "ck_memberships_role",
        "ck_memberships_status",
    }
    assert uniques == {"users_email_key", "uq_memberships_group_user", "uq_memberships_group_id", "invitations_token_hash_key"}


def test_created_at_is_filled_for_direct_sql_inserts(connection):
    group_id = uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO groups (id, name, budget, draw_at, exchange_at, auto_draw, status)"
            " VALUES (:id, 'Отдел', 100, now(), now(), false, 'OPEN')"
        ),
        {"id": group_id},
    )
    created_at = connection.execute(
        text(
            "INSERT INTO invitations (id, group_id, token_hash, expires_at, active)"
            " VALUES (:id, :group_id, :token_hash, now(), true) RETURNING created_at"
        ),
        {"id": uuid.uuid4(), "group_id": group_id, "token_hash": uuid.uuid4().hex},
    ).scalar_one()
    assert created_at.tzinfo is not None
    assert connection.execute(db.select(Group.created_at).where(Group.id == group_id)).scalar_one() == created_at


@pytest.mark.parametrize("budget", ["0", "-1", "0.001", "NaN"])
def test_invalid_budget_is_rejected(connection, budget):
    assert_violation(connection, "ck_groups_budget_range", lambda: add_group(connection, budget=Decimal(budget)))


@pytest.mark.parametrize("budget", ["9999999999.995", "10000000000"])
def test_budget_overflow_is_rejected(connection, budget):
    with pytest.raises(DataError), connection.begin_nested():
        add_group(connection, budget=Decimal(budget))


@pytest.mark.parametrize("budget, stored", [("0.01", "0.01"), ("10.005", "10.01"), ("9999999999.99", "9999999999.99")])
def test_budget_precision(connection, budget, stored):
    group_id = add_group(connection, budget=Decimal(budget))
    assert connection.execute(db.select(Group.budget).where(Group.id == group_id)).scalar_one() == Decimal(stored)


@pytest.mark.parametrize(
    "constraint, changes",
    [("ck_groups_status", {"status": "open"}), ("ck_groups_dates_order", {"exchange_at": NOW - timedelta(seconds=1)})],
)
def test_invalid_group_is_rejected(connection, constraint, changes):
    assert_violation(connection, constraint, lambda: add_group(connection, **changes))


@pytest.mark.parametrize(
    "constraint, changes",
    [("ck_memberships_role", {"role": "admin"}), ("ck_memberships_status", {"status": "left"})],
)
def test_invalid_membership_is_rejected(connection, constraint, changes):
    group_id = add_group(connection)
    assert_violation(connection, constraint, lambda: insert(connection, Membership, group_id=group_id, **changes))


@pytest.mark.parametrize("email", ["Anna@example.test", " anna@example.test", "anna@example.test "])
def test_unnormalized_email_is_rejected(connection, email):
    assert_violation(connection, "ck_users_email_normalized", lambda: add_user(connection, email=email))


def test_unique_constraints(connection):
    user_id = add_user(connection, email="unique@example.test")
    group_id = add_group(connection)
    insert(connection, Membership, group_id=group_id, user_id=user_id)
    add_invitation(connection, group_id, token_hash="same")

    assert_violation(connection, "users_email_key", lambda: add_user(connection, email="unique@example.test"))
    assert_violation(
        connection,
        "uq_memberships_group_user",
        lambda: insert(connection, Membership, group_id=group_id, user_id=user_id),
    )
    assert_violation(
        connection, "invitations_token_hash_key", lambda: add_invitation(connection, group_id, token_hash="same")
    )


def test_unknown_foreign_keys_are_rejected(connection):
    group_id = add_group(connection)
    assert_violation(
        connection, "memberships_group_id_fkey", lambda: insert(connection, Membership, group_id=uuid.uuid4())
    )
    assert_violation(
        connection,
        "memberships_user_id_fkey",
        lambda: insert(connection, Membership, group_id=group_id, user_id=uuid.uuid4()),
    )
    assert_violation(connection, "invitations_group_id_fkey", lambda: add_invitation(connection, uuid.uuid4()))


@pytest.mark.parametrize("through_orm", [True, False])
@pytest.mark.parametrize(
    "model, child, constraint",
    [
        (User, Membership, "memberships_user_id_fkey"),
        (Group, Membership, "memberships_group_id_fkey"),
        (Group, Invitation, "invitations_group_id_fkey"),
    ],
)
def test_referenced_row_cannot_be_deleted(connection, model, child, constraint, through_orm):
    user_id = add_user(connection)
    group_id = add_group(connection)
    if child is Membership:
        insert(connection, Membership, group_id=group_id, user_id=user_id)
    else:
        add_invitation(connection, group_id)
    parent_id = user_id if model is User else group_id

    def delete():
        if not through_orm:
            connection.execute(db.delete(model.__table__).where(model.__table__.c.id == parent_id))
            return
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            parent = session.get(model, parent_id)
            assert len(parent.memberships if child is Membership else parent.invitations) == 1
            session.delete(parent)
            session.commit()

    assert_violation(connection, constraint, delete)


def test_several_anonymized_memberships_are_allowed(connection):
    group_id = add_group(connection)
    first = insert(connection, Membership, group_id=group_id)
    second = insert(connection, Membership, group_id=group_id)
    assert first != second


def test_timestamps_keep_the_instant_for_any_offset(connection):
    local = datetime(2026, 12, 5, 17, tzinfo=timezone(timedelta(hours=5)))
    group_id = add_group(connection, draw_at=local, exchange_at=local)
    connection.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    stored = connection.execute(db.select(Group.draw_at).where(Group.id == group_id)).scalar_one()
    assert stored == NOW
    assert stored.utcoffset() == timedelta(0)
