from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from flask import Flask
from flask_migrate import upgrade
from sqlalchemy import text

from app import create_app
from app.extensions import db
from app.models import Group, Invitation, Membership, User, utc_now
from app.services import groups as group_service
from app.services.groups import GroupConflictError, GroupForbiddenError, InviteInvalidError
from tests.conftest import MIGRATIONS, make_test_config

pytestmark = pytest.mark.integration


@pytest.fixture
def pg_ctx(test_database_url: str) -> Iterator[tuple[Flask, list[uuid.UUID], list[uuid.UUID]]]:
    """Готовит изолированный контекст PostgreSQL и удаляет созданные тестом записи"""
    app = create_app(make_test_config(test_database_url))
    created_groups = []
    created_users = []
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        try:
            yield app, created_groups, created_users
        finally:
            db.session.rollback()
            if created_groups:
                db.session.execute(db.delete(Invitation).where(Invitation.group_id.in_(created_groups)))
                db.session.execute(db.delete(Membership).where(Membership.group_id.in_(created_groups)))
                db.session.execute(db.delete(Group).where(Group.id.in_(created_groups)))
            if created_users:
                db.session.execute(db.delete(Membership).where(Membership.user_id.in_(created_users)))
                db.session.execute(db.delete(User).where(User.id.in_(created_users)))
            db.session.commit()
            db.session.remove()
            db.engine.dispose()


def _add_user(created_users: list[uuid.UUID], display_name: str) -> User:
    """Создаёт тестового пользователя в PostgreSQL и регистрирует его для очистки"""
    user = User(
        email=f"{uuid.uuid4().hex}@example.test",
        password_hash="test-hash",
        display_name=display_name,
    )
    db.session.add(user)
    db.session.commit()
    created_users.append(user.id)
    return user


def _add_group(created_groups: list[uuid.UUID], user_id: uuid.UUID, name: str = "Отдел") -> Group:
    """Создаёт группу через сервис групп и регистрирует её для очистки"""
    group = group_service.create_group(
        user_id,
        name=name,
        budget_raw="5000.50",
        draw_at_raw="2026-12-20T18:00",
        exchange_at_raw="2026-12-28T19:00",
        auto_draw=False,
    )
    created_groups.append(group.id)
    return group


def _assert_session_usable(group_id: uuid.UUID) -> None:
    """Проверяет, что текущая сессия SQLAlchemy работоспособна после отката ошибки"""
    status = db.session.execute(db.select(Group.status).where(Group.id == group_id)).scalar_one()
    assert status in ("OPEN", "DRAWN", "EXCHANGE", "COMPLETED")
    db.session.rollback()


def test_pg_preloaded_group_refreshed_under_lock(
    pg_ctx: tuple[Flask, list[uuid.UUID], list[uuid.UUID]],
) -> None:
    """Проверяет обновление заранее загруженной Group в PostgreSQL для всех write-операций"""
    _, created_groups, created_users = pg_ctx
    alice = _add_user(created_users, "Алиса")
    bob = _add_user(created_users, "Борис")
    group = _add_group(created_groups, alice.id)
    raw_token, _ = group_service.create_invite(group.id, alice.id)
    group_service.join_group_by_token(raw_token, bob.id)

    for action in (
        lambda: group_service.create_invite(group.id, alice.id),
        lambda: group_service.revoke_invite(group.id, alice.id),
        lambda: group_service.join_group_by_token(raw_token, bob.id),
        lambda: group_service.leave_group(group.id, bob.id),
    ):
        with db.engine.begin() as conn:
            conn.execute(text("UPDATE groups SET status = 'OPEN' WHERE id = :gid"), {"gid": group.id})
        db.session.expire_all()
        cached = db.session.get(Group, group.id)
        assert cached is not None and cached.status == "OPEN"

        # Меняем статус в отдельной транзакции PostgreSQL при закешированной Group в сессии
        with db.engine.begin() as conn:
            conn.execute(text("UPDATE groups SET status = 'DRAWN' WHERE id = :gid"), {"gid": group.id})

        with pytest.raises(GroupConflictError):
            action()
        _assert_session_usable(group.id)


def test_pg_preloaded_invitation_refreshed_under_lock(
    pg_ctx: tuple[Flask, list[uuid.UUID], list[uuid.UUID]],
) -> None:
    """Проверяет обновление заранее загруженной Invitation при вступлении в PostgreSQL"""
    _, created_groups, created_users = pg_ctx
    alice = _add_user(created_users, "Алиса")
    bob = _add_user(created_users, "Борис")
    group = _add_group(created_groups, alice.id)
    raw_token, _ = group_service.create_invite(group.id, alice.id)

    cached_group = db.session.get(Group, group.id)
    cached_inv = db.session.execute(
        db.select(Invitation).where(Invitation.group_id == group.id)
    ).scalar_one()
    assert cached_group is not None and cached_inv.active is True

    with db.engine.begin() as conn:
        conn.execute(text("UPDATE invitations SET active = false WHERE id = :iid"), {"iid": cached_inv.id})

    with pytest.raises(InviteInvalidError):
        group_service.join_group_by_token(raw_token, bob.id)
    _assert_session_usable(group.id)

    with db.engine.begin() as conn:
        conn.execute(text("UPDATE invitations SET active = true WHERE id = :iid"), {"iid": cached_inv.id})
    db.session.expire_all()
    refreshed_inv = db.session.get(Invitation, cached_inv.id)
    assert refreshed_inv is not None and refreshed_inv.active is True

    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE invitations SET expires_at = :exp WHERE id = :iid"),
            {"exp": utc_now() - timedelta(minutes=5), "iid": cached_inv.id},
        )

    with pytest.raises(InviteInvalidError):
        group_service.join_group_by_token(raw_token, bob.id)
    _assert_session_usable(group.id)
    assert db.session.execute(
        db.select(Membership).where(Membership.group_id == group.id, Membership.user_id == bob.id)
    ).scalar_one_or_none() is None


def test_pg_preloaded_membership_refreshed_under_lock(
    pg_ctx: tuple[Flask, list[uuid.UUID], list[uuid.UUID]],
) -> None:
    """Проверяет обновление заранее загруженной Membership при смене роли в PostgreSQL"""
    _, created_groups, created_users = pg_ctx
    alice = _add_user(created_users, "Алиса")
    bob = _add_user(created_users, "Борис")
    group = _add_group(created_groups, alice.id)
    raw_token, _ = group_service.create_invite(group.id, alice.id)
    group_service.join_group_by_token(raw_token, bob.id)

    alice_mem = db.session.execute(
        db.select(Membership).where(Membership.group_id == group.id, Membership.user_id == alice.id)
    ).scalar_one()
    bob_mem = db.session.execute(
        db.select(Membership).where(Membership.group_id == group.id, Membership.user_id == bob.id)
    ).scalar_one()
    assert alice_mem.role == "organizer"
    assert bob_mem.role == "member"

    with db.engine.begin() as conn:
        conn.execute(text("UPDATE memberships SET role = 'member' WHERE id = :mid"), {"mid": alice_mem.id})
        conn.execute(text("UPDATE memberships SET role = 'organizer' WHERE id = :mid"), {"mid": bob_mem.id})

    with pytest.raises(GroupForbiddenError):
        group_service.create_invite(group.id, alice.id)
    _assert_session_usable(group.id)

    with pytest.raises(GroupForbiddenError):
        group_service.revoke_invite(group.id, alice.id)
    _assert_session_usable(group.id)

    with pytest.raises(GroupConflictError):
        group_service.leave_group(group.id, bob.id)
    _assert_session_usable(group.id)


def test_pg_session_usable_after_integrity_and_unexpected_errors(
    pg_ctx: tuple[Flask, list[uuid.UUID], list[uuid.UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверяет rollback при реальной ошибке БД и произвольном исключении в PostgreSQL"""
    _, created_groups, created_users = pg_ctx
    alice = _add_user(created_users, "Алиса")
    bob = _add_user(created_users, "Борис")
    group = _add_group(created_groups, alice.id)
    raw_token, _ = group_service.create_invite(group.id, alice.id)

    # Несуществующий пользователь (например, удаленный параллельно) дает доменную ошибку, а не нарушение FK
    with pytest.raises(group_service.UserGoneError):
        group_service.create_group(
            uuid.uuid4(),
            name="Сиротская группа",
            budget_raw="1000",
            draw_at_raw="2026-12-20T18:00",
            exchange_at_raw="2026-12-28T19:00",
            auto_draw=False,
        )
    assert db.session.execute(db.select(Group).where(Group.name == "Сиротская группа")).scalar_one_or_none() is None
    _assert_session_usable(group.id)

    def boom() -> None:
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(db.session, "commit", boom)
    for action in (
        lambda: group_service.create_group(
            alice.id,
            name="Не сохранённая",
            budget_raw="1000",
            draw_at_raw="2026-12-20T18:00",
            exchange_at_raw="2026-12-28T19:00",
            auto_draw=False,
        ),
        lambda: group_service.create_invite(group.id, alice.id),
        lambda: group_service.revoke_invite(group.id, alice.id),
        lambda: group_service.join_group_by_token(raw_token, bob.id),
    ):
        with pytest.raises(RuntimeError, match="unexpected failure"):
            action()
        _assert_session_usable(group.id)

    monkeypatch.undo()
    group_id, joined = group_service.join_group_by_token(raw_token, bob.id)
    assert group_id == group.id and joined is True

    monkeypatch.setattr(db.session, "commit", boom)
    with pytest.raises(RuntimeError, match="unexpected failure"):
        group_service.leave_group(group.id, bob.id)
    _assert_session_usable(group.id)
