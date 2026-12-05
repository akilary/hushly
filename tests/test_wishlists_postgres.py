import itertools
import re
import uuid
from contextlib import contextmanager
from datetime import timedelta

import pytest
from sqlalchemy import delete, event, func, select, update

from app.extensions import db
from app.models import Assignment, Group, Membership, User, WishlistItem, utc_now
from app.services import wishlists as service
from app.services.draw_service import recipient_view, run_draw
from app.services.groups import GroupConflictError, GroupNotFoundError, leave_group, lock_group
from app.services.wishlists import MAX_ITEMS, WishlistValidationError, get_membership_wishlist
from tests.conftest import add_group
from tests.test_draw_routes import CSRF_META, login, rendered, view_keys
from tests.test_draw_service import read_while_changing, run_queued

pytestmark = pytest.mark.integration

NAMES = ["Алия", "Бекзат", "Вика", "Гульнара"]
EMPTY = {"preferences": None, "unwanted_gifts": None, "items": []}


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def group(app):
    with app.app_context():
        return add_group(NAMES)


@pytest.fixture
def context(app):
    with app.app_context():
        yield


def put_items(member_id, count: int, prefix: str = "Подарок") -> list[uuid.UUID]:
    start = utc_now()
    items = [
        WishlistItem(membership_id=member_id, title=f"{prefix} {n}", created_at=start + timedelta(seconds=n))
        for n in range(count)
    ]
    db.session.add_all(items)
    db.session.commit()
    return [item.id for item in items]


def fill(member_id, label: str) -> list[uuid.UUID]:
    db.session.execute(
        update(Membership)
        .where(Membership.id == member_id)
        .values(preferences=f"Пожелание {label}", unwanted_gifts=f"Не дарить {label}")
    )
    return put_items(member_id, 2, f"Подарок {label}")


def expected_wishlist(label: str) -> dict:
    return {
        "preferences": f"Пожелание {label}",
        "unwanted_gifts": f"Не дарить {label}",
        "items": [{"title": f"Подарок {label} {n}", "description": None, "product_url": None} for n in range(2)],
    }


def titles(member_id) -> list[str]:
    db.session.rollback()
    query = select(WishlistItem.title).where(WishlistItem.membership_id == member_id).order_by(WishlistItem.created_at)
    return list(db.session.scalars(query))


def stored(member_id) -> tuple:
    db.session.rollback()
    query = select(Membership.preferences, Membership.unwanted_gifts).where(Membership.id == member_id)
    return tuple(db.session.execute(query).one())


def set_status(group_id, status: str) -> None:
    db.session.execute(update(Group).where(Group.id == group_id).values(status=status))
    db.session.commit()


def change_group_status(group_id, status: str) -> None:
    lock_group(group_id).status = status
    db.session.commit()


def anonymize(group_id, member_id) -> None:
    lock_group(group_id)
    db.session.execute(delete(WishlistItem).where(WishlistItem.membership_id == member_id))
    values = {"user_id": None, "preferences": None, "unwanted_gifts": None}
    db.session.execute(update(Membership).where(Membership.id == member_id).values(values))
    db.session.commit()


def receiver_of(group, index: int) -> int:
    receiver = db.session.scalar(select(Assignment.receiver_id).where(Assignment.giver_id == group.members[index]))
    return group.members.index(receiver)


@contextmanager
def captured_sql():
    statements = []

    def record(connection, cursor, statement, *args):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


@contextmanager
def captured_transactions():
    log = []
    listeners = {
        "before_cursor_execute": lambda connection, cursor, statement, *args: log.append(statement),
        "commit": lambda connection: log.append("COMMIT"),
        "rollback": lambda connection: log.append("ROLLBACK"),
    }
    for name, listener in listeners.items():
        event.listen(db.engine, name, listener)
    try:
        yield log
    finally:
        for name, listener in listeners.items():
            event.remove(db.engine, name, listener)


def assert_group_unlocked(group_id) -> None:
    with db.engine.connect() as connection:
        connection.execute(select(Group.id).where(Group.id == group_id).with_for_update(nowait=True))
        connection.rollback()


def writes(group, user_id, item_id) -> list:
    return [
        lambda: service.update_preferences(group.id, user_id, "новое", "новое"),
        lambda: service.add_item(group.id, user_id, "Новое", "", ""),
        lambda: service.edit_item(group.id, user_id, item_id, "Новое", "", ""),
        lambda: service.delete_item(group.id, user_id, item_id),
    ]


def page_url(group_id, suffix: str = "") -> str:
    return f"/groups/{group_id}/wishlist{suffix}"


def token(client) -> str:
    return CSRF_META.search(client.get("/groups/new").get_data(as_text=True)).group(1)


def post(client, group_id, suffix: str, **data):
    return client.post(page_url(group_id, suffix), data={"csrf_token": token(client)} | data)


def post_paths(item_id) -> list[str]:
    return ["/preferences", "/items", f"/items/{item_id}/edit", f"/items/{item_id}/delete"]


FORM = {"title": "Чужое", "description": "", "product_url": "", "preferences": "Чужое", "unwanted_gifts": ""}


def test_wishlist_routes_are_the_agreed_ones(app):
    rules = {
        (rule.endpoint, rule.rule.removeprefix("/groups/<uuid:group_id>/wishlist"), *rule.methods - {"HEAD", "OPTIONS"})
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("wishlists.")
    }
    assert rules == {
        ("wishlists.index", "", "GET"),
        ("wishlists.preferences", "/preferences", "POST"),
        ("wishlists.add_item", "/items", "POST"),
        ("wishlists.edit_item", "/items/<uuid:item_id>/edit", "POST"),
        ("wishlists.delete_item", "/items/<uuid:item_id>/delete", "POST"),
    }


def test_guest_is_sent_to_login(app, group):
    client = app.test_client()
    assert client.get(page_url(group.id)).status_code == 302
    response = client.get(page_url(group.id), headers={"HX-Request": "true"})
    assert response.status_code == 401 and response.headers["HX-Redirect"].startswith("/login")

    csrf = CSRF_META.search(client.get("/login").get_data(as_text=True)).group(1)
    for path in post_paths(uuid.uuid4()):
        response = client.post(page_url(group.id, path), data=FORM | {"csrf_token": csrf})
        assert response.status_code == 302 and "/login" in response.headers["Location"]
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(WishlistItem)) == 0


def test_own_wishlist_crud_through_forms(app, group):
    client = login(app, group.users[1])
    member = group.members[1]

    with rendered(app) as templates:
        response = client.get(page_url(group.id))
    name, context = templates[-1]
    assert response.status_code == 200 and name == "wishlist/index.html"
    assert view_keys(app, context) == {"group", "group_urls", "preferences", "unwanted_gifts", "wishlist_items"}
    assert context["group"] == {"id": group.id, "name": "Отдел", "budget": "5 000", "status": "OPEN"}
    assert context["group_urls"]["wishlist"] == page_url(group.id)
    assert "Позиций пока нет" in response.get_data(as_text=True)

    response = post(client, group.id, "/preferences", preferences=" Размер M\r\nсиний ", unwanted_gifts="  ")
    assert response.status_code == 303 and response.headers["Location"] == page_url(group.id)
    with app.app_context():
        assert stored(member) == ("Размер M\nсиний", None)
    page = client.get(page_url(group.id)).get_data(as_text=True)
    assert "Предпочтения сохранены." in page and "Размер M\nсиний" in page

    data = {"title": " Кружка ", "description": "матовая\r\nбольшая", "product_url": "https://example.com/mug"}
    assert post(client, group.id, "/items", **data).status_code == 303
    with app.app_context():
        item = db.session.scalars(select(WishlistItem)).one()
        assert (item.membership_id, item.title, item.description, item.product_url) == (
            member,
            "Кружка",
            "матовая\nбольшая",
            "https://example.com/mug",
        )
        item_id = item.id
    page = client.get(page_url(group.id)).get_data(as_text=True)
    assert 'href="https://example.com/mug" target="_blank" rel="noopener noreferrer"' in page
    assert "матовая\nбольшая</p>" in page and "whitespace-pre-line" in page
    assert f'data-dialog-open="delete-item-{item_id}"' in page and f'<dialog id="delete-item-{item_id}"' in page

    response = post(client, group.id, f"/items/{item_id}/edit", title="Чайник", description="", product_url="")
    assert response.status_code == 303
    with app.app_context():
        item = db.session.get(WishlistItem, item_id)
        assert (item.title, item.description, item.product_url) == ("Чайник", None, None)

    assert post(client, group.id, f"/items/{item_id}/delete").status_code == 303
    assert post(client, group.id, f"/items/{item_id}/delete").status_code == 404
    with app.app_context():
        assert titles(member) == []


def test_changes_without_csrf_token_are_rejected(app, group):
    with app.app_context():
        [item_id] = put_items(group.members[1], 1)
    client = login(app, group.users[1])

    for path in post_paths(item_id):
        assert client.post(page_url(group.id, path), data=FORM).status_code == 400
    with app.app_context():
        assert titles(group.members[1]) == ["Подарок 0"]
        assert stored(group.members[1]) == (None, None)


def test_outsider_gets_404_everywhere(app, group):
    with app.app_context():
        [item_id] = put_items(group.members[1], 1)
        outsider = add_group(["Чужой"]).users[0]
    client = login(app, outsider)

    assert client.get(page_url(group.id)).status_code == 404
    assert client.get(page_url(uuid.uuid4())).status_code == 404
    for path in post_paths(item_id):
        assert post(client, group.id, path, **FORM).status_code == 404
        assert post(client, group.id, path).status_code == 404
    with app.app_context():
        assert titles(group.members[1]) == ["Подарок 0"]


@pytest.mark.parametrize("intruder", [0, 2], ids=["organizer", "member"])
def test_another_members_items_are_unreachable(app, group, intruder):
    with app.app_context():
        item_id = fill(group.members[1], "владельца")[0]
    client = login(app, group.users[intruder])

    page = client.get(page_url(group.id)).get_data(as_text=True)
    assert "владельца" not in page and str(item_id) not in page
    for path in (f"/items/{item_id}/edit", f"/items/{item_id}/delete", f"/items/{uuid.uuid4()}/delete"):
        assert post(client, group.id, path, **FORM).status_code == 404
        assert post(client, group.id, path).status_code == 404
    with app.app_context():
        assert titles(group.members[1]) == ["Подарок владельца 0", "Подарок владельца 1"]


def test_wishlists_of_one_user_in_two_groups_are_independent(app, group):
    with app.app_context():
        second = add_group(["Организатор"])
        membership = Membership(group_id=second.id, user_id=group.users[1])
        db.session.add(membership)
        db.session.commit()
        second_member = membership.id
        item_id = fill(group.members[1], "первой")[0]
    client = login(app, group.users[1])

    page = client.get(page_url(second.id)).get_data(as_text=True)
    assert "первой" not in page and "Позиций пока нет" in page
    assert post(client, second.id, f"/items/{item_id}/edit", **FORM).status_code == 404
    assert post(client, second.id, f"/items/{item_id}/delete").status_code == 404
    assert post(client, second.id, "/preferences", preferences="второй").status_code == 303
    with app.app_context():
        assert stored(second_member) == ("второй", None)
        assert stored(group.members[1]) == ("Пожелание первой", "Не дарить первой")


def test_invalid_new_item_keeps_input(app, group):
    client = login(app, group.users[1])
    data = {"title": " ", "description": "важная деталь", "product_url": "javascript:alert(1)"}

    with rendered(app) as templates:
        response = post(client, group.id, "/items", **data)

    _, context = templates[-1]
    page = response.get_data(as_text=True)
    assert response.status_code == 422
    assert view_keys(app, context) >= {"item_form", "item_error", "wishlist_items", "group_urls"}
    assert {name: getattr(context["item_form"], name).data for name in data} == data
    assert context["item_form"].title.errors and context["item_form"].product_url.errors
    assert "важная деталь</textarea>" in page and 'value="javascript:alert(1)"' in page
    assert 'href="javascript:' not in page
    assert context["item_form"].product_url.errors[0] in page
    with app.app_context():
        assert titles(group.members[1]) == []


def test_invalid_edit_reopens_only_that_item(app, group):
    with app.app_context():
        first, second = put_items(group.members[1], 2)
    client = login(app, group.users[1])

    with rendered(app) as templates:
        response = post(client, group.id, f"/items/{second}/edit", title="я" * 121, description="черновик")

    _, context = templates[-1]
    page = response.get_data(as_text=True)
    assert response.status_code == 422
    assert context["editing_item_id"] == second and context["edit_error"]
    assert context["edit_form"].title.data == "я" * 121
    assert page.count("<details open>") == 1 and page.count('<div tabindex="-1" autofocus>') == 1
    assert "черновик</textarea>" in page and "Не больше 120 символов." in page
    with app.app_context():
        assert titles(group.members[1]) == ["Подарок 0", "Подарок 1"]


def test_invalid_preferences_keep_input(app, group):
    client = login(app, group.users[1])

    response = post(client, group.id, "/preferences", preferences="я" * 501, unwanted_gifts="орехи")

    page = response.get_data(as_text=True)
    assert response.status_code == 422
    assert "я" * 501 + "</textarea>" in page and "орехи</textarea>" in page
    assert "Не больше 500 символов." in page
    with app.app_context():
        assert stored(group.members[1]) == (None, None)


def test_leading_newline_survives_rejected_form(app, group):
    client = login(app, group.users[1])

    response = post(client, group.id, "/items", title="", description="\r\nвторая <b>")

    assert response.status_code == 422
    # Первый перевод строки съедает HTML-парсер, второй остается в значении поля
    assert re.search(r">\n\r\nвторая &lt;b&gt;</textarea>", response.get_data(as_text=True))


def test_values_at_the_limits_are_stored(app, group):
    client = login(app, group.users[1])
    url = "https://example.com/" + "a" * 480
    emoji = "\U0001f381"

    assert post(client, group.id, "/items", title=emoji * 120, description=emoji * 400, product_url=url).status_code == 303
    assert post(client, group.id, "/preferences", preferences=emoji * 500, unwanted_gifts="я" * 500).status_code == 303
    with app.app_context():
        item = db.session.scalars(select(WishlistItem)).one()
        assert (len(item.title), len(item.description), item.product_url) == (120, 400, url)
        assert stored(group.members[1]) == (emoji * 500, "я" * 500)


def test_item_limit_applies_only_to_new_items(app, group):
    with app.app_context():
        ids = put_items(group.members[1], MAX_ITEMS - 1)
        put_items(group.members[2], 3)
    client = login(app, group.users[1])

    assert post(client, group.id, "/items", title="Пятидесятая").status_code == 303
    response = post(client, group.id, "/items", title="Лишняя")

    page = response.get_data(as_text=True)
    assert response.status_code == 422
    assert "не больше 50 позиций" in page and 'value="Лишняя"' in page
    assert post(client, group.id, f"/items/{ids[0]}/edit", title="Изменена").status_code == 303
    with app.app_context():
        assert len(titles(group.members[1])) == MAX_ITEMS and "Лишняя" not in titles(group.members[1])


@pytest.mark.parametrize("status", ["DRAWN", "EXCHANGE"])
def test_wishlist_stays_editable_until_completion(app, group, status):
    with app.app_context():
        set_status(group.id, status)
    client = login(app, group.users[1])

    assert post(client, group.id, "/items", title="Поздняя идея").status_code == 303


def test_completed_group_is_read_only(app, group):
    with app.app_context():
        item_id = fill(group.members[1], "архив")[0]
        set_status(group.id, "COMPLETED")
    client = login(app, group.users[1])

    page = client.get(page_url(group.id)).get_data(as_text=True)
    assert "доступен только для чтения" in page and "Подарок архив 0" in page
    for path in post_paths(item_id):
        response = post(client, group.id, path, **FORM)
        page = response.get_data(as_text=True)
        assert response.status_code == 409
        assert "доступен только для чтения" in page and "Подарок архив 0" in page
        assert "/delete" not in page and "Чужое" not in page
    assert post(client, group.id, "/items", title="").status_code == 409
    with app.app_context():
        assert titles(group.members[1]) == ["Подарок архив 0", "Подарок архив 1"]
        assert stored(group.members[1]) == ("Пожелание архив", "Не дарить архив")


def test_user_text_is_escaped_for_owner_and_giver(app, group):
    payload = '"><img src=x onerror=alert(1)><script>alert(2)</script>'
    with app.app_context():
        run_draw(group.id, group.users[0])
        giver = next(index for index in range(len(NAMES)) if receiver_of(group, index) == 1)
    owner = login(app, group.users[1])
    url = "https://example.com/?q=<b>'\""

    assert post(owner, group.id, "/items", title=payload, description=payload, product_url=url).status_code == 303
    assert post(owner, group.id, "/preferences", preferences=payload, unwanted_gifts=payload).status_code == 303

    own_page = owner.get(page_url(group.id)).get_data(as_text=True)
    giver_page = login(app, group.users[giver]).get(f"/groups/{group.id}/recipient").get_data(as_text=True)
    for page in (own_page, giver_page):
        assert "&lt;script&gt;alert(2)" in page
        assert "<script>alert" not in page and "<img src=x" not in page
        assert 'href="https://example.com/?q=&lt;b&gt;&#39;&#34;"' in page


def test_each_giver_sees_only_the_wishlist_of_own_recipient(app, group):
    with app.app_context():
        item_ids = [fill(member, str(index)) for index, member in enumerate(group.members)]
        run_draw(group.id, group.users[0])
        receivers = [receiver_of(group, index) for index in range(len(NAMES))]
        emails = dict(db.session.execute(select(User.id, User.email)).all())

    for index, user_id in enumerate(group.users):
        receiver = receivers[index]
        with rendered(app) as templates:
            response = login(app, user_id).get(f"/groups/{group.id}/recipient")
        page = response.get_data(as_text=True)
        _, context = templates[-1]

        assert context["wishlist"] == expected_wishlist(str(receiver))
        assert context["group_urls"]["wishlist"] == page_url(group.id)
        assert f'href="{page_url(group.id)}"' in page
        assert f"Подарок {receiver} 0" in page and f"Пожелание {receiver}" in page
        for other in set(range(len(NAMES))) - {receiver}:
            for text in (f"Подарок {other} ", f"Пожелание {other}", f"Не дарить {other}"):
                assert text not in page and text not in str(context["wishlist"])
        hidden = [str(item) for ids in item_ids for item in ids] + [str(member) for member in group.members]
        hidden += [str(other) for other in group.users if other != user_id]
        hidden += [email for other, email in emails.items() if other != user_id]
        assert not [value for value in hidden if value in page or value in str(context)]


def test_recipient_page_before_draw_has_no_wishlist(app, group):
    with app.app_context():
        for index, member in enumerate(group.members):
            fill(member, str(index))
    with rendered(app) as templates:
        response = login(app, group.users[0]).get(f"/groups/{group.id}/recipient")

    page = response.get_data(as_text=True)
    _, context = templates[-1]
    assert context["recipient"] is None and context["wishlist"] == EMPTY
    assert "Пожелание" not in page and not any(f"Подарок {index} 0" in page for index in range(len(NAMES)))
    assert "Заполнить мой вишлист" in page


def test_group_page_links_to_wishlist(app, group):
    page = login(app, group.users[1]).get(f"/groups/{group.id}").get_data(as_text=True)
    assert f'href="{page_url(group.id)}"' in page


def test_membership_wishlist_is_one_query_without_identifiers(context):
    group = add_group(NAMES[:2])
    start = utc_now()
    ids = sorted((uuid.uuid4(), uuid.uuid4()))
    db.session.add_all(
        [
            WishlistItem(id=ids[1], membership_id=group.members[1], title="Вторая", created_at=start),
            WishlistItem(id=ids[0], membership_id=group.members[1], title="Первая", created_at=start),
            WishlistItem(membership_id=group.members[1], title="Ранняя", created_at=start - timedelta(days=1)),
        ]
    )
    db.session.commit()
    with captured_sql() as statements:
        wishlist = get_membership_wishlist(group.members[1])

    assert len(statements) == 1
    assert wishlist == {
        "preferences": None,
        "unwanted_gifts": None,
        "items": [{"title": title, "description": None, "product_url": None} for title in ("Ранняя", "Первая", "Вторая")],
    }
    assert get_membership_wishlist(group.members[0]) == EMPTY
    assert get_membership_wishlist(uuid.uuid4()) == EMPTY
    assert get_membership_wishlist(None) == EMPTY


def test_anonymized_member_exposes_nothing_and_cannot_edit(context):
    group = add_group(NAMES[:2])
    item_id = fill(group.members[1], "скрытый")[0]
    run_draw(group.id, group.users[0])
    # Даже если очистка не выполнена, обезличенное членство ничего не отдает
    db.session.execute(update(Membership).where(Membership.id == group.members[1]).values(user_id=None))
    db.session.commit()

    assert get_membership_wishlist(group.members[1]) == EMPTY
    assert recipient_view(group.id, group.users[0])["wishlist"] == EMPTY
    for action in [lambda: service.wishlist_view(group.id, group.users[1]), *writes(group, group.users[1], item_id)]:
        with pytest.raises(GroupNotFoundError):
            action()


def test_recipient_view_never_mixes_wishlist_during_anonymization(app, context):
    seen = []
    for number in itertools.count(1):
        group = add_group(NAMES[:2])
        fill(group.members[1], "живой")
        run_draw(group.id, group.users[0])
        change = (anonymize, group.id, group.members[1])

        view, changed = read_while_changing(app, number, change, (recipient_view, group.id, group.users[0]))

        if not changed:
            break
        seen.append(view["wishlist"])
    assert seen == [EMPTY, expected_wishlist("живой")]


@pytest.mark.parametrize("write", range(4), ids=["preferences", "add", "edit", "delete"])
def test_write_transaction_starts_with_group_lock(context, write):
    group = add_group(NAMES[:2])
    [item_id] = put_items(group.members[1], 1)
    action = writes(group, group.users[1], item_id)[write]
    db.session.remove()
    with captured_sql() as statements:
        action()

    assert "FROM groups" in statements[0] and statements[0].rstrip().endswith("FOR UPDATE")
    assert_group_unlocked(group.id)


@pytest.mark.parametrize("case", ["saved", "invalid", "completed", "missing"])
@pytest.mark.parametrize("write", range(4), ids=["preferences", "add", "edit", "delete"])
def test_post_write_transaction_starts_with_group_lock(app, group, write, case):
    with app.app_context():
        [item_id] = put_items(group.members[1], 1)
    client = login(app, group.users[1])
    data = {"csrf_token": token(client), "title": "Новое", "preferences": "новое"}
    group_id = group.id
    if case == "invalid":
        data |= {"title": "я" * 121, "preferences": "я" * 501}
    elif case == "completed":
        with app.app_context():
            set_status(group.id, "COMPLETED")
    elif case == "missing":
        group_id = uuid.uuid4()

    with app.app_context(), captured_transactions() as log:
        response = client.post(page_url(group_id, post_paths(item_id)[write]), data=data)

    expected = {"saved": 303, "invalid": 422, "completed": 409, "missing": 404}[case]
    if case == "invalid" and write == 3:
        expected = 303  # удаление не читает поля формы
    assert response.status_code == expected
    lock = next(i for i, entry in enumerate(log) if entry.rstrip().endswith("FOR UPDATE"))
    # Чтение пользователя загрузчиком Flask-Login завершено откатом до начала записи
    assert "FROM users" in log[0] and log[1:lock] == ["ROLLBACK"]
    assert "FROM groups" in log[lock]
    end = next(i for i in range(lock, len(log)) if log[i] in ("COMMIT", "ROLLBACK"))
    assert log[end] == ("COMMIT" if expected == 303 else "ROLLBACK")
    assert not any("FROM users" in entry for entry in log[lock:])
    with app.app_context():
        assert_group_unlocked(group.id)


@pytest.mark.parametrize("path", range(4), ids=["preferences", "add", "edit", "delete"])
def test_write_after_session_user_is_removed_is_refused(app, group, path):
    with app.app_context():
        [item_id] = put_items(group.members[1], 1)
    client = login(app, group.users[1])
    data = {"csrf_token": token(client), "title": "Новое"}
    with app.app_context():
        db.session.execute(delete(Membership).where(Membership.id == group.members[1]))
        db.session.commit()

    assert client.post(page_url(group.id, post_paths(item_id)[path]), data=data).status_code == 404


@pytest.mark.parametrize(
    "url",
    ["https://999.999.999.999/", "https://\u3164/", "https://\u05d0a.example/"],
    ids=["ipv4", "empty-after-idna", "bidi"],
)
def test_invalid_url_from_form_keeps_input(app, group, url):
    client = login(app, group.users[1])

    response = post(client, group.id, "/items", title="Книга", product_url=url)

    assert response.status_code == 422
    assert f'value="{url}"' in response.get_data(as_text=True)
    with app.app_context():
        assert titles(group.members[1]) == []


def test_rejected_changes_release_lock_and_keep_session_usable(context):
    group = add_group(NAMES[:3])
    own = put_items(group.members[1], MAX_ITEMS)
    foreign = put_items(group.members[2], 1)[0]
    user = group.users[1]
    rejected = [
        (GroupNotFoundError, lambda: service.add_item(group.id, uuid.uuid4(), "x", "", "")),
        (GroupNotFoundError, lambda: service.add_item(uuid.uuid4(), user, "x", "", "")),
        (GroupNotFoundError, lambda: service.edit_item(group.id, user, foreign, "x", "", "")),
        (GroupNotFoundError, lambda: service.delete_item(group.id, user, foreign)),
        (WishlistValidationError, lambda: service.add_item(group.id, user, "", "", "")),
        (WishlistValidationError, lambda: service.add_item(group.id, user, "x", "", "")),
        (WishlistValidationError, lambda: service.edit_item(group.id, user, own[0], "x", "", "ftp://x")),
        (WishlistValidationError, lambda: service.update_preferences(group.id, user, "я" * 501, "")),
    ]

    for expected, action in rejected:
        with pytest.raises(expected):
            action()
        assert not db.session().in_transaction()
        assert_group_unlocked(group.id)

    set_status(group.id, "COMPLETED")
    for action in writes(group, user, own[0]):
        with pytest.raises(GroupConflictError):
            action()
        assert_group_unlocked(group.id)
    assert titles(group.members[1])[0] == "Подарок 0" and len(titles(group.members[1])) == MAX_ITEMS


@pytest.mark.parametrize("write", range(4), ids=["preferences", "add", "edit", "delete"])
def test_failed_commit_leaves_no_partial_change(context, monkeypatch, write):
    group = add_group(NAMES[:2])
    item_id = fill(group.members[1], "до")[0]
    action = writes(group, group.users[1], item_id)[write]

    def fail():
        db.session.flush()
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(db.session, "commit", fail)
    with pytest.raises(RuntimeError, match="unexpected failure"):
        action()
    assert_group_unlocked(group.id)
    monkeypatch.undo()

    assert get_membership_wishlist(group.members[1]) == expected_wishlist("до")
    action()


def test_state_is_reread_after_lock(context):
    group = add_group(NAMES[:2])
    [item_id] = put_items(group.members[1], 1)
    loaded = db.session.get(Group, group.id), db.session.get(Membership, group.members[1])
    with db.engine.begin() as connection:
        connection.execute(update(Group).where(Group.id == group.id).values(status="COMPLETED"))

    assert loaded[0].status == "OPEN"
    with pytest.raises(GroupConflictError):
        service.delete_item(group.id, group.users[1], item_id)
    assert titles(group.members[1]) == ["Подарок 0"]


def test_concurrent_additions_cannot_exceed_limit(app, context):
    group = add_group(NAMES[:2])
    put_items(group.members[1], MAX_ITEMS - 1)

    add = (service.add_item, group.id, group.users[1], "Последняя", "", "")
    results = run_queued(app, group.id, add, add)

    assert sorted("error" in result for result in results) == [False, True]
    assert all(isinstance(result["error"], WishlistValidationError) for result in results if "error" in result)
    assert len(titles(group.members[1])) == MAX_ITEMS


def test_change_queued_behind_completion_is_rejected(app, context):
    group = add_group(NAMES[:2])

    _, added = run_queued(
        app,
        group.id,
        (change_group_status, group.id, "COMPLETED"),
        (service.add_item, group.id, group.users[1], "Опоздавшая", "", ""),
    )

    assert isinstance(added["error"], GroupConflictError)
    assert titles(group.members[1]) == []


def test_change_queued_behind_leaving_is_rejected(app, context):
    group = add_group(NAMES[:3])

    left, added = run_queued(
        app,
        group.id,
        (leave_group, group.id, group.users[2]),
        (service.add_item, group.id, group.users[2], "Опоздавшая", "", ""),
    )

    assert left == {"value": None} and isinstance(added["error"], GroupNotFoundError)
    assert db.session.scalar(select(func.count()).select_from(WishlistItem)) == 0
