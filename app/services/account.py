import uuid

from sqlalchemy import delete, select, update
from werkzeug.security import check_password_hash

from app.extensions import db
from app.models import Assignment, Group, Invitation, Membership, Message, User, WishlistItem, utc_now
from app.services.groups import lock_group

ERASED_BODY = "Сообщение удалено"
ATTEMPTS = 3


class AccountPasswordError(Exception):
    pass


class AccountBusyError(Exception):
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


def delete_account(user_id: uuid.UUID, password: str) -> None:
    """Удаляет пользователя и его персональные данные во всех группах одной транзакцией"""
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
                    leave(group, user_id)
                # Уведомления удаляются каскадом
                db.session.execute(delete(User).where(User.id == user_id))
            db.session.commit()
            return
        except Exception:
            db.session.rollback()
            raise
    raise AccountBusyError("Не удалось удалить аккаунт: состав ваших групп изменился. Повторите попытку.")


def leave(group: Group, user_id: uuid.UUID) -> None:
    membership = db.session.scalar(
        select(Membership)
        .where(Membership.group_id == group.id, Membership.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    was_organizer = membership.role == "organizer"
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

    successor = db.session.scalar(
        select(Membership)
        .where(Membership.group_id == group.id, Membership.status == "active", Membership.user_id.is_not(None))
        .order_by(Membership.joined_at, Membership.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if successor is None:
        close_empty(group)
    elif was_organizer:
        successor.role = "organizer"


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
