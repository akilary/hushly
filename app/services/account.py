import uuid
from collections.abc import Mapping

from sqlalchemy import delete, select, update
from werkzeug.security import check_password_hash

from app.extensions import db
from app.models import Assignment, Group, Invitation, Membership, Message, User, WishlistItem, utc_now
from app.services.groups import lock_group
from app.services.lifecycle import ERASED_BODY

ATTEMPTS = 3


class AccountPasswordError(Exception):
    pass


class AccountBusyError(Exception):
    pass


class AccountSuccessorError(Exception):
    pass


def check_password(user_id: uuid.UUID, password: str) -> None:
    password_hash = db.session.scalar(select(User.password_hash).where(User.id == user_id))
    db.session.rollback()
    # Аккаунт уже удален параллельным повторным запросом: подтверждать нечего
    if password_hash is None:
        return
    if not check_password_hash(password_hash, password):
        raise AccountPasswordError("Неверный пароль.")


def member_group_ids(user_id: uuid.UUID) -> list[uuid.UUID]:
    query = select(Membership.group_id).where(Membership.user_id == user_id).order_by(Membership.group_id)
    return list(db.session.scalars(query))


def other_members(group_id: uuid.UUID, user_id: uuid.UUID):
    return (
        select(Membership.id, User.display_name)
        .join(User, User.id == Membership.user_id)
        .where(Membership.group_id == group_id, Membership.status == "active", Membership.user_id != user_id)
        .order_by(Membership.joined_at, Membership.id)
    )


def succession_choices(user_id: uuid.UUID) -> list[dict]:
    """Группы, где пользователь организатор и остаются другие участники: для каждой нужен выбранный преемник"""
    groups = db.session.execute(
        select(Group.id, Group.name)
        .join(Membership, Membership.group_id == Group.id)
        .where(Membership.user_id == user_id, Membership.status == "active", Membership.role == "organizer")
        .order_by(Group.created_at, Group.id)
    ).all()
    choices = []
    for group_id, name in groups:
        rows = db.session.execute(other_members(group_id, user_id))
        members = [{"id": row.id, "name": row.display_name} for row in rows]
        if members:
            choices.append({"group_id": group_id, "group_name": name, "members": members})
    return choices


def delete_account(user_id: uuid.UUID, password: str, successors: Mapping[uuid.UUID, uuid.UUID] | None = None) -> None:
    """Удаляет пользователя и его персональные данные во всех группах одной транзакцией

    successors: id группы -> id членства нового организатора; нужен для групп, где остаются другие участники.
    """
    check_password(user_id, password)
    for _ in range(ATTEMPTS):
        group_ids = member_group_ids(user_id)
        db.session.rollback()
        try:
            # Сначала все группы в едином порядке, затем пользователь: операция под блокировкой одной группы
            # может ждать строку пользователя (FK уведомления), поэтому обратный порядок дал бы взаимоблокировку
            groups = [lock_group(group_id) for group_id in group_ids]
            found = db.session.scalar(select(User.id).where(User.id == user_id).with_for_update())
            # После блокировки пользователя новые членства появиться не могут
            if member_group_ids(user_id) != group_ids:
                db.session.rollback()
                continue
            if found is not None:
                for group in groups:
                    leave(group, user_id, (successors or {}).get(group.id))
                # Уведомления удаляются каскадом
                db.session.execute(delete(User).where(User.id == user_id))
            db.session.commit()
            return
        except Exception:
            db.session.rollback()
            raise
    raise AccountBusyError("Не удалось удалить аккаунт: состав ваших групп изменился. Повторите попытку.")


def chosen_successor(group: Group, user_id: uuid.UUID, member_id: uuid.UUID | None) -> Membership | None:
    """Проверяет выбранного преемника под блокировкой группы; None — других участников не осталось"""
    candidates = {row.id for row in db.session.execute(other_members(group.id, user_id))}
    if not candidates:
        return None
    if member_id is None:
        raise AccountSuccessorError(f"Выберите нового организатора группы «{group.name}».")
    if member_id not in candidates:
        raise AccountSuccessorError(f"Выбранный участник больше не в группе «{group.name}». Выберите другого.")
    query = select(Membership).where(Membership.id == member_id).execution_options(populate_existing=True)
    return db.session.scalar(query)


def leave(group: Group, user_id: uuid.UUID, successor_id: uuid.UUID | None = None) -> None:
    membership = db.session.scalar(
        select(Membership)
        .where(Membership.group_id == group.id, Membership.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    was_organizer = membership.role == "organizer"
    # Проверка до изменений: при ошибке выбора транзакция откатывается целиком
    successor = chosen_successor(group, user_id, successor_id) if was_organizer else None
    if group.status == "OPEN":
        # Пар еще нет: членство удаляется вместе с вишлистом и исключениями (каскад)
        db.session.delete(membership)
    else:
        erase_messages(membership.id)
        db.session.execute(delete(WishlistItem).where(WishlistItem.membership_id == membership.id))
        membership.user_id = None
        membership.preferences = membership.unwanted_gifts = None
        membership.role = "member"
    db.session.flush()
    if successor is not None:
        successor.role = "organizer"
    elif was_organizer:
        close_empty(group)


def close_empty(group: Group) -> None:
    if group.status != "COMPLETED":
        group.status = "COMPLETED"
        group.completed_at = utc_now()
    db.session.execute(update(Invitation).where(Invitation.group_id == group.id).values(active=False))


def erase_messages(member_id: uuid.UUID) -> None:
    rows = db.session.execute(
        select(Assignment.id, Assignment.giver_id, Assignment.receiver_id, Assignment.revealed_at).where(
            (Assignment.giver_id == member_id) | (Assignment.receiver_id == member_id)
        )
    ).all()
    for row in rows:
        giving = row.giver_id == member_id
        partner_id = row.receiver_id if giving else row.giver_id
        partner_gone = db.session.scalar(select(Membership.user_id).where(Membership.id == partner_id)) is None
        conditions = [Message.assignment_id == row.id]
        if not partner_gone:
            # Замена текста нераскрывшегося Санты выдала бы получателю, кто именно удалил аккаунт
            if giving and row.revealed_at is None:
                continue
            conditions.append(Message.sender_role == ("giver" if giving else "receiver"))
        # Строки остаются: иначе номера seq выдавались бы повторно
        db.session.execute(update(Message).where(*conditions).values(body=ERASED_BODY))
