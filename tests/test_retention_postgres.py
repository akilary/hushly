import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from werkzeug.security import generate_password_hash

import worker
from app.extensions import db
from app.models import Assignment, Group, Message, Notification, User, utc_now
from app.services.account import delete_account
from app.services.chat import chat_view, read_messages, send_message
from app.services.lifecycle import ERASED_BODY, expired_group_ids, run_tick
from tests.test_draw_service import count
from tests.test_lifecycle_postgres import drawn, set_status, worker_logs  # noqa: F401

pytestmark = pytest.mark.integration

DAYS = timedelta(days=30)
MINUTE = timedelta(minutes=1)
SECRET_TEXT = "секретная подсказка 8731"


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def context(app):
    with app.app_context():
        yield


def say(group, index: int, channel: str, body: str) -> None:
    db.session.rollback()
    send_message(group.id, group.users[index], channel, body, str(uuid.uuid4()))


def talking_group():
    group = drawn()
    receiver = group.receiver[0]
    say(group, 0, "recipient", SECRET_TEXT)
    say(group, receiver, "santa", "ответ получателя")
    say(group, 1, "recipient", "другая пара")
    return group


def complete(group, completed_at) -> None:
    db.session.rollback()
    values = {"status": "COMPLETED", "completed_at": completed_at}
    db.session.execute(update(Group).where(Group.id == group.id).values(values))
    db.session.commit()


def bodies(group) -> list[str]:
    db.session.rollback()
    query = (
        select(Message.body)
        .join(Assignment, Assignment.id == Message.assignment_id)
        .where(Assignment.group_id == group.id)
        .order_by(Message.assignment_id, Message.seq)
    )
    return list(db.session.scalars(query))


def test_messages_stay_until_the_term_and_are_erased_at_its_boundary(context):
    group = talking_group()
    now = utc_now()
    complete(group, now - DAYS + MINUTE)

    assert run_tick(now) == 0
    assert SECRET_TEXT in bodies(group)
    assert expired_group_ids(now, 30) == []

    complete(group, now - DAYS)
    assert expired_group_ids(now, 30) == [group.id]
    assert run_tick(now) == 0

    assert bodies(group) == [ERASED_BODY] * 3


def test_term_comes_from_configuration(context, app):
    group = talking_group()
    now = utc_now()
    complete(group, now - 8 * timedelta(days=1))
    assert run_tick(now) == 0 and SECRET_TEXT in bodies(group)

    app.config["MESSAGE_RETENTION_DAYS"] = 7
    assert run_tick(now) == 0

    assert bodies(group) == [ERASED_BODY] * 3


def test_unfinished_groups_are_never_erased(context):
    group = talking_group()
    now = utc_now()
    for status in ("DRAWN", "EXCHANGE"):
        set_status(group.id, status)
        db.session.execute(update(Group).where(Group.id == group.id).values(completed_at=now - 5 * DAYS))
        db.session.commit()
        assert run_tick(now - 100 * DAYS) == 0
        assert SECRET_TEXT in bodies(group)


def test_the_rule_is_the_same_for_every_chat_regardless_of_account_deletion(context):
    group = talking_group()
    victim = group.users[3]
    db.session.execute(update(User).where(User.id == victim).values(password_hash=generate_password_hash("x" * 10)))
    db.session.commit()
    delete_account(victim, "x" * 10, None)
    now = utc_now()
    complete(group, now - DAYS)

    assert run_tick(now) == 0

    assert set(bodies(group)) == {ERASED_BODY}
    assert count(Message) == 3


def test_erasure_is_idempotent_and_keeps_rows_cursor_and_notifications(context):
    group = talking_group()
    before = db.session.execute(
        select(Message.id, Message.seq, Message.sender_role, Message.client_token, Message.created_at).order_by(
            Message.id
        )
    ).all()
    notifications = count(Notification)
    now = utc_now()
    complete(group, now - DAYS)
    last_seq = max(row.seq for row in before)

    assert run_tick(now) == 0
    after = db.session.execute(
        select(Message.id, Message.seq, Message.sender_role, Message.client_token, Message.created_at).order_by(
            Message.id
        )
    ).all()
    assert run_tick(now + MINUTE) == 0

    assert after == before
    assert count(Notification) == notifications
    assert expired_group_ids(now + MINUTE, 30) == []
    assert bodies(group) == [ERASED_BODY] * 3
    messages, has_more = read_messages(group.id, group.users[0], "recipient", after=last_seq)
    assert messages == [] and not has_more
    page = chat_view(group.id, group.users[group.receiver[0]], "santa")
    assert [item["body"] for item in page["messages"]] == [ERASED_BODY, ERASED_BODY]
    assert not page["can_send"]


def test_original_text_is_not_kept_elsewhere(context, worker_logs):  # noqa: F811
    group = talking_group()
    now = utc_now()
    complete(group, now - DAYS)
    worker_logs.set_level(logging.DEBUG)

    assert run_tick(now) == 0

    assert SECRET_TEXT not in worker_logs.text
    assert "переписка очищена (3)" in worker_logs.text
    leftovers = db.session.scalar(select(func.count()).select_from(Message).where(Message.body.contains("секретная")))
    assert leftovers == 0


def test_worker_pass_erases_expired_chats(app, monkeypatch):
    with app.app_context():
        group = talking_group()
        complete(group, utc_now() - DAYS - MINUTE)
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 0

    with app.app_context():
        assert bodies(group) == [ERASED_BODY] * 3
