import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

import worker
from app.extensions import db
from app.models import Group, Membership, Notification, User, utc_now
from app.services import notifications as service
from app.services.chat import send_message
from app.services.draw_service import run_draw
from app.services.lifecycle import run_tick
from tests.conftest import add_group
from tests.test_draw_routes import CSRF_META, login, rendered
from tests.test_draw_service import count, fresh_group
from tests.test_lifecycle_postgres import HOUR, drawn, planned, worker_logs  # noqa: F401
from tests.test_wishlists_postgres import captured_sql

pytestmark = pytest.mark.integration

MINUTE = timedelta(minutes=1)


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def context(app):
    with app.app_context():
        yield


class Outbox:
    def __init__(self, fail: bool = False):
        self.letters = []
        self.fail = fail

    def __call__(self, message):
        if self.fail:
            raise ConnectionError(f"не принят адрес {message['To']}")
        self.letters.append(message)


def deliver(outbox, now=None) -> int:
    db.session.rollback()
    return service.deliver_emails(outbox, "hushly@example.test", "http://127.0.0.1:5000", now or utc_now())


def rows(**filters) -> list[Notification]:
    db.session.rollback()
    query = select(Notification).filter_by(**filters).order_by(Notification.created_at, Notification.id)
    return list(db.session.scalars(query.execution_options(populate_existing=True)))


def email_of(user_id) -> str:
    return db.session.scalar(select(User.email).where(User.id == user_id))


def say(group, index: int, channel: str, body: str) -> None:
    db.session.rollback()
    send_message(group.id, group.users[index], channel, body, str(uuid.uuid4()))


def csrf(client) -> str:
    return CSRF_META.search(client.get("/groups/new").get_data(as_text=True)).group(1)


def test_each_user_sees_only_own_notifications_without_names(app):
    with app.app_context():
        group = drawn()
        say(group, 0, "recipient", "секретный текст")
        receiver = group.receiver[0]
        own = {row.id for row in rows(user_id=group.users[receiver])}
    client = login(app, group.users[receiver])

    with rendered(app) as templates:
        page = client.get("/notifications").get_data(as_text=True)
    context = dict(templates)["notifications/index.html"]

    assert {item["id"] for item in context["notifications"]} == own and len(own) == 2
    assert "Новое сообщение от вашего Тайного Санты в группе «Отдел»" in page
    assert f'href="/groups/{group.id}/chats/santa"' in page
    assert f'href="/groups/{group.id}/recipient"' in page
    assert "секретный текст" not in page
    for item in context["notifications"]:
        assert not any(name in item["message"] for name in ("Алия", "Бекзат", "Вика", "Гульнара"))


def test_reading_changes_only_own_notifications(app):
    with app.app_context():
        group = drawn()
        say(group, 0, "recipient", "первое")
        receiver = group.receiver[0]
        mine = [row.id for row in rows(user_id=group.users[receiver])]
        foreign = rows(user_id=group.users[(receiver + 1) % 4])[0].id
    client = login(app, group.users[receiver])
    token = csrf(client)

    assert 'aria-label="Непрочитанных: 2"' in client.get("/groups").get_data(as_text=True)
    assert client.post(f"/notifications/{foreign}/read", data={"csrf_token": token}).status_code == 404
    assert client.post(f"/notifications/{uuid.uuid4()}/read", data={"csrf_token": token}).status_code == 404
    response = client.post(f"/notifications/{mine[0]}/read", data={"csrf_token": token, "filter": "unread"})
    assert response.status_code == 303 and response.headers["Location"] == "/notifications?filter=unread"

    with app.app_context():
        first_read = rows(id=mine[0])[0].read_at
        assert first_read and rows(id=foreign)[0].read_at is None
    client.post(f"/notifications/{mine[0]}/read", data={"csrf_token": token})
    assert client.post("/notifications/read-all", data={"csrf_token": token, "filter": "//evil"}).headers[
        "Location"
    ] == "/notifications?filter=all"
    assert "Новых уведомлений нет" in client.get("/notifications?filter=unread").get_data(as_text=True)

    with app.app_context():
        assert rows(id=mine[0])[0].read_at == first_read
        assert count(Notification, Notification.read_at.is_(None)) == count(Notification) - 2


def test_htmx_fragments_do_not_count_notifications(app):
    with app.app_context():
        group = drawn()
    client = login(app, group.users[0])

    with app.app_context(), captured_sql() as statements:
        client.get(f"/groups/{group.id}/chats/santa/messages?after=0", headers={"HX-Request": "true"})

    assert not any("FROM notifications" in statement for statement in statements)


def test_notification_of_a_former_member_has_no_link(context):
    group = add_group(["Алия", "Бекзат"])
    service.add_notifications([group.users[1]], group.id, "draw_done", "old")
    db.session.execute(update(Membership).where(Membership.id == group.members[1]).values(user_id=None))
    db.session.commit()

    [item] = service.notifications_view(group.users[1], only_unread=False)["notifications"]
    assert item["url"] is None


def test_letters_are_sent_once_after_commit(context):
    group = drawn()
    outbox = Outbox()

    assert deliver(outbox) == 0
    assert deliver(outbox) == 0

    assert sorted(letter["To"] for letter in outbox.letters) == sorted(email_of(user) for user in group.users)
    assert {letter["Subject"] for letter in outbox.letters} == {"Hushly: жеребьёвка проведена"}
    assert f"/groups/{group.id}/recipient" in outbox.letters[0].get_content()
    assert {row.email_status for row in rows()} == {"sent"}


def test_messages_of_one_chat_are_grouped_into_one_letter(context):
    group = drawn()
    deliver(Outbox())
    for number in range(3):
        say(group, 0, "recipient", f"сообщение {number}")
    say(group, group.receiver[0], "santa", "ответ")
    outbox = Outbox()

    deliver(outbox)

    texts = {letter["To"]: letter.get_content() for letter in outbox.letters}
    assert len(outbox.letters) == 2
    assert "Новых сообщений: 3." in texts[email_of(group.users[group.receiver[0]])]
    assert "от вашего получателя" in texts[email_of(group.users[0])]
    assert not any("сообщение 0" in text or "ответ" in text for text in texts.values())


def test_failed_letter_is_retried_with_pauses_and_then_abandoned(context, worker_logs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(logging.getLogger("app.services.notifications"), "disabled", False)
    group = add_group(["Алия"])
    service.add_notifications(group.users, group.id, "draw_done", "key")
    db.session.commit()
    broken = Outbox(fail=True)
    start = utc_now()

    assert deliver(broken, start) == 1
    assert deliver(broken, start + MINUTE) == 0
    [row] = rows()
    assert (row.email_status, row.attempts, row.next_attempt_at) == ("pending", 1, start + 5 * MINUTE)

    moment = start
    for pause in service.RETRY_DELAYS:
        moment += pause
        assert deliver(broken, moment) == 1
    [row] = rows()
    assert (row.email_status, row.attempts, row.next_attempt_at) == ("failed", service.MAX_ATTEMPTS, None)
    assert deliver(Outbox(), moment + 10 * HOUR) == 0
    assert "ConnectionError" in worker_logs.text and "@example.test" not in worker_logs.text


def test_a_pass_stops_when_the_server_keeps_failing(context):
    drawn()

    assert deliver(Outbox(fail=True)) == service.MAX_FAILURES_IN_ROW
    assert count(Notification, Notification.attempts == 0) == 1


def test_outdated_events_are_not_sent(context):
    group = drawn()
    deliver(Outbox())
    run_tick(group.exchange_at - HOUR)
    assert len(rows(kind="exchange_soon")) == 4
    outbox = Outbox()

    deliver(outbox, group.exchange_at)

    assert outbox.letters == []
    assert {row.email_status for row in rows(kind="exchange_soon")} == {"failed"}

    old = add_group(["Алия"])
    service.add_notifications(old.users, old.id, "draw_done", "old")
    db.session.commit()
    deliver(outbox, utc_now() + service.MAX_MAIL_AGE + HOUR)
    assert outbox.letters == []


def test_reminder_letter_names_the_date(context):
    group = drawn(exchange_in=timedelta(hours=20))
    deliver(Outbox())
    run_tick(utc_now())
    outbox = Outbox()

    deliver(outbox)

    assert len(outbox.letters) == 4
    assert "Скоро вручение подарков" in outbox.letters[0].get_content()


def test_row_claimed_by_another_worker_is_skipped(app, context):
    group = add_group(["Алия", "Бекзат"])
    service.add_notifications(group.users, group.id, "draw_done", "key")
    db.session.commit()
    locked = rows()[0]
    outbox = Outbox()

    with db.engine.connect() as other:
        other.execute(select(Notification.id).where(Notification.id == locked.id).with_for_update())
        deliver(outbox)
        other.rollback()

    assert [letter["To"] for letter in outbox.letters] == [email_of(next(u for u in group.users if u != locked.user_id))]


def test_letter_is_claimed_before_sending(context):
    group = add_group(["Алия"])
    service.add_notifications(group.users, group.id, "draw_done", "key")
    db.session.commit()
    second = Outbox()

    def send(message):
        # Второй проход во время отправки не должен взять то же письмо
        with db.engine.connect() as other:
            row = other.execute(select(Notification.attempts, Notification.next_attempt_at)).one()
        assert row.attempts == 1 and row.next_attempt_at is not None

    assert deliver(send) == 0
    deliver(second)
    assert second.letters == []


def test_worker_pass_creates_and_delivers(app, monkeypatch, tmp_path):
    with app.app_context():
        planned(auto_draw=True)
    settings = {"MAIL_TRANSPORT": "file", "MAIL_FROM": "hushly@example.test", "MAIL_OUTBOX_DIR": str(tmp_path)}
    app.config.update(settings)
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 0

    assert len(list(tmp_path.glob("*.eml"))) == 4


def test_without_mail_settings_notifications_stay_pending(app, monkeypatch):
    with app.app_context():
        group = add_group(["Алия", "Бекзат"])
        run_draw(group.id, group.users[0])
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 0

    with app.app_context():
        assert {(row.email_status, row.attempts) for row in rows()} == {("pending", 0)}


def broken_mail_settings(tmp_path) -> dict:
    # Вместо каталога почты лежит обычный файл: mkdir падает с FileExistsError
    blocker = tmp_path / "blocker"
    blocker.write_text("файл")
    return {"MAIL_TRANSPORT": "file", "MAIL_FROM": "hushly@example.test", "MAIL_OUTBOX_DIR": str(blocker)}


def test_broken_mail_transport_does_not_block_auto_draw(app, monkeypatch, tmp_path, worker_logs):  # noqa: F811
    with app.app_context():
        group = planned(auto_draw=True)
    app.config.update(broken_mail_settings(tmp_path))
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 1

    with app.app_context():
        assert fresh_group(group.id).status == "DRAWN"
        assert {(row.email_status, row.attempts) for row in rows()} == {("pending", 0)}
        assert len(rows()) == 4
    assert "рассылка не выполнена: FileExistsError" in worker_logs.text
    assert str(tmp_path) not in worker_logs.text


def test_lifecycle_transitions_continue_and_delivery_resumes_after_repair(app, monkeypatch, tmp_path):
    with app.app_context():
        group = planned(auto_draw=True, exchange_in=timedelta(days=10))
    settings = broken_mail_settings(tmp_path)
    app.config.update(settings)
    monkeypatch.setattr(worker, "create_app", lambda: app)
    assert worker.main(["--once"]) == 1

    with app.app_context():
        db.session.execute(update(Group).where(Group.id == group.id).values(draw_at=utc_now() - 2 * HOUR, exchange_at=utc_now() - HOUR))
        db.session.commit()
    assert worker.main(["--once"]) == 1
    with app.app_context():
        assert fresh_group(group.id).status == "EXCHANGE"
        assert {row.email_status for row in rows()} == {"pending"}

    outbox = tmp_path / "outbox"
    app.config["MAIL_OUTBOX_DIR"] = str(outbox)
    assert worker.main(["--once"]) == 0

    assert len(list(outbox.glob("*.eml"))) >= 4
    with app.app_context():
        assert {row.email_status for row in rows()} == {"sent"}


def test_smtp_configuration_error_is_isolated_and_logged_without_secrets(app, monkeypatch, worker_logs):  # noqa: F811
    with app.app_context():
        group = planned(auto_draw=True)
    app.config.update(MAIL_TRANSPORT="smtp", MAIL_FROM="hushly@example.test", SMTP_HOST="", SMTP_PASSWORD="s3cret")
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 1

    with app.app_context():
        assert fresh_group(group.id).status == "DRAWN"
    assert "s3cret" not in worker_logs.text and "@example.test" not in worker_logs.text


def test_unknown_mail_transport_value_is_not_logged(app, monkeypatch, worker_logs):  # noqa: F811
    with app.app_context():
        group = planned(auto_draw=True)
    secret = "synthetic-config-secret"
    app.config.update(MAIL_TRANSPORT=secret, MAIL_FROM="hushly@example.test")
    monkeypatch.setattr(worker, "create_app", lambda: app)

    assert worker.main(["--once"]) == 1

    with app.app_context():
        assert fresh_group(group.id).status == "DRAWN"
        assert {(row.email_status, row.attempts) for row in rows()} == {("pending", 0)}
    assert secret not in worker_logs.text
    assert "почта: неизвестный транспорт" in worker_logs.text
    assert "рассылка не выполнена: ConfigError" in worker_logs.text
