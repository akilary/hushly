import logging
import random
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.engine import make_url

import worker
from app.extensions import db
from app.models import Assignment, Group, Membership, Notification, User, utc_now
from app.services import draw_service, lifecycle
from app.services import chat as chat_service
from app.services import wishlists as wishlist_service
from app.services.draw_service import ANONYMIZED_NAME, run_draw
from app.services.groups import GroupConflictError, GroupNotFoundError, get_group_detail
from app.services.lifecycle import GiftStateError, advance_group, run_tick
from tests.conftest import add_group
from tests.test_draw_routes import CSRF_META, login, rendered
from tests.test_draw_service import add_pair, count, fresh_group, notifications, run_queued
from tests.test_wishlists_postgres import assert_group_unlocked, captured_transactions

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара"]
HOUR = timedelta(hours=1)
MINUTE = timedelta(minutes=1)


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def context(app):
    with app.app_context():
        yield


@pytest.fixture
def worker_logs(app, monkeypatch, caplog):
    # fileConfig в migrations/env.py отключает уже созданные логгеры тестового процесса
    for name in ("app.services.lifecycle", "worker"):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)
    caplog.set_level(logging.INFO)
    return caplog


def schedule(group_id, draw_at, exchange_at, auto_draw: bool = False) -> None:
    values = {"draw_at": draw_at, "exchange_at": exchange_at, "auto_draw": auto_draw}
    db.session.execute(update(Group).where(Group.id == group_id).values(values))
    db.session.commit()


def planned(names=NAMES, auto_draw: bool = False, exchange_in: timedelta = timedelta(days=10)):
    group = add_group(names)
    now = utc_now()
    schedule(group.id, now, now + exchange_in, auto_draw)
    group.now = now
    group.exchange_at = now + exchange_in
    return group


def drawn(names=NAMES, **options):
    group = planned(names, **options)
    assert run_draw(group.id, group.users[0], random.Random(7)) is None
    rows = db.session.execute(select(Assignment.giver_id, Assignment.receiver_id).where(Assignment.group_id == group.id))
    pairs = dict(rows.all())
    group.receiver = {index: group.members.index(pairs[member]) for index, member in enumerate(group.members)}
    group.giver = {receiver: giver for giver, receiver in group.receiver.items()}
    db.session.rollback()
    return group


def set_status(group_id, status: str) -> None:
    db.session.execute(update(Group).where(Group.id == group_id).values(status=status))
    db.session.commit()


def gift(group, giver: int) -> Assignment:
    db.session.rollback()
    query = select(Assignment).where(Assignment.giver_id == group.members[giver])
    return db.session.scalars(query.execution_options(populate_existing=True)).one()


def tick(moment) -> int:
    db.session.rollback()
    failed = run_tick(moment)
    db.session.expire_all()
    return failed


def test_auto_draw_runs_once_at_draw_time(context):
    group = planned(auto_draw=True)

    assert tick(group.now - MINUTE) == 0
    assert fresh_group(group.id).status == "OPEN"
    assert tick(group.now) == 0
    assert tick(group.now + MINUTE) == 0

    saved = fresh_group(group.id)
    assert saved.status == "DRAWN" and saved.drawn_at == group.now
    assert count(Assignment) == len(NAMES)
    assert sorted(notifications("draw_done")) == sorted(group.users)
    assert count(Notification) == len(NAMES)


def test_auto_draw_needs_the_flag_and_an_open_window(context):
    manual = planned()
    overdue = planned(auto_draw=True, exchange_in=HOUR)

    tick(overdue.exchange_at)

    assert fresh_group(manual.id).status == fresh_group(overdue.id).status == "OPEN"
    assert count(Assignment) == 0 and count(Notification) == 0


@pytest.mark.parametrize("size, pairs", [(1, []), (3, [(0, 1), (0, 2)])])
def test_failed_auto_draw_is_a_single_attempt(context, size, pairs):
    group = planned(NAMES[:size], auto_draw=True)
    for first, second in pairs:
        add_pair(group, first, second)

    assert tick(group.now) == 0
    # Изменение состава после неудачи само по себе жеребьевку не запускает
    newcomer = User(email="new@example.test", password_hash="hash", display_name="Новый")
    db.session.add(Membership(group_id=group.id, user=newcomer))
    db.session.commit()
    tick(group.now + MINUTE)

    saved = fresh_group(group.id)
    assert saved.status == "OPEN" and saved.auto_draw is False
    assert count(Assignment) == 0
    assert notifications("draw_impossible") == [group.users[0]]
    assert count(Notification) == 1
    assert run_draw(group.id, group.users[0]) is None


def test_auto_draw_after_the_same_manual_failure_adds_no_notification(context):
    group = planned(NAMES[:1], auto_draw=True)
    assert run_draw(group.id, group.users[0]) is not None

    tick(group.now)

    assert fresh_group(group.id).auto_draw is False
    assert count(Notification) == 1


def test_technical_failure_keeps_auto_draw_and_other_groups_proceed(context, monkeypatch, worker_logs):
    broken = planned(auto_draw=True, exchange_in=timedelta(days=2))
    healthy = planned(auto_draw=True, exchange_in=timedelta(days=3))
    original = draw_service.check_pairs

    def check(pairs, member_ids, exclusions):
        if set(member_ids) == set(broken.members):
            raise RuntimeError(f"пары {pairs}")
        original(pairs, member_ids, exclusions)

    monkeypatch.setattr(draw_service, "check_pairs", check)
    assert tick(healthy.now + MINUTE) == 1

    saved = fresh_group(broken.id)
    assert saved.status == "OPEN" and saved.auto_draw is True
    assert count(Assignment, Assignment.group_id == broken.id) == 0
    assert count(Notification, Notification.group_id == broken.id) == 0
    assert fresh_group(healthy.id).status == "DRAWN"
    assert f"группа {broken.id}: ошибка RuntimeError" in worker_logs.text
    assert f"группа {healthy.id}: drawn" in worker_logs.text
    assert not any(str(member) in worker_logs.text for member in broken.members + healthy.members)
    assert_group_unlocked(broken.id)


def test_group_passes_through_the_whole_cycle(context):
    group = drawn()
    exchange = group.exchange_at

    tick(exchange - 25 * HOUR)
    assert count(Notification, Notification.kind == "exchange_soon") == 0

    tick(exchange - 24 * HOUR)
    tick(exchange - HOUR)
    assert fresh_group(group.id).status == "DRAWN"
    assert sorted(notifications("exchange_soon")) == sorted(group.users)

    tick(exchange)
    assert fresh_group(group.id).status == "EXCHANGE"
    tick(exchange + 24 * HOUR - MINUTE)
    assert fresh_group(group.id).status == "EXCHANGE"

    tick(exchange + 24 * HOUR)
    tick(exchange + 48 * HOUR)
    saved = fresh_group(group.id)
    assert saved.status == "COMPLETED" and saved.completed_at == exchange + 24 * HOUR
    assert count(Notification, Notification.kind == "exchange_soon") == len(NAMES)
    assert count(Assignment, Assignment.received_at.is_not(None)) == 0


def test_missed_deadlines_complete_the_group_without_late_reminder(context):
    group = drawn()

    tick(group.exchange_at + timedelta(days=3))

    saved = fresh_group(group.id)
    assert saved.status == "COMPLETED" and saved.completed_at == group.exchange_at + timedelta(days=3)
    assert count(Notification, Notification.kind == "exchange_soon") == 0


def test_late_manual_draw_keeps_a_full_exchange_day(context):
    group = planned()
    now = utc_now()
    schedule(group.id, now - timedelta(days=5), now - timedelta(days=4))
    assert run_draw(group.id, group.users[0]) is None
    drawn_at = fresh_group(group.id).drawn_at

    tick(drawn_at + MINUTE)
    assert fresh_group(group.id).status == "EXCHANGE"
    tick(drawn_at + 24 * HOUR)
    assert fresh_group(group.id).status == "COMPLETED"


def test_anonymized_member_gets_no_reminder_and_does_not_stop_transitions(context):
    group = drawn()
    db.session.execute(update(Membership).where(Membership.id == group.members[2]).values(user_id=None))
    db.session.commit()

    tick(group.exchange_at - HOUR)
    tick(group.exchange_at)

    assert sorted(notifications("exchange_soon")) == sorted(u for i, u in enumerate(group.users) if i != 2)
    assert fresh_group(group.id).status == "EXCHANGE"


def test_concurrent_ticks_apply_a_transition_once(app, context):
    group = planned(auto_draw=True)
    step = (advance_group, group.id, group.now)

    first, second = run_queued(app, group.id, step, step)

    assert first == {"value": ["drawn"]} and second == {"value": []}
    assert count(Assignment) == len(NAMES) and count(Notification) == len(NAMES)


@pytest.mark.parametrize("manual_first", [True, False])
def test_tick_and_manual_draw_draw_once(app, context, manual_first):
    group = planned(auto_draw=True)
    manual = (run_draw, group.id, group.users[0])
    auto = (advance_group, group.id, group.now)

    results = run_queued(app, group.id, *((manual, auto) if manual_first else (auto, manual)))

    if manual_first:
        assert results == [{"value": None}, {"value": []}]
    else:
        assert results[0] == {"value": ["drawn"]} and isinstance(results[1]["error"], GroupConflictError)
    assert count(Assignment) == len(NAMES) and count(Notification) == len(NAMES)


def test_mark_queued_behind_completion_is_rejected(app, context):
    group = drawn()
    tick(group.exchange_at)
    complete = (advance_group, group.id, group.exchange_at + 24 * HOUR)
    mark = (lifecycle.set_received, group.id, group.users[0], "true")

    first, second = run_queued(app, group.id, complete, mark)

    assert first == {"value": ["completed"]}
    assert isinstance(second["error"], GroupConflictError)
    assert count(Assignment, Assignment.received_at.is_not(None)) == 0


@pytest.mark.parametrize(
    "status, allowed",
    [
        ("DRAWN", {"purchased"}),
        ("EXCHANGE", {"purchased", "received", "reveal"}),
        ("COMPLETED", {"reveal"}),
    ],
)
def test_actions_depend_on_status(context, status, allowed):
    group = drawn()
    set_status(group.id, status)
    user = group.users[0]
    actions = {
        "purchased": lambda: lifecycle.set_purchased(group.id, user, "true"),
        "received": lambda: lifecycle.set_received(group.id, user, "true"),
        "reveal": lambda: lifecycle.reveal(group.id, user),
    }

    for name, action in actions.items():
        db.session.rollback()
        if name in allowed:
            action()
        else:
            with pytest.raises(GroupConflictError):
                action()
        assert_group_unlocked(group.id)


def test_each_side_changes_only_its_own_mark(context):
    group = drawn()
    set_status(group.id, "EXCHANGE")
    me, user = 0, group.users[0]

    lifecycle.set_purchased(group.id, user, "true")
    lifecycle.set_received(group.id, user, "true")
    lifecycle.reveal(group.id, user)

    mine, incoming = gift(group, me), gift(group, group.giver[me])
    assert mine.purchased_at and mine.revealed_at and mine.received_at is None
    assert incoming.received_at and incoming.purchased_at is None and incoming.revealed_at is None
    assert count(Assignment, Assignment.purchased_at.is_not(None)) == 1
    assert count(Assignment, Assignment.received_at.is_not(None)) == 1
    assert count(Assignment, Assignment.revealed_at.is_not(None)) == 1


def test_repeat_keeps_time_and_mark_can_be_removed(context):
    group = drawn()
    user = group.users[0]
    lifecycle.set_purchased(group.id, user, "true")
    first = gift(group, 0).purchased_at

    lifecycle.set_purchased(group.id, user, "true")
    assert gift(group, 0).purchased_at == first
    lifecycle.set_purchased(group.id, user, "false")
    assert gift(group, 0).purchased_at is None
    with pytest.raises(GiftStateError):
        lifecycle.set_purchased(group.id, user, "yes")
    assert_group_unlocked(group.id)


def test_marks_require_own_assignment(context):
    group = drawn()
    open_group = planned()
    stranger = drawn().users[0]

    for group_id, user in ((group.id, stranger), (open_group.id, open_group.users[0]), (uuid.uuid4(), stranger)):
        db.session.rollback()
        with pytest.raises(GroupNotFoundError):
            lifecycle.set_purchased(group_id, user, "true")
        with pytest.raises(GroupNotFoundError):
            lifecycle.reveal(group_id, user)
    assert count(Assignment, Assignment.purchased_at.is_not(None)) == 0


def test_progress_has_only_aggregates(context):
    group = drawn()
    lifecycle.set_purchased(group.id, group.users[1], "true")

    view = lifecycle.progress_view(group.id, group.users[0])
    assert view["progress"] == {"total": 4, "purchased": 1, "received": 0, "revealed": 0}
    assert view["santa"] is None and view["my_purchased"] is False
    assert get_group_detail(group.id, group.users[0])["progress"] == view["progress"]


def test_open_group_has_empty_progress(context):
    group = planned()
    view = lifecycle.progress_view(group.id, group.users[1])
    assert view["progress"] == {"total": 0, "purchased": 0, "received": 0, "revealed": 0}
    assert not (view["has_assignment"] or view["can_purchase"] or view["can_receive"] or view["can_reveal"])


def test_santa_is_hidden_until_revealed_and_shown_only_to_the_receiver(app):
    with app.app_context():
        group = drawn()
        set_status(group.id, "EXCHANGE")
    santa, me = 0, group.receiver[0]
    client = login(app, group.users[me])
    pages = [f"/groups/{group.id}/progress", f"/groups/{group.id}/chats/santa"]
    # Имя Санты видно на странице группы в списке участников, поэтому проверяется контекст
    with rendered(app) as templates:
        for path in pages:
            assert client.get(path).status_code == 200
    contexts = dict(templates)
    assert contexts["progress/index.html"]["santa"] is None
    assert contexts["chat/index.html"]["santa_name"] is None
    if santa != group.receiver[me]:
        assert NAMES[santa] not in client.get(pages[1]).get_data(as_text=True)

    with app.app_context():
        lifecycle.reveal(group.id, group.users[santa])

    assert f"Тайный Санта: {NAMES[santa]}" in client.get(pages[1]).get_data(as_text=True)
    assert NAMES[santa] in client.get(pages[0]).get_data(as_text=True)
    for index, user in enumerate(group.users):
        with app.app_context():
            view = lifecycle.progress_view(group.id, user)
            chat = chat_service.chat_view(group.id, user, "santa")
        assert view["progress"]["revealed"] == 1
        if index != me:
            assert view["santa"] is None and chat["santa_name"] is None


def test_anonymized_santa_is_shown_without_name(context):
    group = drawn()
    set_status(group.id, "EXCHANGE")
    lifecycle.reveal(group.id, group.users[0])
    db.session.execute(update(Membership).where(Membership.id == group.members[0]).values(user_id=None))
    db.session.commit()

    view = lifecycle.progress_view(group.id, group.users[group.receiver[0]])
    assert view["santa"] == {"display_name": ANONYMIZED_NAME, "avatar_key": None}


def csrf(client) -> str:
    return CSRF_META.search(client.get("/groups/new").get_data(as_text=True)).group(1)


def post(client, group_id, path: str, **data):
    return client.post(f"/groups/{group_id}{path}", data={"csrf_token": csrf(client)} | data)


def test_marks_over_http(app):
    with app.app_context():
        group = drawn()
        stranger = drawn().users[0]
    client = login(app, group.users[0])

    recipient = client.get(f"/groups/{group.id}/recipient").get_data(as_text=True)
    assert f'action="/groups/{group.id}/gift/purchased"' in recipient
    response = post(client, group.id, "/gift/purchased", desired_state="true")
    assert response.status_code == 303 and response.headers["Location"] == f"/groups/{group.id}/progress"
    assert "Снять отметку о покупке" in client.get(response.headers["Location"]).get_data(as_text=True)

    early = post(client, group.id, "/gift/received", desired_state="true")
    assert early.status_code == 409 and "с даты вручения" in early.get_data(as_text=True)
    assert post(client, group.id, "/reveal").status_code == 409
    assert post(client, group.id, "/gift/purchased", desired_state="1").status_code == 422
    assert post(login(app, stranger), group.id, "/gift/purchased", desired_state="false").status_code == 404
    assert login(app, stranger).get(f"/groups/{group.id}/progress").status_code == 404

    with app.app_context():
        assert gift(group, 0).purchased_at is not None
        assert count(Assignment, Assignment.group_id == group.id, Assignment.received_at.is_not(None)) == 0


def test_write_starts_with_the_group_lock(app):
    with app.app_context():
        group = drawn()
    client = login(app, group.users[0])
    token = csrf(client)

    with app.app_context(), captured_transactions() as log:
        client.post(f"/groups/{group.id}/gift/purchased", data={"csrf_token": token, "desired_state": "true"})

    lock = next(index for index, entry in enumerate(log) if "FOR UPDATE" in entry)
    assert "FROM groups" in log[lock]
    assert log[lock - 1] in ("COMMIT", "ROLLBACK")


def test_progress_page_has_no_pairs_for_organizer(app):
    with app.app_context():
        group = drawn()
    client = login(app, group.users[0])

    with rendered(app) as templates:
        assert client.get(f"/groups/{group.id}/progress").status_code == 200

    context = dict(templates)["progress/index.html"]
    assert set(context["progress"]) == {"total", "purchased", "received", "revealed"}
    page = client.get(f"/groups/{group.id}/progress").get_data(as_text=True)
    assert not any(name in page for name in NAMES[1:])
    assert not any(str(member) in page for member in group.members)


def test_completed_group_is_read_only(app):
    with app.app_context():
        group = drawn()
        tick(group.exchange_at + 48 * HOUR)
    client = login(app, group.users[0])

    wishlist = post(client, group.id, "/wishlist/items", title="Книга")
    chat = post(client, group.id, "/chats/recipient/messages", body="Привет", client_token=str(uuid.uuid4()))

    assert wishlist.status_code == chat.status_code == 409
    for path in ("/wishlist", "/recipient", "/chats", "/chats/santa", "/progress", ""):
        assert client.get(f"/groups/{group.id}{path}").status_code == 200
    recipient = client.get(f"/groups/{group.id}/recipient").get_data(as_text=True)
    assert "/gift/purchased" not in recipient and f'action="/groups/{group.id}/reveal"' in recipient
    with app.app_context(), pytest.raises(GroupConflictError):
        wishlist_service.add_item(group.id, group.users[0], "Книга", "", "")


def test_worker_single_pass(app, monkeypatch, worker_logs):
    with app.app_context():
        group = planned(auto_draw=True)
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 0

    with app.app_context():
        assert fresh_group(group.id).status == "DRAWN"
    password = make_url(app.config["SQLALCHEMY_DATABASE_URI"]).password
    assert "база данных:" in worker_logs.text
    assert not password or password not in worker_logs.text
