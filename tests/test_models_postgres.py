import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.orm import Session

from app.extensions import db
from app.models import Assignment, Exclusion, Group, Invitation, Membership, Message, Notification, User, WishlistItem

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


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
        "ck_exclusions_ordered_pair",
        "ck_assignments_not_self",
        "ck_notifications_kind",
        "ck_notifications_email_status",
        "ck_notifications_attempts",
        "ck_messages_seq",
        "ck_messages_sender_role",
    }
    assert uniques == {
        "users_email_key",
        "uq_memberships_group_user",
        "uq_memberships_group_id",
        "invitations_token_hash_key",
        "uq_exclusions_pair",
        "uq_assignments_group_giver",
        "uq_assignments_group_receiver",
        "uq_notifications_user_dedup_key",
        "uq_messages_assignment_seq",
        "uq_messages_assignment_token",
    }


def test_foreign_keys_and_delete_rules(connection):
    inspector = inspect(connection)
    keys = {
        key["name"]: (key["constrained_columns"], key["referred_table"], key["options"].get("ondelete"))
        for table in ("exclusions", "assignments", "notifications")
        for key in inspector.get_foreign_keys(table)
    }
    assert keys == {
        "fk_exclusions_member_a": (["group_id", "member_a_id"], "memberships", "CASCADE"),
        "fk_exclusions_member_b": (["group_id", "member_b_id"], "memberships", "CASCADE"),
        "fk_assignments_giver": (["group_id", "giver_id"], "memberships", None),
        "fk_assignments_receiver": (["group_id", "receiver_id"], "memberships", None),
        "notifications_user_id_fkey": (["user_id"], "users", "CASCADE"),
        "notifications_group_id_fkey": (["group_id"], "groups", None),
    }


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


def add_member(connection, group_id, **changes):
    return insert(connection, Membership, group_id=group_id, user_id=add_user(connection), **changes)


@pytest.fixture
def group(connection):
    group_id = add_group(connection)
    return group_id, sorted(add_member(connection, group_id) for _ in range(3))


def add_exclusion(connection, group_id, first, second):
    return insert(connection, Exclusion, group_id=group_id, member_a_id=first, member_b_id=second)


def add_assignment(connection, group_id, giver, receiver):
    return insert(connection, Assignment, group_id=group_id, giver_id=giver, receiver_id=receiver)


def count(connection, model):
    return connection.execute(db.select(db.func.count()).select_from(model.__table__)).scalar_one()


def test_uuid_order_matches_python(connection):
    # Сервис упорядочивает пару исключения в Python, а CHECK сравнивает в PostgreSQL
    values = [uuid.UUID(f"{first:02x}" + "0" * 30) for first in (0x00, 0x7F, 0x80, 0xFF)] + [
        uuid.uuid4() for _ in range(20)
    ]
    ordered = connection.execute(
        text("SELECT value FROM unnest(CAST(:values AS uuid[])) AS value ORDER BY value"), {"values": values}
    ).scalars()
    assert list(ordered) == sorted(values)


def test_exclusion_pair_is_ordered_and_unique(connection, group):
    group_id, (first, second, third) = group
    add_exclusion(connection, group_id, first, second)
    add_exclusion(connection, group_id, first, third)

    for pair in [(second, first), (first, first)]:
        assert_violation(
            connection, "ck_exclusions_ordered_pair", lambda pair=pair: add_exclusion(connection, group_id, *pair)
        )
    assert_violation(connection, "uq_exclusions_pair", lambda: add_exclusion(connection, group_id, first, second))


def test_exclusion_members_belong_to_the_group(connection, group):
    group_id, (first, second, _) = group
    other_group = add_group(connection)
    lowest = add_member(connection, other_group, id=uuid.UUID(int=0))
    highest = add_member(connection, other_group, id=uuid.UUID(int=2**128 - 1))

    assert_violation(connection, "fk_exclusions_member_a", lambda: add_exclusion(connection, group_id, lowest, first))
    assert_violation(connection, "fk_exclusions_member_b", lambda: add_exclusion(connection, group_id, first, highest))
    assert_violation(
        connection, "fk_exclusions_member_a", lambda: add_exclusion(connection, other_group, first, second)
    )


def test_deleting_member_deletes_its_exclusions(connection, group):
    group_id, (first, second, third) = group
    add_exclusion(connection, group_id, first, second)
    add_exclusion(connection, group_id, second, third)

    connection.execute(db.delete(Membership.__table__).where(Membership.__table__.c.id == second))

    assert count(connection, Exclusion) == 0


def test_assignment_constraints(connection, group):
    group_id, (first, second, third) = group
    add_assignment(connection, group_id, first, second)
    add_assignment(connection, group_id, second, first)

    assert_violation(connection, "ck_assignments_not_self", lambda: add_assignment(connection, group_id, third, third))
    assert_violation(
        connection, "uq_assignments_group_giver", lambda: add_assignment(connection, group_id, first, third)
    )
    assert_violation(
        connection, "uq_assignments_group_receiver", lambda: add_assignment(connection, group_id, third, second)
    )


def test_assignment_members_belong_to_the_group(connection, group):
    group_id, (first, _, _) = group
    stranger = add_member(connection, add_group(connection))
    assert_violation(
        connection, "fk_assignments_receiver", lambda: add_assignment(connection, group_id, first, stranger)
    )
    assert_violation(connection, "fk_assignments_giver", lambda: add_assignment(connection, group_id, stranger, first))


@pytest.mark.parametrize("side, constraint", [(0, "fk_assignments_giver"), (1, "fk_assignments_receiver")])
def test_member_with_assignment_cannot_be_deleted(connection, group, side, constraint):
    group_id, members = group
    add_assignment(connection, group_id, members[0], members[1])
    table = Membership.__table__
    assert_violation(
        connection, constraint, lambda: connection.execute(db.delete(table).where(table.c.id == members[side]))
    )


def test_anonymized_member_keeps_assignment(connection, group):
    group_id, (first, second, _) = group
    add_assignment(connection, group_id, first, second)
    table = Membership.__table__
    user_id = connection.execute(db.select(table.c.user_id).where(table.c.id == first)).scalar_one()

    connection.execute(db.update(table).where(table.c.id == first).values(user_id=None))
    connection.execute(db.delete(User.__table__).where(User.__table__.c.id == user_id))

    assert count(connection, Assignment) == 1


def add_notification(connection, user_id, group_id, **changes):
    values = {"user_id": user_id, "group_id": group_id, "kind": "draw_done", "dedup_key": "draw_done:1"} | changes
    return insert(connection, Notification, **values)


def test_notification_defaults_for_core_insert(connection):
    user_id, group_id = add_user(connection), add_group(connection)
    notification_id = add_notification(connection, user_id, group_id)
    row = connection.execute(
        db.select(Notification.__table__).where(Notification.__table__.c.id == notification_id)
    ).one()
    assert (row.email_status, row.attempts, row.read_at, row.next_attempt_at) == ("pending", 0, None, None)
    assert row.created_at.tzinfo is not None


@pytest.mark.parametrize(
    "constraint, changes",
    [
        ("ck_notifications_kind", {"kind": "secret_pair"}),
        ("ck_notifications_email_status", {"email_status": "queued"}),
        ("ck_notifications_attempts", {"attempts": -1}),
    ],
)
def test_invalid_notification_is_rejected(connection, constraint, changes):
    user_id, group_id = add_user(connection), add_group(connection)
    assert_violation(connection, constraint, lambda: add_notification(connection, user_id, group_id, **changes))


def test_notification_is_deduplicated_per_user(connection):
    first_user, second_user, group_id = add_user(connection), add_user(connection), add_group(connection)
    add_notification(connection, first_user, group_id)
    add_notification(connection, second_user, group_id)
    assert_violation(
        connection, "uq_notifications_user_dedup_key", lambda: add_notification(connection, first_user, group_id)
    )


def test_notification_foreign_keys(connection):
    user_id, group_id = add_user(connection), add_group(connection)
    assert_violation(
        connection, "notifications_user_id_fkey", lambda: add_notification(connection, uuid.uuid4(), group_id)
    )
    assert_violation(
        connection, "notifications_group_id_fkey", lambda: add_notification(connection, user_id, uuid.uuid4())
    )


def test_deleting_user_deletes_notifications(connection):
    user_id = add_user(connection)
    add_notification(connection, user_id, add_group(connection))

    connection.execute(db.delete(User.__table__).where(User.__table__.c.id == user_id))

    assert count(connection, Notification) == 0


def add_item(connection, membership_id, **changes):
    return insert(connection, WishlistItem, **{"membership_id": membership_id, "title": "Кружка"} | changes)


def test_wishlist_item_defaults_and_optional_fields(connection, group):
    _, (member, _, _) = group
    full = {"title": "т" * 120, "description": "о" * 400, "product_url": "https://example.test/" + "a" * 479}
    ids = [add_item(connection, member), add_item(connection, member, **full)]

    table = WishlistItem.__table__
    rows = {row.id: row for row in connection.execute(db.select(table))}
    short, long = (rows[item_id] for item_id in ids)
    assert (short.title, short.description, short.product_url) == ("Кружка", None, None)
    assert {name: getattr(long, name) for name in full} == full
    assert short.created_at.tzinfo is not None


def test_created_at_of_wishlist_item_is_set_by_server(connection, group):
    _, (member, _, _) = group
    created_at = connection.execute(
        text(
            "INSERT INTO wishlist_items (id, membership_id, title)"
            " VALUES (gen_random_uuid(), :member, 'Кружка') RETURNING created_at"
        ),
        {"member": member},
    ).scalar_one()
    assert created_at == connection.scalar(text("SELECT now()"))


@pytest.mark.parametrize("column", ["membership_id", "title"])
def test_wishlist_item_requires_field(connection, group, column):
    _, (member, _, _) = group
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        insert(connection, WishlistItem, **{"membership_id": member, "title": "Кружка"} | {column: None})
    assert error.value.orig.diag.column_name == column


@pytest.mark.parametrize("column, length", [("title", 121), ("product_url", 501)])
def test_wishlist_item_length_limit(connection, group, column, length):
    _, (member, _, _) = group
    with pytest.raises(DataError), connection.begin_nested():
        add_item(connection, member, **{column: "a" * length})


def test_wishlist_item_foreign_key_and_index(connection):
    assert_violation(connection, "wishlist_items_membership_id_fkey", lambda: add_item(connection, uuid.uuid4()))

    inspector = inspect(connection)
    [key] = inspector.get_foreign_keys("wishlist_items")
    assert (key["constrained_columns"], key["referred_table"], key["options"]["ondelete"]) == (
        ["membership_id"],
        "memberships",
        "CASCADE",
    )
    [index] = inspector.get_indexes("wishlist_items")
    assert (index["name"], index["column_names"], index["unique"]) == (
        "ix_wishlist_items_membership_id",
        ["membership_id"],
        False,
    )


@pytest.mark.parametrize("through_orm", [True, False])
def test_deleting_member_deletes_only_its_wishlist(connection, group, through_orm):
    _, (first, second, _) = group
    add_item(connection, first)
    add_item(connection, first)
    kept = add_item(connection, second)

    if through_orm:
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            session.delete(session.get(Membership, first))
            session.commit()
    else:
        connection.execute(db.delete(Membership.__table__).where(Membership.__table__.c.id == first))

    assert list(connection.execute(db.select(WishlistItem.__table__.c.id)).scalars()) == [kept]


@pytest.fixture
def assignment(connection, group):
    group_id, (first, second, _) = group
    return add_assignment(connection, group_id, first, second)


def add_message(connection, conversation, **changes):
    values = {"assignment_id": conversation, "seq": 1, "sender_role": "giver", "body": "Привет"}
    return insert(connection, Message, **values | {"client_token": uuid.uuid4()} | changes)


def test_created_at_of_message_is_set_by_server(connection, assignment):
    created_at = connection.execute(
        text(
            "INSERT INTO messages (id, assignment_id, seq, sender_role, body, client_token)"
            " VALUES (gen_random_uuid(), :assignment, 1, 'receiver', 'Привет', gen_random_uuid()) RETURNING created_at"
        ),
        {"assignment": assignment},
    ).scalar_one()
    assert created_at == connection.scalar(text("SELECT now()"))


@pytest.mark.parametrize(
    "constraint, changes",
    [("ck_messages_seq", {"seq": 0}), ("ck_messages_sender_role", {"sender_role": "organizer"})],
)
def test_invalid_message_is_rejected(connection, assignment, constraint, changes):
    assert_violation(connection, constraint, lambda: add_message(connection, assignment, **changes))


@pytest.mark.parametrize("column", ["assignment_id", "seq", "sender_role", "body", "client_token"])
def test_message_requires_field(connection, assignment, column):
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        add_message(connection, assignment, **{column: None})
    assert error.value.orig.diag.column_name == column


def test_message_body_length_limit(connection, assignment):
    add_message(connection, assignment, body="я" * 1000)
    with pytest.raises(DataError), connection.begin_nested():
        add_message(connection, assignment, seq=2, body="я" * 1001)


def test_message_numbers_and_tokens_are_unique(connection, group, assignment):
    group_id, (_, second, third) = group
    other = add_assignment(connection, group_id, second, third)
    token = uuid.uuid4()
    add_message(connection, assignment, client_token=token)
    # Тот же номер и token допустимы в другой переписке, token — и у другой стороны
    add_message(connection, other, client_token=token)
    add_message(connection, assignment, seq=2, sender_role="receiver", client_token=token)

    assert_violation(connection, "uq_messages_assignment_seq", lambda: add_message(connection, assignment))
    repeat = {"seq": 3, "client_token": token}
    assert_violation(connection, "uq_messages_assignment_token", lambda: add_message(connection, assignment, **repeat))


def test_message_keeps_its_assignment(connection, assignment):
    assert_violation(connection, "messages_assignment_id_fkey", lambda: add_message(connection, uuid.uuid4()))
    add_message(connection, assignment)
    table = Assignment.__table__
    assert_violation(
        connection,
        "messages_assignment_id_fkey",
        lambda: connection.execute(db.delete(table).where(table.c.id == assignment)),
    )
