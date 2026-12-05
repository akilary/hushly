import re
import uuid
from contextlib import contextmanager

import pytest
from flask import render_template_string, template_rendered
from sqlalchemy import func, select

from app.config import ENV_FILE
from app.extensions import db
from app.models import Assignment, Exclusion, Membership, User
from app.services.draw_service import run_draw
from tests.conftest import add_group

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара"]
CSRF_META = re.compile(r'<meta name="csrf-token" content="([^"]+)">')
FORM_TOKEN = re.compile(r'name="csrf_token" value="([^"]+)"')
needs_exclusions_template = pytest.mark.skipif(
    not (ENV_FILE.parent / "app/templates/groups/_exclusions.html").exists(),
    reason="ожидает интеграции шаблона B groups/_exclusions.html (origin/main eab4e62)",
)


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def group(app):
    with app.app_context():
        return add_group(NAMES)


@contextmanager
def rendered(app):
    templates = []

    def record(sender, template, context, **extra):
        templates.append((template.name, context))

    template_rendered.connect(record, app)
    try:
        yield templates
    finally:
        template_rendered.disconnect(record, app)


def login(app, user_id):
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
    return client


def csrf_token(client, group_id) -> str:
    page = client.get(f"/groups/{group_id}").get_data(as_text=True)
    return CSRF_META.search(page).group(1)


def post(client, group_id, path, **data):
    return client.post(f"/groups/{group_id}{path}", data={"csrf_token": csrf_token(client, group_id)} | data)


def test_draw_routes_are_the_agreed_ones(app):
    rules = {rule.rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith("draw.")}
    assert rules == {
        "/groups/<uuid:group_id>/exclusions",
        "/groups/<uuid:group_id>/exclusions/<uuid:exclusion_id>/delete",
        "/groups/<uuid:group_id>/draw",
        "/groups/<uuid:group_id>/recipient",
    }


def test_guest_is_sent_to_login(app, group):
    client = app.test_client()
    assert client.get(f"/groups/{group.id}/recipient").status_code == 302
    response = client.get(f"/groups/{group.id}/exclusions", headers={"HX-Request": "true"})
    assert response.status_code == 401


def test_outsider_gets_404_and_member_gets_403(app, group):
    with app.app_context():
        own_group = add_group(["Посторонний"])
    stranger, member = login(app, own_group.users[0]), login(app, group.users[1])
    pair = {"member_a": str(group.members[1]), "member_b": str(group.members[2])}

    assert stranger.get(f"/groups/{group.id}/recipient").status_code == 404
    assert stranger.get(f"/groups/{group.id}/exclusions").status_code == 404
    assert member.get(f"/groups/{group.id}/exclusions").status_code == 403
    assert post(member, group.id, "/draw").status_code == 403
    assert post(member, group.id, "/exclusions", **pair).status_code == 403
    token = {"csrf_token": csrf_token(stranger, own_group.id)}
    assert stranger.post(f"/groups/{group.id}/draw", data=token).status_code == 404
    assert stranger.post(f"/groups/{group.id}/exclusions", data=token | pair).status_code == 404


def test_post_without_csrf_is_rejected(app, group):
    organizer = login(app, group.users[0])
    assert organizer.post(f"/groups/{group.id}/draw").status_code == 400
    with app.app_context():
        assert db.session.scalar(select(Assignment.id)) is None


@needs_exclusions_template
def test_exclusion_fragment(app, group):
    organizer = login(app, group.users[0])
    url = f"/groups/{group.id}/exclusions"
    assert f'hx-get="{url}"' in organizer.get(f"/groups/{group.id}").get_data(as_text=True)
    first, second = (str(member_id) for member_id in group.members[1:3])

    with rendered(app) as templates:
        fragment = organizer.get(url).get_data(as_text=True)
    assert templates[0][1]["can_edit"] is True
    assert {member["display_name"] for member in templates[0][1]["members"]} == set(NAMES)
    assert f'hx-post="{url}"' in fragment and "↔" not in fragment
    # Токен берется из самой формы фрагмента: так ее отправляет браузер
    token = FORM_TOKEN.search(fragment).group(1)

    def submit(path="", **data):
        response = organizer.post(url + path, data={"csrf_token": token} | data)
        with app.app_context():
            stored = db.session.scalar(select(func.count()).select_from(Exclusion))
        return response.status_code, response.get_data(as_text=True), stored

    status, page, stored = submit(member_a=first, member_b=second)
    assert (status, page.count("↔"), stored) == (200, 1, 1)
    status, page, stored = submit(member_a=second, member_b=first)
    assert (status, page.count("↔"), stored) == (409, 1, 1)
    assert "Такое исключение уже есть." in page
    status, page, stored = submit(member_a=first, member_b=first)
    assert (status, page.count("↔"), stored) == (422, 1, 1)
    assert "Выберите двух разных участников." in page

    with app.app_context():
        exclusion_id = db.session.scalar(select(Exclusion.id))
    assert f'hx-post="{url}/{exclusion_id}/delete"' in page
    assert submit(f"/{uuid.uuid4()}/delete")[0] == 404
    status, page, stored = submit(f"/{exclusion_id}/delete")
    assert (status, page.count("↔"), stored) == (200, 0, 0)


@needs_exclusions_template
def test_exclusion_fragment_after_draw_is_read_only(app, group):
    organizer = login(app, group.users[0])
    url = f"/groups/{group.id}/exclusions"
    token = csrf_token(organizer, group.id)
    with app.app_context():
        run_draw(group.id, group.users[0])

    assert 'name="member_a"' not in organizer.get(url).get_data(as_text=True)
    pair = {"member_a": str(group.members[1]), "member_b": str(group.members[2])}
    response = organizer.post(url, data={"csrf_token": token} | pair)
    assert response.status_code == 409
    assert "Жеребьёвка уже проведена." in response.get_data(as_text=True)


def test_draw_redirects_with_flash(app, group):
    organizer = login(app, group.users[0])

    response = post(organizer, group.id, "/draw")
    assert response.status_code == 303
    assert response.headers["Location"] == f"/groups/{group.id}"
    page = organizer.get(response.headers["Location"]).get_data(as_text=True)
    assert "Жеребьёвка проведена" in page

    repeated = post(organizer, group.id, "/draw")
    assert repeated.status_code == 303
    assert "Жеребьёвка уже проведена." in organizer.get(f"/groups/{group.id}").get_data(as_text=True)
    with app.app_context():
        assert len(db.session.scalars(select(Assignment.id)).all()) == len(NAMES)


def test_impossible_draw_explains_reason(app):
    with app.app_context():
        lonely = add_group(["Алия"])
    organizer = login(app, lonely.users[0])

    response = post(organizer, lonely.id, "/draw")

    assert response.status_code == 303
    page = organizer.get(f"/groups/{lonely.id}").get_data(as_text=True)
    assert "Для жеребьёвки нужно минимум 2 участника." in page


def test_recipient_before_draw(app, group):
    with rendered(app) as templates:
        response = login(app, group.users[1]).get(f"/groups/{group.id}/recipient")
    assert response.status_code == 200
    name, context = templates[-1]
    assert name == "draw/recipient.html"
    assert context["recipient"] is None
    assert context["wishlist"] == {"preferences": None, "unwanted_gifts": None, "items": []}


def view_keys(app, context: dict) -> set:
    # Все, что маршрут передал в шаблон сверх служебных переменных Flask
    with app.test_request_context(), rendered(app) as templates:
        render_template_string("")
    return set(context) - set(templates[-1][1])


def test_each_member_sees_only_own_recipient(app, group):
    with app.app_context():
        for index, member_id in enumerate(group.members):
            member = db.session.get(Membership, member_id)
            member.preferences = f"Пожелание {index}"
            member.unwanted_gifts = f"Не дарить {index}"
        db.session.commit()
        run_draw(group.id, group.users[0])
        pairs = dict(db.session.execute(select(Assignment.giver_id, Assignment.receiver_id)).all())
        emails = dict(db.session.execute(select(User.id, User.email)).all())

    for index, (user_id, member_id) in enumerate(zip(group.users, group.members)):
        receiver = group.members.index(pairs[member_id])
        with rendered(app) as templates:
            response = login(app, user_id).get(f"/groups/{group.id}/recipient")
        page = response.get_data(as_text=True)
        _, context = templates[-1]

        assert response.status_code == 200
        assert view_keys(app, context) == {"group", "budget", "recipient", "wishlist"}
        assert context["recipient"] == {"display_name": NAMES[receiver], "avatar_key": None}
        for other_user in set(group.users) - {user_id}:
            assert str(other_user) not in page
            assert emails[other_user] not in page
        assert f"Пожелание {receiver}" in page and f"Не дарить {receiver}" in page
        for other in set(range(len(NAMES))) - {index, receiver}:
            assert NAMES[other] not in page
            assert f"Пожелание {other}" not in page
        for other_member in set(group.members) - {member_id}:
            assert str(other_member) not in page
