import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import select, update
from werkzeug.security import generate_password_hash

from app.extensions import db
from app.models import (
    Assignment,
    Exclusion,
    Group,
    Invitation,
    Membership,
    Message,
    Notification,
    User,
    WishlistItem,
    utc_now,
)
from app.services import account
from app.services import wishlists as wishlist_service
from app.services.account import ERASED_BODY, AccountPasswordError, delete_account
from app.services.chat import chat_view, send_message
from app.services.draw_service import ANONYMIZED_NAME, recipient_view, run_draw
from app.services.groups import InviteInvalidError, create_invite, get_group_detail, join_group_by_token
from app.services.lifecycle import progress_view, reveal
from tests.conftest import add_group
from tests.test_draw_routes import CSRF_META, FORM_TOKEN, login
from tests.test_draw_service import add_pair, count, fresh_group
from tests.test_lifecycle_postgres import NAMES, drawn, set_status

pytestmark = pytest.mark.integration

PASSWORD = "Correct-horse-42"


@pytest.fixture
def app(pg_app):
    return pg_app


@pytest.fixture
def context(app):
    with app.app_context():
        yield


def set_password(user_id) -> str:
    db.session.execute(update(User).where(User.id == user_id).values(password_hash=generate_password_hash(PASSWORD)))
    db.session.commit()
    return db.session.scalar(select(User.email).where(User.id == user_id))


def login_token(client) -> str:
    return FORM_TOKEN.search(client.get("/login").get_data(as_text=True)).group(1)


def sign_in(client, email: str):
    return client.post("/login", data={"csrf_token": login_token(client), "email": email, "password": PASSWORD})


def seniority(group, order: list[int]) -> None:
    """Задает явный порядок вступления: первый индекс — самый ранний участник"""
    db.session.rollback()
    for position, index in enumerate(order):
        joined = utc_now() - timedelta(days=len(order) - position)
        db.session.execute(update(Membership).where(Membership.id == group.members[index]).values(joined_at=joined))
    db.session.commit()


def remove(group, index: int) -> None:
    db.session.rollback()
    set_password(group.users[index])
    delete_account(group.users[index], PASSWORD)
    db.session.expire_all()


def member(member_id) -> Membership | None:
    db.session.rollback()
    return db.session.get(Membership, member_id, populate_existing=True)


def say(group, index: int, channel: str, body: str) -> None:
    db.session.rollback()
    send_message(group.id, group.users[index], channel, body, str(uuid.uuid4()))


def bodies(group, giver: int) -> list[str]:
    db.session.rollback()
    query = (
        select(Message.body)
        .join(Assignment, Assignment.id == Message.assignment_id)
        .where(Assignment.giver_id == group.members[giver])
        .order_by(Message.seq)
    )
    return list(db.session.scalars(query))


def wish(group, index: int) -> None:
    db.session.rollback()
    wishlist_service.update_preferences(group.id, group.users[index], "Чай", "Носки")
    wishlist_service.add_item(group.id, group.users[index], "Кружка", "", "")


def test_wrong_password_changes_nothing(context):
    group = add_group(NAMES)
    set_password(group.users[1])

    for password in ("", "wrong"):
        with pytest.raises(AccountPasswordError):
            delete_account(group.users[1], password)

    assert count(User) == len(NAMES) and member(group.members[1]).user_id == group.users[1]


def test_open_group_membership_disappears_with_its_content(context):
    group = add_group(NAMES)
    seniority(group, [0, 1, 2, 3])
    add_pair(group, 1, 2)
    wish(group, 1)

    remove(group, 1)

    assert db.session.get(User, group.users[1]) is None
    assert member(group.members[1]) is None
    assert count(WishlistItem) == 0 and count(Exclusion) == 0
    assert fresh_group(group.id).status == "OPEN"
    detail = get_group_detail(group.id, group.users[0])
    assert [item["display_name"] for item in detail["members"]] == ["Алия", "Вика", "Гульнара"]


def test_organizer_role_passes_to_the_oldest_member(context):
    group = add_group(NAMES)
    seniority(group, [0, 2, 1, 3])
    token, _ = create_invite(group.id, group.users[0])

    remove(group, 0)

    roles = {index: member(member_id).role for index, member_id in enumerate(group.members) if index}
    assert roles == {1: "member", 2: "organizer", 3: "member"}
    newcomer = add_group(["Новый"]).users[0]
    db.session.rollback()
    assert join_group_by_token(token, newcomer) == (group.id, True)
    db.session.rollback()
    assert run_draw(group.id, group.users[2]) is None


def test_group_without_members_is_closed(context):
    group = add_group(["Алия"])
    token, _ = create_invite(group.id, group.users[0])

    remove(group, 0)

    saved = fresh_group(group.id)
    assert saved.status == "COMPLETED" and saved.completed_at is not None
    assert count(Membership) == 0
    assert db.session.scalar(select(Invitation.active)) is False
    newcomer = add_group(["Новый"]).users[0]
    db.session.rollback()
    with pytest.raises(InviteInvalidError):
        join_group_by_token(token, newcomer)


def test_drawn_group_keeps_pairs_and_anonymizes_the_member(context):
    group = drawn()
    seniority(group, [0, 1, 2, 3])
    for index in range(len(NAMES)):
        wish(group, index)
    pairs = {(row.giver_id, row.receiver_id) for row in db.session.scalars(select(Assignment))}

    remove(group, 0)

    gone = member(group.members[0])
    assert (gone.user_id, gone.preferences, gone.unwanted_gifts, gone.role) == (None, None, None, "member")
    assert member(group.members[1]).role == "organizer"
    assert {(row.giver_id, row.receiver_id) for row in db.session.scalars(select(Assignment))} == pairs
    assert count(WishlistItem, WishlistItem.membership_id == group.members[0]) == 0
    assert count(WishlistItem) == len(NAMES) - 1
    assert count(Notification, Notification.user_id == group.users[0]) == 0
    assert count(Notification) == len(NAMES) - 1

    santa = group.users[group.giver[0]]
    view = recipient_view(group.id, santa)
    assert view["recipient"]["display_name"] == ANONYMIZED_NAME
    assert view["wishlist"]["preferences"] is None and view["wishlist"]["items"] == []


def test_deleting_an_unrevealed_santa_changes_nothing_in_the_receivers_chat(context):
    group = drawn()
    receiver = group.receiver[0]
    say(group, 0, "recipient", "подсказка от Санты")
    say(group, receiver, "santa", "ответ получателя")
    db.session.rollback()
    before = chat_view(group.id, group.users[receiver], "santa")
    progress = progress_view(group.id, group.users[receiver])

    remove(group, 0)

    assert chat_view(group.id, group.users[receiver], "santa") == before
    assert progress_view(group.id, group.users[receiver]) == progress
    say(group, receiver, "santa", "еще вопрос")
    assert bodies(group, 0) == ["подсказка от Санты", "ответ получателя", "еще вопрос"]


def test_texts_that_identify_the_deleted_account_are_erased(context):
    group = drawn()
    santa, receiver = group.giver[0], group.receiver[0]
    say(group, santa, "recipient", "от его Санты")
    say(group, 0, "santa", "личное от получателя")
    say(group, 0, "recipient", "от раскрывшегося Санты")
    say(group, receiver, "santa", "получатель отвечает")
    set_status(group.id, "EXCHANGE")
    reveal(group.id, group.users[0])

    remove(group, 0)

    assert bodies(group, santa) == ["от его Санты", ERASED_BODY]
    assert bodies(group, 0) == [ERASED_BODY, "получатель отвечает"]
    assert progress_view(group.id, group.users[receiver])["santa"]["display_name"] == ANONYMIZED_NAME


def test_chat_is_erased_when_both_sides_are_gone(context):
    group = drawn()
    receiver = group.receiver[0]
    say(group, 0, "recipient", "подсказка")
    say(group, receiver, "santa", "ответ")

    remove(group, 0)
    remove(group, receiver)

    assert bodies(group, 0) == [ERASED_BODY, ERASED_BODY]


def test_all_groups_are_handled_at_once(context):
    group = drawn()
    second = add_group(["Другой"])
    db.session.add(Membership(group_id=second.id, user_id=group.users[0], role="member"))
    db.session.commit()

    remove(group, 0)

    assert count(Membership, Membership.user_id == group.users[0]) == 0
    assert count(Membership, Membership.group_id == second.id) == 1
    assert fresh_group(second.id).status == "OPEN"


def test_failure_rolls_back_every_group(context, monkeypatch):
    group = drawn()
    set_password(group.users[0])
    second = add_group(["Другой"])
    db.session.add(Membership(group_id=second.id, user_id=group.users[0], role="member"))
    db.session.commit()
    calls = []

    def broken(current, user_id):
        calls.append(current.id)
        if len(calls) == 2:
            raise RuntimeError("сбой")
        original(current, user_id)

    original = account.leave
    monkeypatch.setattr(account, "leave", broken)

    with pytest.raises(RuntimeError):
        delete_account(group.users[0], PASSWORD)

    assert count(Membership, Membership.user_id == group.users[0]) == 2
    assert db.session.get(User, group.users[0]) is not None


def test_concurrent_deletions_do_not_deadlock_or_leave_two_organizers(app):
    with app.app_context():
        group = drawn()
        shared = add_group(["Третий"])
        db.session.add_all(Membership(group_id=shared.id, user_id=group.users[index]) for index in (0, 1))
        db.session.commit()
        for index in (0, 1):
            set_password(group.users[index])

    def run(user_id):
        with app.app_context():
            delete_account(user_id, PASSWORD)

    with ThreadPoolExecutor(4) as pool:
        # Каждый запрос отправлен дважды, как при двойном нажатии
        list(pool.map(run, [group.users[0], group.users[1]] * 2, timeout=30))

    with app.app_context():
        assert count(User, User.id.in_(group.users[:2])) == 0
        for group_id in (group.id, shared.id):
            assert count(Membership, Membership.group_id == group_id, Membership.role == "organizer") == 1


def test_draw_and_deletion_do_not_produce_partial_pairs(app):
    with app.app_context():
        group = add_group(NAMES)
        set_password(group.users[3])

    def draw():
        with app.app_context():
            run_draw(group.id, group.users[0])

    def delete():
        with app.app_context():
            delete_account(group.users[3], PASSWORD)

    with ThreadPoolExecutor(2) as pool:
        for future in [pool.submit(draw), pool.submit(delete)]:
            future.result(timeout=30)

    with app.app_context():
        members = count(Membership, Membership.group_id == group.id)
        # Либо удаление раньше (три участника), либо жеребьевка раньше (четыре, один обезличен)
        assert count(Assignment) == members
        assert count(Membership, Membership.user_id.is_(None)) == members - 3
        assert db.session.get(Group, group.id).status == "DRAWN"


def test_deleted_account_cannot_be_used_and_email_is_free(app):
    with app.app_context():
        group = add_group(NAMES)
        email = set_password(group.users[1])
    client = app.test_client()
    other_session = login(app, group.users[1])
    assert sign_in(client, email).status_code == 302
    token = CSRF_META.search(client.get("/profile").get_data(as_text=True)).group(1)

    wrong = client.post("/profile/delete", data={"csrf_token": token, "password": "wrong"})
    assert wrong.status_code == 422 and "Неверный пароль." in wrong.get_data(as_text=True)
    response = client.post("/profile/delete", data={"csrf_token": token, "password": PASSWORD})
    assert response.status_code == 303 and response.headers["Location"] == "/login"

    for session in (client, other_session):
        assert session.get("/profile").status_code == 302
        assert session.get(f"/groups/{group.id}").status_code == 302
    assert "Аккаунт удалён." in client.get("/login").get_data(as_text=True)
    assert sign_in(client, email).status_code != 302
    with app.app_context():
        db.session.add(User(email=email, password_hash="hash", display_name="Снова"))
        db.session.commit()


def test_guest_cannot_delete_anything(app):
    with app.app_context():
        add_group(NAMES)
    client = app.test_client()
    response = client.post("/profile/delete", data={"csrf_token": login_token(client), "password": PASSWORD})

    assert response.status_code == 302

    with app.app_context():
        assert count(User) == len(NAMES)
