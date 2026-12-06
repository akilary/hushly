from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from flask import Blueprint, Flask, flash
from flask.testing import FlaskClient
from sqlalchemy import event, text
from werkzeug.test import TestResponse

from app.extensions import db
from app.models import Group, Invitation, Membership, User, utc_now
from app.services import groups as group_service
from app.services.groups import GroupConflictError, GroupForbiddenError, InviteInvalidError

CSRF_META_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)">')
JOIN_TOKEN_RE = re.compile(r"/join/([A-Za-z0-9_-]+)")


@pytest.fixture
def groups_app(app: Flask) -> Iterator[Flask]:
    """Создаёт таблицы в тестовой БД приложения из штатной фабрики"""
    with app.app_context():
        event.listen(db.engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        db.create_all()
    yield app


def _csrf_token(client: FlaskClient, path: str = "/login") -> str:
    """Извлекает CSRF-токен из мета-тега указанной страницы"""
    resp = client.get(path)
    assert resp.status_code == 200
    match = CSRF_META_RE.search(resp.get_data(as_text=True))
    assert match is not None
    return match.group(1)


def _register_user(client: FlaskClient, *, name: str, email: str, password: str = "Password123!") -> None:
    """Регистрирует пользователя и открывает его сессию в тестовом клиенте"""
    token = _csrf_token(client, "/register")
    resp = client.post(
        "/register",
        data={"csrf_token": token, "name": name, "email": email, "password": password},
    )
    assert resp.status_code == 302


def _create_group(
    client: FlaskClient,
    *,
    name: str = "Команда разработки",
    budget: str = "10000",
    draw_at: str = "2026-12-20T18:00",
    exchange_at: str = "2026-12-28T19:00",
    auto_draw: bool = False,
) -> TestResponse:
    """Отправляет форму создания группы с валидным CSRF-токеном"""
    token = _csrf_token(client, "/groups/new")
    data = {
        "csrf_token": token,
        "name": name,
        "budget": budget,
        "draw_at": draw_at,
        "exchange_at": exchange_at,
    }
    if auto_draw:
        data["auto_draw"] = "1"
    return client.post("/groups/new", data=data)


def _extract_group_id(resp: TestResponse) -> uuid.UUID:
    """Извлекает UUID созданной группы из заголовка Location"""
    assert resp.status_code == 302
    location = resp.headers["Location"]
    return uuid.UUID(location.rstrip("/").split("/")[-1])


def _issue_invite(client: FlaskClient, group_id: uuid.UUID) -> tuple[TestResponse, str]:
    """Выпускает ссылку-приглашение и возвращает ответ вместе с токеном"""
    token = _csrf_token(client, f"/groups/{group_id}")
    resp = client.post(f"/groups/{group_id}/invite", data={"csrf_token": token})
    assert resp.status_code == 200
    match = JOIN_TOKEN_RE.search(resp.get_data(as_text=True))
    assert match is not None
    return resp, match.group(1)


def test_create_group_assigns_organizer_and_renders_index_and_detail(groups_app: Flask) -> None:
    """Проверяет создание группы, роль организатора и отображение списка и карточки группы"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")

    resp = _create_group(client, name="  Отдел продукта  ", budget="10000", auto_draw=True)
    group_id = _extract_group_id(resp)

    with groups_app.app_context():
        group = db.session.get(Group, group_id)
        assert group is not None
        assert group.name == "Отдел продукта"
        assert group.budget == Decimal("10000.00")
        assert group.auto_draw is True
        assert group.status == "OPEN"
        memberships = db.session.execute(
            db.select(Membership).where(Membership.group_id == group_id)
        ).scalars().all()
        assert len(memberships) == 1
        assert memberships[0].role == "organizer"
        assert memberships[0].status == "active"

    index_resp = client.get("/groups")
    assert index_resp.status_code == 200
    index_html = index_resp.get_data(as_text=True)
    assert "Отдел продукта" in index_html
    assert "Организатор" in index_html
    assert f"/groups/{group_id}" in index_html

    detail_resp = client.get(f"/groups/{group_id}")
    assert detail_resp.status_code == 200
    detail_html = detail_resp.get_data(as_text=True)
    assert "Отдел продукта" in detail_html
    assert "10 000 ₸" in detail_html
    assert "20.12.2026, 18:00" in detail_html
    assert "28.12.2026, 19:00" in detail_html
    assert "Алиса" in detail_html
    assert "Создать ссылку" in detail_html


@pytest.mark.parametrize(
    "name, budget, draw_at, exchange_at",
    [
        ("", "5000", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("   ", "5000", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("А" * 121, "5000", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "abc", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "0", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "-500", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "NaN", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "Infinity", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "-Infinity", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "10000000000", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "1e5", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "1500,505", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "1 50,00", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "10.001", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "0.001", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "100_000", "2026-12-20T18:00", "2026-12-28T19:00"),
        ("Группа", "5000", "", "2026-12-28T19:00"),
        ("Группа", "5000", "2026-12-20", "2026-12-28T19:00"),
        ("Группа", "5000", "not-a-date", "2026-12-28T19:00"),
        ("Группа", "5000", "2026-12-20T18:00", ""),
        ("Группа", "5000", "2026-12-20T18:00", "2026-12-20T18:00"),
        ("Группа", "5000", "2026-12-28T19:00", "2026-12-20T18:00"),
    ],
)
def test_create_group_validation_returns_422(
    groups_app: Flask,
    name: str,
    budget: str,
    draw_at: str,
    exchange_at: str,
) -> None:
    """Проверяет возврат 422 при невалидных параметрах новой группы"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")

    resp = _create_group(client, name=name, budget=budget, draw_at=draw_at, exchange_at=exchange_at)
    assert resp.status_code == 422

    with groups_app.app_context():
        assert db.session.execute(db.select(Group)).scalars().all() == []


@pytest.mark.parametrize(
    "budget_raw, expected",
    [
        ("0.01", Decimal("0.01")),
        ("5 000.50", Decimal("5000.50")),
        ("1500,50", Decimal("1500.50")),
        ("15 000,5", Decimal("15000.50")),
        ("9999999999.99", Decimal("9999999999.99")),
    ],
)
def test_create_group_accepts_boundary_budgets(groups_app: Flask, budget_raw: str, expected: Decimal) -> None:
    """Проверяет допустимые граничные значения бюджета по модели Group"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")

    group_id = _extract_group_id(_create_group(client, budget=budget_raw))
    with groups_app.app_context():
        group = db.session.get(Group, group_id)
        assert group is not None
        assert group.budget == expected


def test_invite_stores_only_hash_and_regeneration_revokes_previous(groups_app: Flask) -> None:
    """Проверяет хранение только SHA-256 хеша токена и отзыв старой ссылки при перевыпуске"""
    organizer = groups_app.test_client()
    guest = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    resp1, token1 = _issue_invite(organizer, group_id)
    assert "Обновить ссылку" in resp1.get_data(as_text=True)

    expected_hash1 = hashlib.sha256(token1.encode("utf-8")).hexdigest()
    with groups_app.app_context():
        invites = db.session.execute(db.select(Invitation).where(Invitation.group_id == group_id)).scalars().all()
        assert len(invites) == 1
        assert invites[0].token_hash == expected_hash1
        assert len(invites[0].token_hash) == 64
        assert invites[0].token_hash != token1
        assert invites[0].active is True

    # При обычной загрузке страницы группы сырой токен не раскрывается повторно
    detail_html = organizer.get(f"/groups/{group_id}").get_data(as_text=True)
    assert "Активно" in detail_html
    assert token1 not in detail_html

    _, token2 = _issue_invite(organizer, group_id)
    assert token2 != token1

    with groups_app.app_context():
        old_inv = db.session.execute(
            db.select(Invitation).where(Invitation.token_hash == expected_hash1)
        ).scalar_one()
        new_inv = db.session.execute(
            db.select(Invitation).where(Invitation.token_hash == hashlib.sha256(token2.encode("utf-8")).hexdigest())
        ).scalar_one()
        assert old_inv.active is False
        assert new_inv.active is True

    assert guest.get(f"/join/{token1}").status_code == 404
    assert guest.get(f"/join/{token2}").status_code == 200


def test_revoke_invite_deactivates_active_link(groups_app: Flask) -> None:
    """Проверяет отзыв действующей ссылки-приглашения"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)
    assert member.get(f"/join/{invite_token}").status_code == 200

    csrf = _csrf_token(organizer, f"/groups/{group_id}")
    revoke_resp = organizer.post(f"/groups/{group_id}/invite/revoke", data={"csrf_token": csrf})
    assert revoke_resp.status_code == 200
    assert "Не создано" in revoke_resp.get_data(as_text=True)

    assert member.get(f"/join/{invite_token}").status_code == 404
    member_csrf = _csrf_token(member, "/groups")
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 404


def test_two_accounts_in_one_group_one_in_two_and_idempotent_rejoin(groups_app: Flask) -> None:
    """Проверяет участие в двух группах, состав участников и повторное вступление без дубликата"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    g1 = _extract_group_id(_create_group(organizer, name="Команда А", budget="5000"))
    g2 = _extract_group_id(_create_group(organizer, name="Команда Б", budget="15000"))
    _, tok1 = _issue_invite(organizer, g1)
    _, tok2 = _issue_invite(organizer, g2)

    csrf_m = _csrf_token(member, f"/join/{tok1}")
    join1 = member.post(f"/join/{tok1}", data={"csrf_token": csrf_m})
    assert join1.status_code == 302
    assert join1.headers["Location"].endswith(f"/groups/{g1}")

    csrf_m2 = _csrf_token(member, f"/join/{tok2}")
    join2 = member.post(f"/join/{tok2}", data={"csrf_token": csrf_m2})
    assert join2.status_code == 302
    assert join2.headers["Location"].endswith(f"/groups/{g2}")

    # Повторное вступление участником и организатором перенаправляет без дубликата
    rejoin_member = member.post(f"/join/{tok1}", data={"csrf_token": csrf_m})
    assert rejoin_member.status_code == 302
    assert rejoin_member.headers["Location"].endswith(f"/groups/{g1}")

    csrf_org = _csrf_token(organizer, f"/join/{tok1}")
    rejoin_org = organizer.post(f"/join/{tok1}", data={"csrf_token": csrf_org})
    assert rejoin_org.status_code == 302
    assert rejoin_org.headers["Location"].endswith(f"/groups/{g1}")

    with groups_app.app_context():
        g1_members = db.session.execute(
            db.select(Membership).where(Membership.group_id == g1)
        ).scalars().all()
        assert len(g1_members) == 2
        assert sorted(m.role for m in g1_members) == ["member", "organizer"]

    member_groups_html = member.get("/groups").get_data(as_text=True)
    assert "Команда А" in member_groups_html
    assert "Команда Б" in member_groups_html

    member_detail_html = member.get(f"/groups/{g1}").get_data(as_text=True)
    assert "Алиса" in member_detail_html
    assert "Борис" in member_detail_html
    assert "alice@example.test" not in member_detail_html
    assert "Создать ссылку" not in member_detail_html
    assert "Запустить жеребьёвку" not in member_detail_html


def test_access_control_outsider_404_and_member_403(groups_app: Flask) -> None:
    """Проверяет 404 посторонним и 403 обычному участнику на действиях организатора"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    outsider = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")
    _register_user(outsider, name="Виктор", email="viktor@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)

    csrf_member = _csrf_token(member, f"/join/{invite_token}")
    assert member.post(f"/join/{invite_token}", data={"csrf_token": csrf_member}).status_code == 302

    csrf_outsider = _csrf_token(outsider, "/groups")
    assert outsider.get(f"/groups/{group_id}").status_code == 404
    assert outsider.get(f"/groups/{uuid.uuid4()}").status_code == 404
    assert outsider.post(f"/groups/{group_id}/invite", data={"csrf_token": csrf_outsider}).status_code == 404
    assert outsider.post(f"/groups/{group_id}/invite/revoke", data={"csrf_token": csrf_outsider}).status_code == 404

    assert member.get(f"/groups/{group_id}").status_code == 200
    assert member.post(f"/groups/{group_id}/invite", data={"csrf_token": csrf_member}).status_code == 403
    assert member.post(f"/groups/{group_id}/invite/revoke", data={"csrf_token": csrf_member}).status_code == 403


def test_expired_and_unknown_invites_return_404(groups_app: Flask) -> None:
    """Проверяет 404 для неизвестной и истекшей ссылки-приглашения"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)

    member_csrf = _csrf_token(member, "/groups")
    assert member.get("/join/unknown-token-123").status_code == 404
    assert member.post("/join/unknown-token-123", data={"csrf_token": member_csrf}).status_code == 404

    with groups_app.app_context():
        inv = db.session.execute(db.select(Invitation).where(Invitation.group_id == group_id)).scalar_one()
        inv.expires_at = utc_now() - timedelta(minutes=1)
        db.session.commit()

    assert member.get(f"/join/{invite_token}").status_code == 404
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 404
    assert "Не создано" in organizer.get(f"/groups/{group_id}").get_data(as_text=True)


def test_non_open_group_blocks_invite_and_join_with_409(groups_app: Flask) -> None:
    """Проверяет 409 при управлении приглашением и вступлении в группу не в статусе OPEN"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)

    with groups_app.app_context():
        group = db.session.get(Group, group_id)
        assert group is not None
        group.status = "DRAWN"
        db.session.commit()

    org_csrf = _csrf_token(organizer, f"/groups/{group_id}")
    assert organizer.post(f"/groups/{group_id}/invite", data={"csrf_token": org_csrf}).status_code == 409
    assert organizer.post(f"/groups/{group_id}/invite/revoke", data={"csrf_token": org_csrf}).status_code == 409

    member_csrf = _csrf_token(member, "/groups")
    join_get = member.get(f"/join/{invite_token}")
    assert join_get.status_code == 409
    assert "Вступить в группу" not in join_get.get_data(as_text=True)

    join_post = member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf})
    assert join_post.status_code == 409

    with groups_app.app_context():
        assert len(db.session.execute(db.select(Membership).where(Membership.group_id == group_id)).scalars().all()) == 1


def test_join_preview_for_guest_and_unauthenticated_access(groups_app: Flask) -> None:
    """Проверяет предпросмотр приглашения для гостя и защиту маршрутов групп без сессии"""
    organizer = groups_app.test_client()
    guest = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")

    group_id = _extract_group_id(_create_group(organizer, name="Тайный обмен", budget="7500"))
    _, invite_token = _issue_invite(organizer, group_id)

    preview = guest.get(f"/join/{invite_token}")
    assert preview.status_code == 200
    preview_html = preview.get_data(as_text=True)
    assert "Тайный обмен" in preview_html
    assert "7 500 ₸" in preview_html
    assert f"/login?next=/join/{invite_token}" in preview_html
    assert "Вступить в группу" not in preview_html

    guest_csrf = _csrf_token(guest, f"/join/{invite_token}")
    post_browser = guest.post(f"/join/{invite_token}", data={"csrf_token": guest_csrf})
    assert post_browser.status_code == 302
    assert "/login" in post_browser.headers["Location"]

    post_htmx = guest.post(
        f"/join/{invite_token}",
        data={"csrf_token": guest_csrf},
        headers={"HX-Request": "true"},
    )
    assert post_htmx.status_code == 401
    assert "/login" in post_htmx.headers["HX-Redirect"]

    for path in ("/groups", "/groups/new", f"/groups/{group_id}"):
        browser_resp = guest.get(path)
        assert browser_resp.status_code == 302
        assert "/login" in browser_resp.headers["Location"]

        htmx_resp = guest.get(path, headers={"HX-Request": "true"})
        assert htmx_resp.status_code == 401
        assert "/login" in htmx_resp.headers["HX-Redirect"]


def test_csrf_enforced_on_group_post_routes(groups_app: Flask) -> None:
    """Проверяет обязательность CSRF-токена на всех изменяющих маршрутах групп"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")
    group_id = _extract_group_id(_create_group(client))
    _, invite_token = _issue_invite(client, group_id)

    assert client.post("/groups/new", data={"name": "Без CSRF"}).status_code == 400
    assert client.post(f"/groups/{group_id}/invite").status_code == 400
    assert client.post(f"/groups/{group_id}/invite/revoke").status_code == 400
    assert client.post(f"/join/{invite_token}").status_code == 400


def test_groups_list_order_and_anonymized_member_rendering(groups_app: Flask) -> None:
    """Проверяет сортировку групп от новых к старым и отображение обезличенного участника"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")

    old_id = _extract_group_id(_create_group(client, name="Старая группа"))
    new_id = _extract_group_id(_create_group(client, name="Новая группа"))

    with groups_app.app_context():
        old_group = db.session.get(Group, old_id)
        new_group = db.session.get(Group, new_id)
        assert old_group is not None and new_group is not None
        old_group.created_at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        new_group.created_at = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
        db.session.add(Membership(group_id=new_id, user_id=None, role="member", status="active"))
        db.session.commit()

    index_html = client.get("/groups").get_data(as_text=True)
    assert index_html.index("Новая группа") < index_html.index("Старая группа")

    detail_html = client.get(f"/groups/{new_id}").get_data(as_text=True)
    assert "Удалённый участник" in detail_html


def test_leave_group_open_member_and_access_conflicts(groups_app: Flask) -> None:
    """Проверяет выход участника из открытой группы, запрет для организатора и статус 409/404"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    outsider = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")
    _register_user(outsider, name="Виктор", email="viktor@example.test")

    group_id = _extract_group_id(_create_group(organizer, name="Команда"))
    _, invite_token = _issue_invite(organizer, group_id)

    member_csrf = _csrf_token(member, f"/join/{invite_token}")
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 302

    assert "Выйти из группы" in member.get(f"/groups/{group_id}").get_data(as_text=True)
    assert "Выйти из группы" not in organizer.get(f"/groups/{group_id}").get_data(as_text=True)

    # Без CSRF выход отклоняется
    assert member.post(f"/groups/{group_id}/leave").status_code == 400

    outsider_csrf = _csrf_token(outsider, "/groups")
    assert outsider.post(f"/groups/{group_id}/leave", data={"csrf_token": outsider_csrf}).status_code == 404

    org_csrf = _csrf_token(organizer, f"/groups/{group_id}")
    assert organizer.post(f"/groups/{group_id}/leave", data={"csrf_token": org_csrf}).status_code == 409

    leave_resp = member.post(f"/groups/{group_id}/leave", data={"csrf_token": member_csrf})
    assert leave_resp.status_code == 302
    assert leave_resp.headers["Location"].endswith("/groups")
    assert member.get(f"/groups/{group_id}").status_code == 404

    # Повторно вступаем и проверяем запрет выхода после смены статуса на DRAWN
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 302
    with groups_app.app_context():
        group = db.session.get(Group, group_id)
        assert group is not None
        group.status = "DRAWN"
        db.session.commit()

    assert "Выйти из группы" not in member.get(f"/groups/{group_id}").get_data(as_text=True)
    assert member.post(f"/groups/{group_id}/leave", data={"csrf_token": member_csrf}).status_code == 409


def test_populate_existing_refreshes_cached_entities_under_lock(groups_app: Flask) -> None:
    """Проверяет обновление кешированных Group, Invitation и Membership через populate_existing=True"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)
    member_csrf = _csrf_token(member, f"/join/{invite_token}")
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 302

    with groups_app.app_context():
        alice = db.session.execute(db.select(User).where(User.email == "alice@example.test")).scalar_one()
        boris = db.session.execute(db.select(User).where(User.email == "boris@example.test")).scalar_one()

        cached_group = db.session.get(Group, group_id)
        assert cached_group is not None and cached_group.status == "OPEN"
        with db.engine.begin() as conn:
            conn.execute(text("UPDATE groups SET status = 'DRAWN' WHERE id = :gid"), {"gid": group_id.hex})

        with pytest.raises(GroupConflictError):
            group_service.create_invite(group_id, alice.id)
        with pytest.raises(GroupConflictError):
            group_service.revoke_invite(group_id, alice.id)
        with pytest.raises(GroupConflictError):
            group_service.join_group_by_token(invite_token, boris.id)
        with pytest.raises(GroupConflictError):
            group_service.leave_group(group_id, boris.id)

        with db.engine.begin() as conn:
            conn.execute(text("UPDATE groups SET status = 'OPEN' WHERE id = :gid"), {"gid": group_id.hex})
        db.session.expire_all()

        # Кешируем Invitation и отзываем её в обход identity map
        cached_inv = db.session.execute(db.select(Invitation).where(Invitation.group_id == group_id)).scalar_one()
        assert cached_inv.active is True
        with db.engine.begin() as conn:
            conn.execute(text("UPDATE invitations SET active = 0 WHERE id = :iid"), {"iid": cached_inv.id.hex})
        with pytest.raises(InviteInvalidError):
            group_service.join_group_by_token(invite_token, boris.id)

        # Кешируем Membership и меняем роли в обход identity map
        alice_mem = db.session.execute(
            db.select(Membership).where(Membership.group_id == group_id, Membership.user_id == alice.id)
        ).scalar_one()
        boris_mem = db.session.execute(
            db.select(Membership).where(Membership.group_id == group_id, Membership.user_id == boris.id)
        ).scalar_one()
        with db.engine.begin() as conn:
            conn.execute(text("UPDATE memberships SET role = 'member' WHERE id = :mid"), {"mid": alice_mem.id.hex})
            conn.execute(text("UPDATE memberships SET role = 'organizer' WHERE id = :mid"), {"mid": boris_mem.id.hex})

        with pytest.raises(GroupForbiddenError):
            group_service.create_invite(group_id, alice.id)
        with pytest.raises(GroupForbiddenError):
            group_service.revoke_invite(group_id, alice.id)
        with pytest.raises(GroupConflictError):
            group_service.leave_group(group_id, boris.id)


def test_write_services_rollback_and_keep_session_usable_on_any_error(
    groups_app: Flask,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяет rollback при любых ошибках записи и работоспособность сессии после отката"""
    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")
    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)

    with groups_app.app_context():
        alice = db.session.execute(db.select(User).where(User.email == "alice@example.test")).scalar_one()
        boris = db.session.execute(db.select(User).where(User.email == "boris@example.test")).scalar_one()

        with pytest.raises(group_service.UserGoneError):
            group_service.create_group(
                uuid.uuid4(),
                name="Сиротская",
                budget_raw="1000",
                draw_at_raw="2026-12-20T18:00",
                exchange_at_raw="2026-12-28T19:00",
                auto_draw=False,
            )
        assert db.session.execute(db.select(Group).where(Group.name == "Сиротская")).scalar_one_or_none() is None

        rollback_calls = []
        original_rollback = db.session.rollback

        def tracked_rollback() -> None:
            rollback_calls.append(True)
            original_rollback()

        def failing_commit() -> None:
            raise RuntimeError("unexpected failure")

        monkeypatch.setattr(db.session, "rollback", tracked_rollback)
        monkeypatch.setattr(db.session, "commit", failing_commit)

        for action in (
            lambda: group_service.create_group(
                alice.id,
                name="Не сохранённая",
                budget_raw="1000",
                draw_at_raw="2026-12-20T18:00",
                exchange_at_raw="2026-12-28T19:00",
                auto_draw=False,
            ),
            lambda: group_service.create_invite(group_id, alice.id),
            lambda: group_service.revoke_invite(group_id, alice.id),
            lambda: group_service.join_group_by_token(invite_token, boris.id),
        ):
            before = len(rollback_calls)
            with pytest.raises(RuntimeError, match="unexpected failure"):
                action()
            assert len(rollback_calls) > before
            assert db.session.execute(db.select(Group.status).where(Group.id == group_id)).scalar_one() == "OPEN"

        monkeypatch.undo()
        joined_id, joined = group_service.join_group_by_token(invite_token, boris.id)
        assert joined_id == group_id and joined is True

        rollback_calls.clear()
        monkeypatch.setattr(db.session, "rollback", tracked_rollback)
        monkeypatch.setattr(db.session, "commit", failing_commit)
        with pytest.raises(RuntimeError, match="unexpected failure"):
            group_service.leave_group(group_id, boris.id)
        assert len(rollback_calls) >= 1
        assert db.session.execute(db.select(Group.status).where(Group.id == group_id)).scalar_one() == "OPEN"


def test_detail_exclusions_htmx_loader_flash_and_draw_run_url(groups_app: Flask) -> None:
    """Проверяет HTMX-загрузку исключений, flash-сообщения и резолв draw.run в detail.html"""
    if "draw" not in groups_app.blueprints:
        draw_bp = Blueprint("draw", __name__)

        @draw_bp.post("/groups/<uuid:group_id>/draw")
        def run(group_id: uuid.UUID) -> str:
            """Заглушка маршрута запуска жеребьёвки для проверки url_for"""
            return str(group_id)

        groups_app.register_blueprint(draw_bp)

    @groups_app.get("/_test/flash-draw")
    def flash_draw() -> str:
        """Создаёт тестовые flash-уведомления результата жеребьёвки"""
        flash("Жеребьёвка выполнена.", "success")
        flash("Невозможно распределить пары.", "error")
        return "ok"

    organizer = groups_app.test_client()
    member = groups_app.test_client()
    _register_user(organizer, name="Алиса", email="alice@example.test")
    _register_user(member, name="Борис", email="boris@example.test")

    group_id = _extract_group_id(_create_group(organizer))
    _, invite_token = _issue_invite(organizer, group_id)
    member_csrf = _csrf_token(member, f"/join/{invite_token}")
    assert member.post(f"/join/{invite_token}", data={"csrf_token": member_csrf}).status_code == 302

    org_html = organizer.get(f"/groups/{group_id}").get_data(as_text=True)
    assert f'hx-get="/groups/{group_id}/exclusions"' in org_html
    assert 'hx-trigger="load"' in org_html

    member_html = member.get(f"/groups/{group_id}").get_data(as_text=True)
    assert f'hx-get="/groups/{group_id}/exclusions"' not in member_html

    assert organizer.get("/_test/flash-draw").status_code == 200
    after_flash = organizer.get(f"/groups/{group_id}").get_data(as_text=True)
    assert "Жеребьёвка выполнена." in after_flash
    assert "Невозможно распределить пары." in after_flash
    assert f'action="/groups/{group_id}/draw"' in after_flash


def test_unimplemented_links_are_inactive_and_budget_attrs_match_server(groups_app: Flask) -> None:
    """Проверяет отсутствие активных ссылок на нереализованные разделы и лимиты бюджета в HTML"""
    client = groups_app.test_client()
    _register_user(client, name="Алиса", email="alice@example.test")
    group_id = _extract_group_id(_create_group(client))

    new_html = client.get("/groups/new").get_data(as_text=True)
    assert 'data-min="0.01"' in new_html
    assert 'data-max="9999999999.99"' in new_html
    assert 'data-step="1000"' in new_html
    assert 'inputmode="decimal"' in new_html

    for path in ("/groups", f"/groups/{group_id}", "/profile"):
        html = client.get(path).get_data(as_text=True)
        assert 'href="/"' in html
        assert 'href="/notifications"' in html

    assert 'action="/profile/delete"' in client.get("/profile").get_data(as_text=True)
    detail_html = client.get(f"/groups/{group_id}").get_data(as_text=True)
    assert f'href="/groups/{group_id}/wishlist"' in detail_html
    assert f'href="/groups/{group_id}/chats"' in detail_html
    assert f'href="/groups/{group_id}/progress"' in detail_html


def test_guest_navigation_has_no_notifications(groups_app: Flask) -> None:
    html = groups_app.test_client().get("/login").get_data(as_text=True)
    assert 'href="/notifications"' not in html
    assert "Уведомления" not in html
    assert "Скоро" not in html
    assert 'href="/register"' in html
