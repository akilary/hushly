import html
import random
import re
import uuid

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import Assignment, Message, Notification
from app.services import chat as service
from app.services.draw_service import run_draw
from app.services.groups import GroupConflictError, GroupNotFoundError
from tests.conftest import add_group
from tests.test_draw_routes import CSRF_META, login, rendered
from tests.test_draw_service import run_queued
from tests.test_wishlists_postgres import (
    anonymize,
    assert_group_unlocked,
    captured_sql,
    captured_transactions,
    change_group_status,
    set_status,
)

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара"]
CHANNELS = ["recipient", "santa"]
HTMX = {"HX-Request": "true"}
SEQUENCE = re.compile(r"Сообщение (\d+)<")
FIELD = {name: re.compile(rf'name="{name}" value="([^"]*)"') for name in ("client_token", "csrf_token")}
TEXTAREA = re.compile(r"<textarea.*?>\n(.*?)</textarea>", re.DOTALL)


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def context(app):
    with app.app_context():
        yield


def make_drawn(names: list[str]):
    group = add_group(names)
    assert run_draw(group.id, group.users[0], random.Random(7)) is None
    pairs = dict(db.session.execute(select(Assignment.giver_id, Assignment.receiver_id)).all())
    # receiver[i] — индекс получателя участника i, giver[i] — индекс его Санты
    group.receiver = {index: group.members.index(pairs[member]) for index, member in enumerate(group.members)}
    group.giver = {receiver: giver for giver, receiver in group.receiver.items()}
    db.session.rollback()
    return group


@pytest.fixture
def group(app):
    with app.app_context():
        return make_drawn(NAMES)


def url(group_id, channel: str = "recipient", suffix: str = "") -> str:
    return f"/groups/{group_id}/chats/{channel}{suffix}"


def csrf(client) -> str:
    return CSRF_META.search(client.get("/groups/new").get_data(as_text=True)).group(1)


def send(client, group_id, channel: str, body: str, token=None, htmx: bool = True):
    data = {"csrf_token": csrf(client), "body": body, "client_token": str(token or uuid.uuid4())}
    return client.post(url(group_id, channel, "/messages"), data=data, headers=HTMX if htmx else {})


def poll(client, group_id, channel: str, query: str):
    return client.get(url(group_id, channel, f"/messages?{query}"), headers=HTMX)


def page(client, group_id, channel: str = "recipient") -> str:
    response = client.get(url(group_id, channel))
    assert response.status_code == 200
    return response.get_data(as_text=True)


def stored() -> list[tuple]:
    db.session.rollback()
    query = select(Message.seq, Message.sender_role, Message.body).order_by(Message.assignment_id, Message.seq)
    return [tuple(row) for row in db.session.execute(query)]


def message_notifications() -> list[Notification]:
    db.session.rollback()
    query = select(Notification).where(Notification.kind == "message").order_by(Notification.created_at)
    return list(db.session.scalars(query))


def put_messages(group, index: int, count: int) -> None:
    assignment_id = db.session.scalar(select(Assignment.id).where(Assignment.giver_id == group.members[index]))
    db.session.add_all(
        Message(
            assignment_id=assignment_id,
            seq=number,
            sender_role="giver",
            body=f"Сообщение {number}",
            client_token=uuid.uuid4(),
        )
        for number in range(1, count + 1)
    )
    db.session.commit()


def numbers(text: str) -> list[int]:
    return [int(value) for value in SEQUENCE.findall(text)]


def next_url(text: str, element: str) -> str | None:
    found = re.search(rf'id="{element}".*?hx-get="([^"]+)"', text, re.DOTALL)
    return html.unescape(found.group(1)) if found else None


def test_both_sides_talk_through_their_channels(app, group):
    giver, receiver = 0, group.receiver[0]
    giver_client = login(app, group.users[giver])
    receiver_client = login(app, group.users[receiver])

    assert send(giver_client, group.id, "recipient", "Какой размер носишь?").status_code == 200
    seen = poll(receiver_client, group.id, "santa", "after=0").get_data(as_text=True)
    assert "Какой размер носишь?" in seen
    assert "Тайный Санта ·" in seen and "justify-start" in seen

    assert send(receiver_client, group.id, "santa", "Сорок второй").status_code == 200
    answer = poll(giver_client, group.id, "recipient", "after=1").get_data(as_text=True)
    assert "Сорок второй" in answer and "Какой размер" not in answer
    assert "Получатель ·" in answer

    own = page(giver_client, group.id)
    assert own.index("Какой размер носишь?") < own.index("Сорок второй")
    assert f"Получатель: {NAMES[receiver]}" in own
    assert 'class="flex justify-end"' in own and 'class="flex justify-start"' in own
    with app.app_context():
        assert stored() == [(1, "giver", "Какой размер носишь?"), (2, "receiver", "Сорок второй")]


def test_page_shows_both_channels_and_polls_every_five_seconds(app, group):
    client = login(app, group.users[0])
    text = page(client, group.id)

    assert f'href="{url(group.id, "recipient")}"' in text and f'href="{url(group.id, "santa")}"' in text
    assert next_url(text, "chat-poll") == url(group.id, "recipient", "/messages?after=0")
    assert "every 5s [document.visibilityState === 'visible']" in text
    assert 'hx-sync="this:queue last"' in text
    assert 'id="chat-older"' not in text
    # Страница без канала открывает переписку с получателем
    short = client.get(f"/groups/{group.id}/chats").get_data(as_text=True)
    assert f"Получатель: {NAMES[group.receiver[0]]}" in short


def test_mutual_pair_keeps_two_independent_conversations(app):
    with app.app_context():
        pair = make_drawn(NAMES[:2])
    first, second = (login(app, user_id) for user_id in pair.users)

    send(first, pair.id, "recipient", "Первый как даритель")
    send(second, pair.id, "recipient", "Второй как даритель")

    assert "Первый как даритель" in page(second, pair.id, "santa")
    assert "Первый как даритель" not in page(second, pair.id, "recipient")
    assert "Второй как даритель" in page(first, pair.id, "santa")
    assert "Второй как даритель" not in page(first, pair.id, "recipient")
    with app.app_context():
        assert sorted(stored()) == [(1, "giver", "Второй как даритель"), (1, "giver", "Первый как даритель")]


@pytest.mark.parametrize("receiver", range(4))
def test_santa_channel_never_identifies_the_giver(app, group, receiver):
    giver = group.giver[receiver]
    with app.app_context():
        for number in range(1, 52):
            service.send_message(group.id, group.users[giver], "recipient", f"Сообщение {number}", str(uuid.uuid4()))
    client = login(app, group.users[receiver])
    with rendered(app) as templates:
        full = client.get(url(group.id, "santa"))
    reply = send(client, group.id, "santa", "Ответ")
    rejected = send(client, group.id, "santa", "")
    responses = [
        full,
        poll(client, group.id, "santa", "after=0"),
        poll(client, group.id, "santa", "before=3"),
        reply,
        rejected,
        send(client, group.id, "santa", "", htmx=False),
        poll(client, group.id, "santa", "after=oops"),
    ]
    exposed = "".join(f"{item.get_data(as_text=True)}{item.headers}" for item in responses)

    [context] = [context for name, context in templates if name == "chat/index.html"]
    assert context["recipient_name"] is None
    assert set(context["messages"][0]) == {"seq", "is_mine", "body", "created_at", "created_iso"}
    with app.app_context():
        hidden = [str(value) for value in db.session.scalars(select(Assignment.id))]
        hidden += [str(value) for value in db.session.scalars(select(Message.id))]
        hidden += [str(value) for value in group.members]
        hidden += [str(value) for index, value in enumerate(group.users) if index != receiver]
        hidden += [name for index, name in enumerate(NAMES) if index != receiver]
        keys = [item.dedup_key for item in message_notifications() if item.user_id == group.users[receiver]]
    assert [value for value in hidden if value in exposed] == []
    assert "@example.test" not in exposed
    # В уведомлении получателя только канал и случайный id сообщения
    assert keys and all(re.fullmatch(r"message:santa:[0-9a-f-]{36}", key) for key in keys)


def test_organizer_sees_only_own_conversations(app, group):
    organizer = 0
    others = [index for index in range(4) if organizer not in (index, group.receiver[index])]
    giver = others[0]
    send(login(app, group.users[giver]), group.id, "recipient", "Чужой секрет")
    client = login(app, group.users[organizer])

    for channel in CHANNELS:
        assert "Чужой секрет" not in page(client, group.id, channel)
        assert poll(client, group.id, channel, "after=0").status_code == 204


def test_outsiders_get_404_everywhere(app, group):
    with app.app_context():
        other = make_drawn(["Посторонний", "Сосед"])
    client = login(app, other.users[0])

    for group_id in (group.id, uuid.uuid4()):
        assert client.get(f"/groups/{group_id}/chats").status_code == 404
        for channel in CHANNELS:
            assert client.get(url(group_id, channel)).status_code == 404
            assert poll(client, group_id, channel, "after=0").status_code == 404
            assert poll(client, group_id, channel, "before=5").status_code == 404
            assert send(client, group_id, channel, "Чужое").status_code == 404
    assert send(client, group.id, "recipient", "Чужое", htmx=False).status_code == 404
    with app.app_context():
        assert stored() == []
        assert message_notifications() == []


def test_message_is_not_sent_without_csrf_token(app, group):
    client = login(app, group.users[0])
    data = {"body": "Без токена", "client_token": str(uuid.uuid4())}

    assert client.post(url(group.id, "recipient", "/messages"), data=data, headers=HTMX).status_code == 400
    with app.app_context():
        assert stored() == []


def test_open_group_has_only_a_stub(app):
    with app.app_context():
        group = add_group(NAMES[:3])
    client = login(app, group.users[0])

    for channel in CHANNELS:
        text = page(client, group.id, channel)
        assert "Чат откроется после жеребьёвки" in text
        assert "chat-message-body" not in text and "chat-poll" not in text
        assert poll(client, group.id, channel, "after=0").status_code == 404
        assert send(client, group.id, channel, "Рано").status_code == 404
    with app.app_context():
        assert stored() == []


@pytest.mark.parametrize("status", ["DRAWN", "EXCHANGE"])
def test_chat_is_writable_after_draw(app, group, status):
    with app.app_context():
        set_status(group.id, status)
    assert send(login(app, group.users[0]), group.id, "santa", "Пишу").status_code == 200


def test_completed_group_is_read_only(app, group):
    client = login(app, group.users[0])
    send(client, group.id, "recipient", "До завершения")
    with app.app_context():
        set_status(group.id, "COMPLETED")

    text = page(client, group.id)
    assert "До завершения" in text
    assert "Переписка доступна только для чтения." in text
    assert 'hx-post="' not in text.split('id="chat-composer"')[1]
    assert "disabled" in re.search(r"<textarea.*?>", text, re.DOTALL).group(0)
    assert "До завершения" in poll(client, group.id, "recipient", "after=0").get_data(as_text=True)

    for htmx in (True, False):
        response = send(client, group.id, "recipient", "Опоздал", htmx=htmx)
        body = response.get_data(as_text=True)
        assert response.status_code == 409
        assert "только для чтения" in body and TEXTAREA.search(body).group(1) == "Опоздал"
        assert 'hx-post="' not in body.split('id="chat-composer"')[1]
        assert ("<!DOCTYPE html>" in body) is not htmx
    with app.app_context():
        assert stored() == [(1, "giver", "До завершения")]


def test_successful_send_replaces_only_the_form(app, group):
    client = login(app, group.users[0])
    token = uuid.uuid4()

    response = send(client, group.id, "recipient", "Привет", token)
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert response.headers["HX-Trigger"] == "chat:sent"
    assert body.lstrip().startswith("<form") and "<li" not in body and "Привет" not in body
    assert TEXTAREA.search(body).group(1) == ""
    assert "autofocus" in body
    assert FIELD["client_token"].search(body).group(1) != str(token)

    plain = send(client, group.id, "recipient", "Без HTMX", htmx=False)
    assert plain.status_code == 303
    assert plain.headers["Location"] == url(group.id, "recipient")


@pytest.mark.parametrize("htmx", [True, False], ids=["htmx", "plain"])
@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("", "Введите сообщение."),
        (" \r\n\t ", "Введите сообщение."),
        ("я" * 1001, "Не больше 1000 символов."),
        ("a\x00b", "Удалите недопустимые символы."),
    ],
    ids=["empty", "blank", "long", "nul"],
)
def test_invalid_message_keeps_input(app, group, body, message, htmx):
    client = login(app, group.users[0])

    response = send(client, group.id, "recipient", body, htmx=htmx)
    text = response.get_data(as_text=True)

    assert response.status_code == 422
    assert message in text
    assert html.unescape(TEXTAREA.search(text).group(1)) == body
    assert "HX-Trigger" not in response.headers
    assert 'hx-post="' in text.split('id="chat-composer"')[1]
    assert ("<!DOCTYPE html>" in text) is not htmx
    with app.app_context():
        assert stored() == []
        assert message_notifications() == []


def test_broken_token_is_rejected_with_a_fresh_one(app, group):
    response = send(login(app, group.users[0]), group.id, "recipient", "Текст", "broken")
    body = response.get_data(as_text=True)

    assert response.status_code == 422
    assert TEXTAREA.search(body).group(1) == "Текст"
    uuid.UUID(FIELD["client_token"].search(body).group(1))
    with app.app_context():
        assert stored() == []


def test_limit_counts_characters_after_normalization(app, group):
    client = login(app, group.users[0])
    body = "  " + "🎁" * 498 + "\r\n" * 2 + "я" * 500 + "  "

    assert send(client, group.id, "recipient", body).status_code == 200
    with app.app_context():
        [(_, _, saved)] = stored()
    assert saved == "🎁" * 498 + "\n\n" + "я" * 500
    assert len(saved) == 1000


def test_user_text_is_escaped_on_both_sides(app, group):
    attack = '<script>alert(1)</script>\n<img src=x onerror=alert(2)> http://example.test "q"'
    send(login(app, group.users[0]), group.id, "recipient", attack)
    receiver = login(app, group.users[group.receiver[0]])

    for text in (
        page(login(app, group.users[0]), group.id),
        page(receiver, group.id, "santa"),
        poll(receiver, group.id, "santa", "after=0").get_data(as_text=True),
        poll(receiver, group.id, "santa", "before=2").get_data(as_text=True),
    ):
        assert "<script>alert" not in text and "<img src=x" not in text
        assert "&lt;script&gt;alert(1)&lt;/script&gt;\n&lt;img" in text
        assert 'href="http://example.test' not in text


@pytest.mark.parametrize("htmx", [True, False], ids=["htmx", "plain"])
def test_repeated_send_creates_nothing_new(app, group, htmx):
    client = login(app, group.users[0])
    token = uuid.uuid4()
    expected = 200 if htmx else 303

    first = send(client, group.id, "recipient", "Один раз", token, htmx)
    second = send(client, group.id, "recipient", " Один раз\r\n", token, htmx)

    assert (first.status_code, second.status_code) == (expected, expected)
    with app.app_context():
        assert stored() == [(1, "giver", "Один раз")]
        assert len(message_notifications()) == 1


def test_reused_token_with_other_text_is_a_conflict(app, group):
    client = login(app, group.users[0])
    token = uuid.uuid4()
    send(client, group.id, "recipient", "Первый текст", token)

    response = send(client, group.id, "recipient", "Исправленный текст", token)
    body = response.get_data(as_text=True)
    fresh = FIELD["client_token"].search(body).group(1)

    assert response.status_code == 409
    assert "Предыдущее сообщение уже отправлено" in body
    assert TEXTAREA.search(body).group(1) == "Исправленный текст"
    assert fresh != str(token) and 'hx-post="' in body
    assert send(client, group.id, "recipient", "Исправленный текст", fresh).status_code == 200
    with app.app_context():
        assert [text for _, _, text in stored()] == ["Первый текст", "Исправленный текст"]
        assert len(message_notifications()) == 2


def test_token_is_unique_only_within_conversation_and_side(app, group):
    token = uuid.uuid4()
    giver, receiver = 0, group.receiver[0]

    assert send(login(app, group.users[giver]), group.id, "recipient", "Даритель", token).status_code == 200
    assert send(login(app, group.users[receiver]), group.id, "santa", "Получатель", token).status_code == 200
    assert send(login(app, group.users[giver]), group.id, "santa", "Другая переписка", token).status_code == 200
    with app.app_context():
        assert len(stored()) == 3


def test_saved_message_can_be_repeated_after_completion(app, group):
    client = login(app, group.users[0])
    token = uuid.uuid4()
    send(client, group.id, "recipient", "Успел", token)
    with app.app_context():
        set_status(group.id, "COMPLETED")

    assert send(client, group.id, "recipient", "Успел", token).status_code == 200
    with app.app_context():
        assert len(stored()) == 1


def test_each_message_notifies_only_the_other_side(app, group):
    giver, receiver = 0, group.receiver[0]
    send(login(app, group.users[giver]), group.id, "recipient", "Вопрос")
    send(login(app, group.users[receiver]), group.id, "santa", "Ответ")

    with app.app_context():
        ids = dict(db.session.execute(select(Message.body, Message.id)).all())
        found = {(item.user_id, item.group_id, item.dedup_key) for item in message_notifications()}
    assert found == {
        (group.users[receiver], group.id, f"message:santa:{ids['Вопрос']}"),
        (group.users[giver], group.id, f"message:recipient:{ids['Ответ']}"),
    }


def test_message_to_anonymized_member_is_saved_without_notification(app, group):
    with app.app_context():
        anonymize(group.id, group.members[group.receiver[0]])
    client = login(app, group.users[0])

    assert "Получатель: Удалённый участник" in page(client, group.id)
    assert send(client, group.id, "recipient", "В пустоту").status_code == 200
    with app.app_context():
        assert len(stored()) == 1
        assert message_notifications() == []


def test_history_and_polling_have_no_gaps_or_repeats(app, group):
    with app.app_context():
        put_messages(group, 0, 120)
    client = login(app, group.users[0])

    first = page(client, group.id)
    assert numbers(first) == list(range(71, 121))
    assert next_url(first, "chat-poll").endswith("after=120")
    assert next_url(first, "chat-older").endswith("before=71")

    middle = client.get(next_url(first, "chat-older")).get_data(as_text=True)
    assert numbers(middle) == list(range(21, 71))
    assert "chat-poll" not in middle
    oldest = client.get(next_url(middle, "chat-older")).get_data(as_text=True)
    assert numbers(oldest) == list(range(1, 21))
    assert "chat-older" not in oldest

    seen, address = [], url(group.id, "recipient", "/messages?after=0")
    for expected_catch_up in (True, True, False):
        part = client.get(address).get_data(as_text=True)
        assert (", load" in part) is expected_catch_up
        assert "chat-older" not in part
        assert ('hx-swap-oob="delete"' in part) is not seen
        seen += numbers(part)
        address = next_url(part, "chat-poll")
    assert seen == list(range(1, 121))
    empty = client.get(address)
    assert (empty.status_code, empty.data) == (204, b"")


@pytest.mark.parametrize(("count", "older"), [(50, False), (51, True)])
def test_older_button_appears_only_when_there_is_more(app, group, count, older):
    with app.app_context():
        put_messages(group, 0, count)
    assert ('id="chat-older"' in page(login(app, group.users[0]), group.id)) is older


def test_history_before_first_message_is_empty(app, group):
    with app.app_context():
        put_messages(group, 0, 1)
    response = poll(login(app, group.users[0]), group.id, "recipient", "before=1")
    assert response.status_code == 200
    assert response.get_data(as_text=True).strip() == ""


@pytest.mark.parametrize("query", ["", "after=x", "before=-1", "after=1&before=2", "after=2147483648"])
def test_invalid_cursor_is_a_bad_request(app, group, query):
    assert poll(login(app, group.users[0]), group.id, "recipient", query).status_code == 400


def test_reading_changes_nothing_and_takes_no_lock(app, group):
    with app.app_context():
        put_messages(group, 0, 3)
    client = login(app, group.users[0])

    with app.app_context(), captured_sql() as statements:
        page(client, group.id)
        poll(client, group.id, "recipient", "after=0")

    assert statements
    assert all(statement.lstrip().startswith("SELECT") for statement in statements)
    assert not any("FOR UPDATE" in statement for statement in statements)


@pytest.mark.parametrize("case", ["saved", "invalid", "completed", "missing"])
def test_send_transaction_starts_with_group_lock(app, group, case):
    client = login(app, group.users[0])
    data = {"csrf_token": csrf(client), "body": "Текст", "client_token": str(uuid.uuid4())}
    group_id = group.id
    if case == "invalid":
        data["body"] = ""
    elif case == "completed":
        with app.app_context():
            set_status(group.id, "COMPLETED")
    elif case == "missing":
        group_id = uuid.uuid4()

    with app.app_context(), captured_transactions() as log:
        response = client.post(url(group_id, "recipient", "/messages"), data=data, headers=HTMX)

    assert response.status_code == {"saved": 200, "invalid": 422, "completed": 409, "missing": 404}[case]
    lock = next(i for i, entry in enumerate(log) if entry.rstrip().endswith("FOR UPDATE"))
    assert "FROM users" in log[0] and log[1:lock] == ["ROLLBACK"]
    assert "FROM groups" in log[lock]
    end = next(i for i in range(lock, len(log)) if log[i] in ("COMMIT", "ROLLBACK"))
    assert log[end] == ("COMMIT" if case == "saved" else "ROLLBACK")
    written = [entry for entry in log[lock:end] if entry.startswith("INSERT")]
    assert len(written) == (2 if case == "saved" else 0)
    with app.app_context():
        assert_group_unlocked(group.id)


@pytest.mark.parametrize("failing", ["notification", "commit"])
def test_failure_saves_neither_message_nor_notification(context, monkeypatch, failing):
    group = make_drawn(NAMES[:3])

    def fail(*args):
        db.session.flush()
        raise RuntimeError("сбой")

    target, name = (service, "add_notifications") if failing == "notification" else (db.session, "commit")
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(RuntimeError):
        service.send_message(group.id, group.users[0], "recipient", "Текст", str(uuid.uuid4()))
    monkeypatch.undo()

    assert_group_unlocked(group.id)
    assert stored() == []
    assert message_notifications() == []


def test_concurrent_messages_get_consecutive_numbers(app, context):
    group = make_drawn(NAMES[:3])
    giver, receiver = 0, group.receiver[0]
    actions = [
        (service.send_message, group.id, group.users[index], channel, f"Письмо {number}", str(uuid.uuid4()))
        for number, (index, channel) in enumerate([(giver, "recipient"), (receiver, "santa")] * 3)
    ]

    results = run_queued(app, group.id, *actions)

    assert all(result == {"value": None} for result in results)
    saved = stored()
    assert [seq for seq, _, _ in saved] == [1, 2, 3, 4, 5, 6]
    assert sorted(text for _, _, text in saved) == [f"Письмо {number}" for number in range(6)]
    assert len(message_notifications()) == 6


@pytest.mark.parametrize("bodies", [("Текст", "Текст"), ("Текст", "Другой")], ids=["retry", "changed"])
def test_concurrent_repeat_creates_one_message(app, context, bodies):
    group = make_drawn(NAMES[:3])
    token = str(uuid.uuid4())
    actions = [(service.send_message, group.id, group.users[0], "recipient", body, token) for body in bodies]

    first, second = run_queued(app, group.id, *actions)

    assert first == {"value": None}
    if bodies[0] == bodies[1]:
        assert second == {"value": None}
    else:
        assert isinstance(second["error"], GroupConflictError)
    assert stored() == [(1, "giver", "Текст")]
    assert len(message_notifications()) == 1


def test_message_queued_behind_completion_is_rejected(app, context):
    group = make_drawn(NAMES[:3])

    _, sent = run_queued(
        app,
        group.id,
        (change_group_status, group.id, "COMPLETED"),
        (service.send_message, group.id, group.users[0], "recipient", "Опоздал", str(uuid.uuid4())),
    )

    assert isinstance(sent["error"], GroupConflictError)
    assert stored() == []


def test_message_queued_behind_anonymization_is_refused(app, context):
    group = make_drawn(NAMES[:3])
    sender = (service.send_message, group.id, group.users[0], "recipient", "Опоздал", str(uuid.uuid4()))

    _, sent = run_queued(app, group.id, (anonymize, group.id, group.members[0]), sender)

    assert isinstance(sent["error"], GroupNotFoundError)
    assert db.session.scalar(select(func.count()).select_from(Message)) == 0


def test_send_after_session_user_is_removed_is_refused(app, group):
    client = login(app, group.users[0])
    token = csrf(client)
    with app.app_context():
        anonymize(group.id, group.members[0])
    data = {"csrf_token": token, "body": "Текст", "client_token": str(uuid.uuid4())}

    assert client.post(url(group.id, "recipient", "/messages"), data=data, headers=HTMX).status_code == 404
    with app.app_context():
        assert stored() == []


def test_other_pages_link_to_the_chat(app, group):
    client = login(app, group.users[0])
    link = f'href="/groups/{group.id}/chats"'

    for path in ("", "/recipient", "/wishlist"):
        assert link in client.get(f"/groups/{group.id}{path}").get_data(as_text=True)
    recipient = client.get(f"/groups/{group.id}/recipient").get_data(as_text=True)
    button = rf"<a {link}[^>]*>\s*<svg(?:(?!</svg>).)*</svg>\s*<span>Написать анонимно</span>"
    assert re.search(button, recipient, re.DOTALL)
