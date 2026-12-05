import itertools
import random
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select, text, update

from app.extensions import db
from app.models import Assignment, Exclusion, Group, Invitation, Membership, Notification, User, utc_now
from app.services import draw_service
from app.services import groups as group_service
from app.services.draw_service import (
    ANONYMIZED_NAME,
    NO_DISTRIBUTION,
    UNCHANGED_INPUTS,
    InvalidExclusion,
    add_exclusion,
    delete_exclusion,
    exclusions_view,
    recipient_view,
    run_draw,
)
from app.services.groups import (
    GroupConflictError,
    GroupForbiddenError,
    GroupNotFoundError,
    InviteInvalidError,
    create_invite,
    hash_invite_token,
    join_group_by_token,
    revoke_invite,
)
from app.services.notifications import add_notifications
from tests.conftest import add_group

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара", "Данияр", "Ерлан"]
needs_leave = pytest.mark.skipif(
    not hasattr(group_service, "leave_group"), reason="ожидает интеграции leave_group B (origin/main eab4e62)"
)


@pytest.fixture
def context(pg_app):
    with pg_app.app_context():
        yield


def count(model, *conditions) -> int:
    return db.session.scalar(select(func.count()).select_from(model).where(*conditions))


def assignments(group_id) -> dict:
    rows = db.session.execute(select(Assignment.giver_id, Assignment.receiver_id).where(Assignment.group_id == group_id))
    return dict(rows.all())


def notifications(kind: str) -> list[uuid.UUID]:
    return list(db.session.scalars(select(Notification.user_id).where(Notification.kind == kind)))


def add_pair(group, first: int, second: int) -> None:
    add_exclusion(group.id, group.users[0], str(group.members[first]), str(group.members[second]))


def fresh_group(group_id) -> Group:
    db.session.expire_all()
    return db.session.get(Group, group_id)


@pytest.mark.parametrize("size", [2, 3, 6])
def test_successful_draw(context, size):
    group = add_group(NAMES[:size])

    assert run_draw(group.id, group.users[0], random.Random(size)) is None

    pairs = assignments(group.id)
    assert set(pairs) == set(pairs.values()) == set(group.members)
    assert all(giver != receiver for giver, receiver in pairs.items())
    saved = fresh_group(group.id)
    assert (saved.status, saved.failed_inputs_hash) == ("DRAWN", None)
    assert saved.drawn_at is not None
    assert sorted(notifications("draw_done")) == sorted(group.users)


def test_draw_respects_exclusions(context):
    group = add_group(NAMES[:4])
    add_pair(group, 0, 1)
    add_pair(group, 2, 3)

    for seed in range(5):
        db.session.execute(text("DELETE FROM assignments"))
        db.session.execute(text("UPDATE groups SET status = 'OPEN'"))
        db.session.commit()
        assert run_draw(group.id, group.users[0], random.Random(seed)) is None
        forbidden = {frozenset(group.members[:2]), frozenset(group.members[2:])}
        assert all(frozenset(pair) not in forbidden for pair in assignments(group.id).items())


@pytest.mark.parametrize(
    "size, pairs, reason",
    [
        (1, [], "Для жеребьёвки нужно минимум 2 участника."),
        (3, [(0, 1), (0, 2)], "У участника «Алия» исключены все возможные получатели."),
        (4, [(0, 1), (0, 2), (1, 2)], NO_DISTRIBUTION),
    ],
)
def test_impossible_draw_keeps_group_open(context, size, pairs, reason):
    group = add_group(NAMES[:size])
    for first, second in pairs:
        add_pair(group, first, second)

    assert run_draw(group.id, group.users[0]) == reason

    saved = fresh_group(group.id)
    assert saved.status == "OPEN" and saved.drawn_at is None
    assert len(saved.failed_inputs_hash) == 64
    assert count(Assignment) == 0
    assert notifications("draw_impossible") == [group.users[0]]


def test_unchanged_inputs_are_rejected_without_new_notification(context, monkeypatch):
    group = add_group(NAMES[:3])
    add_pair(group, 0, 1)
    add_pair(group, 0, 2)
    run_draw(group.id, group.users[0])
    monkeypatch.setattr(draw_service, "draw_pairs", lambda *args: pytest.fail("draw_pairs не должен вызываться"))

    assert run_draw(group.id, group.users[0]) == UNCHANGED_INPUTS
    assert count(Notification) == 1


@pytest.mark.parametrize("change", ["delete exclusion", "new member"])
def test_changed_inputs_allow_retry(context, change):
    group = add_group(NAMES[:4])
    for other in (1, 2, 3):
        add_pair(group, 0, other)
    assert run_draw(group.id, group.users[0]) is not None

    if change == "delete exclusion":
        first, second = sorted([group.members[0], group.members[3]])
        exclusion_id = db.session.scalar(
            select(Exclusion.id).where(Exclusion.member_a_id == first, Exclusion.member_b_id == second)
        )
        delete_exclusion(group.id, group.users[0], exclusion_id)
    else:
        user = User(email="new@example.test", password_hash="hash", display_name="Новый")
        db.session.add(Membership(group_id=group.id, user=user))
        db.session.commit()

    assert run_draw(group.id, group.users[0]) is None
    saved = fresh_group(group.id)
    assert (saved.status, saved.failed_inputs_hash) == ("DRAWN", None)


def test_anonymized_member_is_not_drawn(context):
    group = add_group(NAMES[:3])
    anonymized = Membership(group_id=group.id)
    db.session.add(anonymized)
    db.session.commit()
    first, second = sorted([group.members[0], anonymized.id])
    db.session.add(Exclusion(group_id=group.id, member_a_id=first, member_b_id=second))
    db.session.commit()

    assert run_draw(group.id, group.users[0]) is None
    assert set(assignments(group.id)) == set(group.members)


def assert_nothing_saved(group) -> None:
    saved = fresh_group(group.id)
    assert (saved.status, saved.failed_inputs_hash) == ("OPEN", None)
    assert count(Assignment) == count(Notification) == 0


def test_failed_write_rolls_back(context, monkeypatch):
    group = add_group(NAMES[:3])

    def broken_notifications(*args):
        add_notifications(*args)
        raise RuntimeError("сбой записи")

    monkeypatch.setattr(draw_service, "add_notifications", broken_notifications)
    with pytest.raises(RuntimeError, match="сбой записи"):
        run_draw(group.id, group.users[0])
    assert_nothing_saved(group)


@pytest.mark.parametrize("broken", ["self", "excluded", "incomplete"])
def test_invalid_algorithm_result_is_not_saved(context, monkeypatch, broken):
    group = add_group(NAMES[:4])
    add_pair(group, 0, 1)
    a, b, c, d = group.members
    result = {
        "self": {a: c, b: d, c: c, d: b},
        "excluded": {a: b, b: c, c: d, d: a},
        "incomplete": {a: c, c: a, b: d},
    }[broken]
    monkeypatch.setattr(draw_service, "draw_pairs", lambda *args: result)

    with pytest.raises(RuntimeError):
        run_draw(group.id, group.users[0])
    assert_nothing_saved(group)


def test_value_error_is_not_treated_as_impossibility(context, monkeypatch):
    group = add_group(NAMES[:3])

    def broken_draw(*args):
        raise ValueError("ошибка входа")

    monkeypatch.setattr(draw_service, "draw_pairs", broken_draw)
    with pytest.raises(ValueError):
        run_draw(group.id, group.users[0])
    assert_nothing_saved(group)


def test_access_to_draw_and_exclusions(context):
    group = add_group(NAMES[:3])
    outsider = add_group(["Посторонний"]).users[0]
    member = group.users[1]
    actions = [
        lambda user: run_draw(group.id, user),
        lambda user: add_exclusion(group.id, user, str(group.members[1]), str(group.members[2])),
        lambda user: delete_exclusion(group.id, user, uuid.uuid4()),
        lambda user: exclusions_view(group.id, user),
    ]
    for action in actions:
        with pytest.raises(GroupNotFoundError):
            action(outsider)
        with pytest.raises(GroupForbiddenError):
            action(member)
    with pytest.raises(GroupNotFoundError):
        run_draw(uuid.uuid4(), group.users[0])


def test_drawn_group_rejects_changes(context):
    group = add_group(NAMES[:4])
    add_pair(group, 1, 2)
    exclusion_id = db.session.scalar(select(Exclusion.id))
    run_draw(group.id, group.users[0])

    with pytest.raises(GroupConflictError):
        run_draw(group.id, group.users[0])
    with pytest.raises(GroupConflictError):
        add_pair(group, 0, 1)
    with pytest.raises(GroupConflictError):
        delete_exclusion(group.id, group.users[0], exclusion_id)
    assert count(Assignment) == 4 and count(Exclusion) == 1
    assert exclusions_view(group.id, group.users[0])["can_edit"] is False


def test_exclusion_is_stored_ordered_and_unique(context):
    group = add_group(NAMES[:3])
    first, second = group.members[1], group.members[2]
    add_exclusion(group.id, group.users[0], str(max(first, second)), str(min(first, second)))

    stored = db.session.execute(select(Exclusion.member_a_id, Exclusion.member_b_id)).one()
    assert tuple(stored) == (min(first, second), max(first, second))
    for pair in [(first, second), (second, first)]:
        with pytest.raises(GroupConflictError):
            add_exclusion(group.id, group.users[0], str(pair[0]), str(pair[1]))

    view = exclusions_view(group.id, group.users[0])
    assert [(item["member_a_name"], item["member_b_name"]) for item in view["exclusions"]] in (
        [("Бекзат", "Вика")],
        [("Вика", "Бекзат")],
    )
    assert [member["display_name"] for member in view["members"]] == ["Алия", "Бекзат", "Вика"]
    assert view["can_edit"] is True


def test_invalid_exclusions_are_rejected(context):
    group = add_group(NAMES[:3])
    stranger = add_group(["Посторонний"]).members[0]
    anonymized = Membership(group_id=group.id)
    db.session.add(anonymized)
    db.session.commit()
    member = str(group.members[1])

    for other in [member, "не-uuid", "", str(stranger), str(anonymized.id), str(uuid.uuid4())]:
        with pytest.raises(InvalidExclusion):
            add_exclusion(group.id, group.users[0], member, other)
    assert count(Exclusion) == 0


def test_exclusion_of_another_group_cannot_be_deleted(context):
    group = add_group(NAMES[:3])
    other = add_group(NAMES[:2])
    add_pair(other, 0, 1)
    exclusion_id = db.session.scalar(select(Exclusion.id))

    with pytest.raises(GroupNotFoundError):
        delete_exclusion(group.id, group.users[0], exclusion_id)
    assert count(Exclusion) == 1


def test_notifications_are_deduplicated_inside_caller_transaction(context):
    group = add_group(NAMES[:2])
    first, second = group.users

    add_notifications([first, first, second], group.id, "draw_done", "key")
    add_notifications([first], group.id, "draw_done", "key")
    add_notifications([first], group.id, "draw_done", "other")
    assert count(Notification) == 3
    assert set(db.session.scalars(select(Notification.dedup_key))) == {"draw_done:key", "draw_done:other"}

    db.session.rollback()
    assert count(Notification) == 0


def test_notifications_do_not_reveal_assignments(context):
    group = add_group(NAMES[:4])
    run_draw(group.id, group.users[0])

    rows = db.session.execute(select(Notification.user_id, Notification.dedup_key)).all()
    assert {user for user, _ in rows} == set(group.users)
    assert {key for _, key in rows} == {f"draw_done:{group.id}"}


@contextmanager
def group_locked(group_id):
    # Внешняя транзакция держит блокировку, пока потоки не встанут в очередь
    with db.engine.connect() as connection:
        connection.execute(select(Group.id).where(Group.id == group_id).with_for_update())
        yield
        connection.rollback()


def start(app, action, *args) -> tuple[threading.Thread, dict]:
    result = {}

    def target():
        with app.app_context():
            try:
                result["value"] = action(*args)
            except Exception as error:
                result["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, result


def wait_for_lock_waiters(expected: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with db.engine.connect() as connection:
            waiting = connection.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
        if waiting == expected:
            return
        time.sleep(0.05)
    pytest.fail(f"ожидалось {expected} транзакций в очереди блокировки, есть {waiting}")


def run_queued(app, group_id, *actions) -> list[dict]:
    """Ставит действия в очередь за блокировкой группы в указанном порядке и ждет их завершения"""
    started = []
    with group_locked(group_id):
        for index, (action, *args) in enumerate(actions, start=1):
            started.append(start(app, action, *args))
            wait_for_lock_waiters(index)
    for thread, _ in started:
        thread.join(timeout=15)
        assert not thread.is_alive()
    db.session.expire_all()
    return [result for _, result in started]


def test_concurrent_draws_run_once(pg_app, context):
    group = add_group(NAMES[:3])

    draw = (run_draw, group.id, group.users[0])
    first, second = run_queued(pg_app, group.id, draw, draw)

    assert first == {"value": None}
    assert isinstance(second["error"], GroupConflictError)
    assert len(assignments(group.id)) == 3
    assert count(Notification) == 3


@pytest.fixture
def invitation(context):
    def create(group_id) -> tuple[str, uuid.UUID]:
        token = uuid.uuid4().hex
        user = User(email=f"{token}@example.test", password_hash="hash", display_name="Новый")
        expires_at = utc_now() + timedelta(days=1)
        db.session.add_all([user, Invitation(group_id=group_id, token_hash=hash_invite_token(token), expires_at=expires_at)])
        db.session.commit()
        return token, user.id

    return create


def test_join_before_draw_is_included(pg_app, invitation):
    group = add_group(NAMES[:3])
    token, user_id = invitation(group.id)

    joined, drawn = run_queued(
        pg_app, group.id, (join_group_by_token, token, user_id), (run_draw, group.id, group.users[0])
    )

    assert joined["value"] == (group.id, True) and drawn == {"value": None}
    new_member = db.session.scalar(select(Membership.id).where(Membership.user_id == user_id))
    assert set(assignments(group.id)) == set(group.members) | {new_member}


def test_join_after_draw_is_rejected(pg_app, invitation):
    group = add_group(NAMES[:3])
    token, user_id = invitation(group.id)

    drawn, joined = run_queued(
        pg_app, group.id, (run_draw, group.id, group.users[0]), (join_group_by_token, token, user_id)
    )

    assert drawn == {"value": None}
    assert isinstance(joined["error"], GroupConflictError)
    assert count(Membership, Membership.user_id == user_id) == 0
    assert set(assignments(group.id)) == set(group.members)


@pytest.mark.parametrize("change_invites", [revoke_invite, create_invite])
def test_join_after_invite_change_is_rejected(pg_app, invitation, change_invites):
    group = add_group(NAMES[:2])
    token, user_id = invitation(group.id)

    changed, joined = run_queued(
        pg_app, group.id, (change_invites, group.id, group.users[0]), (join_group_by_token, token, user_id)
    )

    assert "error" not in changed
    assert isinstance(joined["error"], InviteInvalidError)
    assert count(Membership, Membership.user_id == user_id) == 0


def test_exclusion_before_draw_is_respected(pg_app, context):
    # Без исключения у трех участников распределение есть, с ним — нет
    group = add_group(NAMES[:3])
    member_a, member_b = (str(member_id) for member_id in group.members[:2])

    added, drawn = run_queued(
        pg_app,
        group.id,
        (add_exclusion, group.id, group.users[0], member_a, member_b),
        (run_draw, group.id, group.users[0]),
    )

    assert added == {"value": None} and drawn == {"value": NO_DISTRIBUTION}
    assert fresh_group(group.id).status == "OPEN"
    assert count(Assignment) == 0


def test_exclusion_after_draw_is_rejected(pg_app, context):
    group = add_group(NAMES[:3])
    member_a, member_b = (str(member_id) for member_id in group.members[:2])

    drawn, added = run_queued(
        pg_app,
        group.id,
        (run_draw, group.id, group.users[0]),
        (add_exclusion, group.id, group.users[0], member_a, member_b),
    )

    assert drawn == {"value": None}
    assert isinstance(added["error"], GroupConflictError)
    assert count(Exclusion) == 0


def test_recipient_view_returns_exactly_own_data(context):
    group = add_group(NAMES[:4])
    for index, member_id in enumerate(group.members):
        values = {"preferences": f"Пожелание {index}", "unwanted_gifts": f"Не дарить {index}"}
        db.session.execute(update(Membership).where(Membership.id == member_id).values(values))
    db.session.commit()

    before = recipient_view(group.id, group.users[0])

    exchange_at = fresh_group(group.id).exchange_at
    common = {"id": group.id, "name": "Отдел", "budget": Decimal("5000.00"), "exchange_at": exchange_at}
    assert isinstance(before["budget"], Decimal) and isinstance(before["group"]["exchange_at"], datetime)
    assert before == {
        "group": common | {"status": "OPEN"},
        "budget": Decimal("5000.00"),
        "recipient": None,
        "wishlist": {"preferences": None, "unwanted_gifts": None, "items": []},
    }

    run_draw(group.id, group.users[0])
    pairs = assignments(group.id)
    for user_id, member_id in zip(group.users, group.members):
        receiver = group.members.index(pairs[member_id])
        assert recipient_view(group.id, user_id) == {
            "group": common | {"status": "DRAWN"},
            "budget": Decimal("5000.00"),
            "recipient": {"display_name": NAMES[receiver], "avatar_key": None},
            "wishlist": {
                "preferences": f"Пожелание {receiver}",
                "unwanted_gifts": f"Не дарить {receiver}",
                "items": [],
            },
        }


def test_anonymized_members_are_shown_without_names(context):
    group = add_group(NAMES[:4])
    add_pair(group, 1, 2)
    run_draw(group.id, group.users[0])
    giver_id = db.session.scalar(select(Assignment.giver_id).where(Assignment.receiver_id == group.members[1]))
    db.session.execute(update(Membership).where(Membership.id == group.members[1]).values(user_id=None))
    db.session.commit()

    [exclusion] = exclusions_view(group.id, group.users[0])["exclusions"]
    assert {exclusion["member_a_name"], exclusion["member_b_name"]} == {ANONYMIZED_NAME, "Вика"}
    giver_user = group.users[group.members.index(giver_id)]
    assert recipient_view(group.id, giver_user)["recipient"] == {"display_name": ANONYMIZED_NAME, "avatar_key": None}


def read_while_changing(app, number: int, change: tuple, read: tuple) -> tuple[object, bool]:
    """Выполняет read и сразу после его запроса с номером number коммитит change из другого соединения"""
    reader = threading.get_ident()
    executed = 0
    changes = []

    def after_statement(*args):
        nonlocal executed
        if threading.get_ident() != reader:
            return
        executed += 1
        if executed == number:
            thread, result = start(app, *change)
            thread.join(timeout=15)
            assert not thread.is_alive()
            changes.append(result)

    event.listen(db.engine, "after_cursor_execute", after_statement)
    try:
        value = read[0](*read[1:])
    finally:
        event.remove(db.engine, "after_cursor_execute", after_statement)
    db.session.rollback()
    assert all("error" not in result for result in changes)
    return value, bool(changes)


def join_and_exclude(group, token: str, user_id: uuid.UUID) -> None:
    join_group_by_token(token, user_id)
    member_id = db.session.scalar(select(Membership.id).where(Membership.user_id == user_id))
    add_exclusion(group.id, group.users[0], str(group.members[1]), str(member_id))


def test_exclusions_view_survives_concurrent_join(pg_app, invitation):
    # Изменение по очереди вклинивается после каждого запроса чтения
    seen = []
    for number in itertools.count(1):
        group = add_group(NAMES[:2])
        token, user_id = invitation(group.id)
        read = (exclusions_view, group.id, group.users[0])

        view, changed = read_while_changing(pg_app, number, (join_and_exclude, group, token, user_id), read)

        if not changed:
            break
        seen += [{item["member_a_name"], item["member_b_name"]} for item in view["exclusions"]]
    assert seen and all(pair == {"Бекзат", "Новый"} for pair in seen)


def test_recipient_view_is_one_snapshot_during_draw(pg_app, context):
    for number in itertools.count(1):
        group = add_group(NAMES[:2])
        change = (run_draw, group.id, group.users[0])

        view, changed = read_while_changing(pg_app, number, change, (recipient_view, group.id, group.users[1]))

        if not changed:
            break
        assert (view["group"]["status"] == "OPEN") == (view["recipient"] is None)
    assert number > 1


@needs_leave
def test_leave_before_draw_is_not_drawn(pg_app, context):
    group = add_group(NAMES[:3])
    add_pair(group, 1, 2)

    left, drawn = run_queued(
        pg_app, group.id, (group_service.leave_group, group.id, group.users[2]), (run_draw, group.id, group.users[0])
    )

    assert left == {"value": None} and drawn == {"value": None}
    assert set(assignments(group.id)) == set(group.members[:2])
    assert count(Exclusion) == 0
    assert sorted(notifications("draw_done")) == sorted(group.users[:2])


@needs_leave
def test_leave_after_draw_is_rejected(pg_app, context):
    group = add_group(NAMES[:3])

    drawn, left = run_queued(
        pg_app, group.id, (run_draw, group.id, group.users[0]), (group_service.leave_group, group.id, group.users[2])
    )

    assert drawn == {"value": None}
    assert isinstance(left["error"], GroupConflictError)
    assert set(assignments(group.id)) == set(group.members)
    assert count(Membership, Membership.group_id == group.id) == 3
