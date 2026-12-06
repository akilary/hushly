import re
import uuid
from datetime import timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import update

from app.extensions import db
from app.models import Group, utc_now
from app.services.lifecycle import run_tick
from app.services.notifications import deliver_emails
from tests.test_draw_routes import CSRF_META, FORM_TOKEN

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара"]
PASSWORD = "Correct-horse-42"


@pytest.fixture
def app(pg_app):
    return pg_app


def post(client, page: str, action: str, **data):
    token = FORM_TOKEN.search(page) or CSRF_META.search(page)
    return client.post(action, data={"csrf_token": token.group(1)} | data)


def read(client, path: str, status: int = 200) -> str:
    response = client.get(path)
    assert response.status_code == status, path
    return response.get_data(as_text=True)


def register(app, name: str, next_url: str | None = None):
    client = app.test_client()
    path = f"/register?next={next_url}" if next_url else "/register"
    data = {"name": name, "email": f"{uuid.uuid4().hex}@example.test", "password": PASSWORD}
    if next_url:
        data["next"] = next_url
    response = post(client, read(client, path), "/register", **data)
    assert response.status_code == 302 and response.headers["Location"] == (next_url or "/profile")
    return client


def age(app, group_id: str, exchange_ago: timedelta) -> None:
    """Имитирует наступление срока сдвигом дат и выполняет проход worker"""
    moment = utc_now() - exchange_ago
    with app.app_context():
        values = {"draw_at": moment - timedelta(hours=2), "exchange_at": moment, "drawn_at": moment - timedelta(hours=1)}
        db.session.execute(update(Group).where(Group.id == uuid.UUID(group_id)).values(values))
        db.session.commit()
        assert run_tick(utc_now()) == 0


def test_full_exchange_from_registration_to_account_deletion(app):
    organizer = register(app, NAMES[0])
    form = read(organizer, "/groups/new")
    local = utc_now().astimezone(ZoneInfo("Asia/Almaty"))
    dates = {name: (local + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M") for name, days in (("d", 2), ("e", 9))}
    created = post(
        organizer, form, "/groups/new", name="Отдел", budget="7000", draw_at=dates["d"], exchange_at=dates["e"]
    )
    group = created.headers["Location"].rstrip("/").split("/")[-1]
    base = f"/groups/{group}"
    invited = post(organizer, read(organizer, base), f"{base}/invite").get_data(as_text=True)
    invite = re.search(r"/join/[A-Za-z0-9_-]+", invited).group(0)

    people = {NAMES[0]: organizer}
    for name in NAMES[1:]:
        client = register(app, name, next_url=invite)
        assert post(client, read(client, invite), invite).headers["Location"] == base
        people[name] = client
    for name, client in people.items():
        page = read(client, f"{base}/wishlist")
        post(client, page, f"{base}/wishlist/preferences", preferences="Размер M", unwanted_gifts="Свечи")
        assert post(client, page, f"{base}/wishlist/items", title=f"Мечта {name}").status_code == 303

    page = read(organizer, base)
    options = re.findall(r'<option value="([0-9a-f-]{36})"[^>]*>\s*([^<\s]+)', read(organizer, f"{base}/exclusions"))
    members = {label: value for value, label in options}
    pair = {"member_a": members[NAMES[1]], "member_b": members[NAMES[2]]}
    assert post(organizer, page, f"{base}/exclusions", **pair).status_code == 200
    assert post(organizer, page, f"{base}/draw").status_code == 303

    receiver = {}
    for name, client in people.items():
        shown = read(client, f"{base}/recipient")
        wished = [other for other in NAMES if f"Мечта {other}" in shown]
        assert len(wished) == 1 and wished[0] != name
        receiver[name] = wished[0]
    assert sorted(receiver.values()) == sorted(NAMES)
    assert receiver[NAMES[1]] != NAMES[2] and receiver[NAMES[2]] != NAMES[1]

    outsider = register(app, "Посторонний")
    for path in ("", "/recipient", "/wishlist", "/progress", "/chats", "/chats/santa", "/exclusions"):
        read(outsider, base + path, status=404)

    santa = NAMES[1]
    target = receiver[santa]
    chat = read(people[santa], f"{base}/chats/recipient")
    sent = post(people[santa], chat, f"{base}/chats/recipient/messages", body="Какой цвет?", client_token=uuid.uuid4())
    assert sent.status_code in (200, 303)
    incoming = read(people[target], f"{base}/chats/santa")
    assert "Какой цвет?" in incoming and santa not in incoming.split('id="chat-heading"')[1]
    assert "Новое сообщение от вашего Тайного Санты" in read(people[target], "/notifications")

    progress = read(people[santa], f"{base}/progress")
    assert post(people[santa], progress, f"{base}/gift/purchased", desired_state="true").status_code == 303
    age(app, group, timedelta(hours=1))
    progress = read(people[target], f"{base}/progress")
    assert post(people[target], progress, f"{base}/gift/received", desired_state="true").status_code == 303
    assert post(people[santa], read(people[santa], f"{base}/progress"), f"{base}/reveal").status_code == 303
    assert santa in read(people[target], f"{base}/chats/santa").split('id="chat-heading"')[1]

    age(app, group, timedelta(hours=25))
    wishlist = read(people[target], f"{base}/wishlist")
    assert post(people[target], wishlist, f"{base}/wishlist/items", title="Поздно").status_code == 409

    letters = []
    with app.app_context():
        assert deliver_emails(letters.append, "hushly@example.test", "", utc_now()) == 0
    texts = [letter.get_content() for letter in letters]
    assert texts and not any(name in text for name in NAMES for text in texts)
    assert not any("Какой цвет?" in text for text in texts)

    leaver = next(name for name in NAMES if receiver[name] == santa)
    profile = read(people[leaver], "/profile")
    # Организатор сам выбирает преемника: берется первый участник из списка формы
    pattern = r'name="(successor_[0-9a-f-]+)".*?<option value="">.*?</option>\s*<option value="([0-9a-f-]+)"'
    options = re.findall(pattern, profile, re.S)
    assert post(people[leaver], profile, "/profile/delete", password=PASSWORD, **dict(options)).status_code == 303
    read(people[leaver], base, status=302)
    after = read(people[santa], base)
    assert "Удалённый участник" in after and leaver not in after
