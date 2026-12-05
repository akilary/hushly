import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from flask_login import current_user, login_user
from sqlalchemy import event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from app.extensions import db
from app.models import Group, Invitation, Membership, Message, Notification, User, WishlistItem, load_user

NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)


@pytest.fixture
def database(app):
    with app.app_context():
        # SQLite по умолчанию не проверяет внешние ключи
        event.listen(db.engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
        db.create_all()
        yield db


def user_fields(**changes) -> dict:
    return {"email": "anna@example.test", "password_hash": "hash", "display_name": "Анна"} | changes


def group_fields(**changes) -> dict:
    return {
        "name": "Отдел",
        "budget": Decimal("10000.50"),
        "draw_at": NOW,
        "exchange_at": NOW + timedelta(days=7),
    } | changes


def save(*objects):
    db.session.add_all(objects)
    db.session.commit()


def assert_rejected(*objects, match=None):
    with pytest.raises(IntegrityError, match=match):
        save(*objects)
    db.session.rollback()


@pytest.fixture
def member(database):
    membership = Membership(user=User(**user_fields()), group=Group(**group_fields()), role="organizer")
    save(membership)
    return membership


def test_models_are_registered_for_migrations(app):
    tables = app.extensions["migrate"].db.metadata.tables
    assert set(tables) == {
        "users",
        "groups",
        "memberships",
        "invitations",
        "exclusions",
        "assignments",
        "notifications",
        "wishlist_items",
        "messages",
    }


def test_postgresql_ddl_uses_agreed_types(app):
    ddl = "".join(
        str(CreateTable(table).compile(dialect=postgresql.dialect())) for table in db.metadata.sorted_tables
    )
    assert "id UUID NOT NULL" in ddl
    assert "budget NUMERIC(12, 2) NOT NULL" in ddl
    assert "TIMESTAMP WITHOUT TIME ZONE" not in ddl


@pytest.mark.parametrize(
    "model, column, server_default",
    [
        (User, "created_at", False),
        (Group, "created_at", True),
        (Membership, "joined_at", False),
        (Invitation, "created_at", True),
        (Notification, "created_at", True),
        (WishlistItem, "created_at", True),
        (Message, "created_at", True),
    ],
)
def test_postgresql_ddl_timestamp_defaults(model, column, server_default):
    ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
    default = " DEFAULT now()" if server_default else ""
    assert f"{column} TIMESTAMP WITH TIME ZONE{default} NOT NULL" in ddl


def test_created_at_is_filled_for_direct_sql_inserts(database):
    group_id = uuid.uuid4().hex
    db.session.execute(
        text(
            "INSERT INTO groups (id, name, budget, draw_at, exchange_at, auto_draw, status)"
            " VALUES (:id, 'Отдел', 100, :at, :at, false, 'OPEN')"
        ),
        {"id": group_id, "at": "2026-12-05 12:00:00"},
    )
    db.session.execute(
        text(
            "INSERT INTO invitations (id, group_id, token_hash, expires_at, active)"
            " VALUES (:id, :group_id, 'hash', :at, true)"
        ),
        {"id": uuid.uuid4().hex, "group_id": group_id, "at": "2026-12-05 12:00:00"},
    )

    assert db.session.scalar(db.select(Group.created_at))
    assert db.session.scalar(db.select(Invitation.created_at))


def test_models_are_saved_with_defaults_and_relations(member):
    invitation = Invitation(group=member.group, token_hash="a" * 64, expires_at=NOW)
    save(invitation)

    assert all(isinstance(item.id, uuid.UUID) for item in (member, member.user, member.group, invitation))
    assert member.user.memberships == [member]
    assert member.group.memberships == [member]
    assert member.group.invitations == [invitation]
    assert (member.group.status, member.group.auto_draw, member.status) == ("OPEN", False, "active")
    assert member.group.budget == Decimal("10000.50")
    assert member.group.drawn_at is None and member.group.completed_at is None
    assert member.group.failed_inputs_hash is None
    assert invitation.active is True
    assert member.user.created_at and member.group.created_at and member.joined_at and invitation.created_at


def test_wishlist_item_is_saved_with_required_fields_only(member):
    item = WishlistItem(membership_id=member.id, title="Кружка")
    save(item)
    assert isinstance(item.id, uuid.UUID) and item.created_at
    assert item.description is None and item.product_url is None


def test_notification_defaults(member):
    notification = Notification(user_id=member.user_id, group_id=member.group_id, kind="draw_done", dedup_key="k")
    save(notification)
    assert (notification.email_status, notification.attempts) == ("pending", 0)
    assert notification.read_at is None and notification.next_attempt_at is None
    assert isinstance(notification.id, uuid.UUID) and notification.created_at


def test_default_role_is_member(member):
    other = Membership(group=member.group, user=User(**user_fields(email="boris@example.test")))
    save(other)
    assert other.role == "member"


def test_email_is_normalized_and_unique(database):
    save(User(**user_fields(email="  Anna@Example.TEST ")))
    assert db.session.scalar(db.select(User.email)) == "anna@example.test"
    assert_rejected(User(**user_fields(email="ANNA@example.test")))


@pytest.mark.parametrize("email", ["Anna@example.test", " anna@example.test", "anna@example.test "])
def test_unnormalized_email_is_rejected_without_orm(database, email):
    with pytest.raises(IntegrityError, match="ck_users_email_normalized"):
        db.session.execute(db.insert(User.__table__).values(**user_fields(email=email)))


def test_membership_is_unique_per_group(member):
    assert_rejected(Membership(group_id=member.group_id, user_id=member.user_id))


def test_user_can_join_two_groups(member):
    save(Membership(user=member.user, group=Group(**group_fields())))
    assert len(member.user.memberships) == 2


def test_several_anonymized_memberships_are_allowed(member):
    save(Membership(group=member.group), Membership(group=member.group))
    assert len(member.group.memberships) == 3


def test_token_hash_is_unique(member):
    save(Invitation(group=member.group, token_hash="a" * 64, expires_at=NOW))
    assert_rejected(Invitation(group=member.group, token_hash="a" * 64, expires_at=NOW))


@pytest.mark.parametrize("field", ["email", "password_hash", "display_name"])
def test_user_required_fields(database, field):
    fields = user_fields()
    del fields[field]
    assert_rejected(User(**fields))


@pytest.mark.parametrize("field", ["name", "budget", "draw_at", "exchange_at"])
def test_group_required_fields(database, field):
    fields = group_fields()
    del fields[field]
    assert_rejected(Group(**fields))


def test_membership_requires_group(database):
    assert_rejected(Membership(user=User(**user_fields())))


@pytest.mark.parametrize("field", ["group_id", "token_hash", "expires_at"])
def test_invitation_required_fields(member, field):
    fields = {"group_id": member.group_id, "token_hash": "a" * 64, "expires_at": NOW}
    del fields[field]
    assert_rejected(Invitation(**fields))


@pytest.mark.parametrize(
    "changes, constraint",
    [
        ({"status": "open"}, "ck_groups_status"),
        ({"budget": Decimal("0")}, "ck_groups_budget_range"),
        ({"budget": Decimal("-1")}, "ck_groups_budget_range"),
        ({"budget": Decimal("10000000000")}, "ck_groups_budget_range"),
        ({"exchange_at": NOW - timedelta(days=1)}, "ck_groups_dates_order"),
    ],
)
def test_invalid_group_is_rejected(database, changes, constraint):
    assert_rejected(Group(**group_fields(**changes)), match=constraint)


def test_largest_budget_is_accepted(database):
    save(Group(**group_fields(budget=Decimal("9999999999.99"))))


@pytest.mark.parametrize("changes", [{"role": "admin"}, {"status": "left"}])
def test_invalid_membership_is_rejected(member, changes):
    assert_rejected(Membership(group_id=member.group_id, **changes))


def test_unknown_foreign_key_is_rejected(database):
    assert_rejected(Membership(group_id=uuid.uuid4()))


def delete_through_orm(parent):
    db.session.delete(parent)
    db.session.commit()


def delete_through_sql(parent):
    table = type(parent).__table__
    db.session.execute(db.delete(table).where(table.c.id == parent.id))


@pytest.mark.parametrize("delete", [delete_through_orm, delete_through_sql])
@pytest.mark.parametrize("parent", ["user", "group"])
def test_row_referenced_by_membership_cannot_be_deleted(member, parent, delete):
    target = getattr(member, parent)
    # Загруженная коллекция: именно в этом случае ORM мог бы обнулить внешние ключи
    assert target.memberships == [member]
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        delete(target)


@pytest.mark.parametrize("delete", [delete_through_orm, delete_through_sql])
def test_group_referenced_by_invitation_cannot_be_deleted(database, delete):
    invitation = Invitation(group=Group(**group_fields()), token_hash="a" * 64, expires_at=NOW)
    save(invitation)
    assert invitation.group.invitations == [invitation]
    with pytest.raises(IntegrityError, match="FOREIGN KEY"):
        delete(invitation.group)


def test_user_is_compatible_with_flask_login(app, member):
    user = member.user
    with app.test_request_context():
        assert login_user(user)
        assert current_user.is_authenticated
        assert current_user.get_id() == str(user.id)


def test_loader_returns_existing_user(member):
    assert load_user(str(member.user_id)) is member.user


@pytest.mark.parametrize("user_id", [str(uuid.uuid4()), "", "1", "not-a-uuid", None, 1, b"1", uuid.uuid4()])
def test_loader_returns_none_for_unknown_or_invalid_id(database, user_id):
    assert load_user(user_id) is None


@pytest.mark.parametrize(
    "stored_id, expected", [(None, "True"), (str(uuid.uuid4()), "False"), ("broken", "False"), (1, "False")]
)
def test_request_with_stored_session_id(app, member, stored_id, expected):
    app.add_url_rule("/whoami", "whoami", lambda: str(current_user.is_authenticated))
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = stored_id or str(member.user_id)

    response = client.get("/whoami")

    assert (response.status_code, response.text) == (200, expected)
