import logging
import uuid
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import and_, exists, or_, select, update
from sqlalchemy.orm import aliased

from app.extensions import db
from app.config import DEFAULT_MESSAGE_RETENTION_DAYS
from app.models import Assignment, Group, Membership, Message, Notification, User, utc_now
from app.services.draw_service import ANONYMIZED_NAME, draw_locked_group
from app.services.groups import GroupConflictError, GroupNotFoundError, lock_group, progress_counts
from app.services.notifications import add_notifications

ERASED_BODY = "Сообщение удалено"
REMINDER_LEAD = timedelta(hours=24)
COMPLETION_DELAY = timedelta(hours=24)
PURCHASE_STATUSES = ("DRAWN", "EXCHANGE")
RECEIVE_STATUSES = ("EXCHANGE",)
REVEAL_STATUSES = ("EXCHANGE", "COMPLETED")

log = logging.getLogger(__name__)


class GiftStateError(Exception):
    pass


def due_group_ids(now: datetime) -> list[uuid.UUID]:
    reminded = exists().where(Notification.group_id == Group.id, Notification.kind == "exchange_soon")
    due = or_(
        and_(Group.status == "OPEN", Group.auto_draw, Group.draw_at <= now, Group.exchange_at > now),
        and_(Group.status == "DRAWN", Group.exchange_at <= now + REMINDER_LEAD, ~reminded),
        and_(Group.status == "DRAWN", Group.exchange_at <= now),
        and_(Group.status == "EXCHANGE", Group.exchange_at <= now - COMPLETION_DELAY),
    )
    ids = db.session.scalars(select(Group.id).where(due).order_by(Group.exchange_at, Group.id)).all()
    # Кандидаты читаются без блокировки: каждая группа затем обрабатывается своей транзакцией
    db.session.rollback()
    return list(ids)


def member_user_ids(group_id: uuid.UUID, *conditions) -> list[uuid.UUID]:
    query = select(Membership.user_id).where(
        Membership.group_id == group_id, Membership.status == "active", Membership.user_id.is_not(None), *conditions
    )
    return list(db.session.scalars(query))


def apply_due_steps(group: Group, now: datetime) -> list[str]:
    done = []
    if group.status == "OPEN" and group.auto_draw and group.draw_at <= now < group.exchange_at:
        organizers = member_user_ids(group.id, Membership.role == "organizer")
        if draw_locked_group(group, organizers, now) is None:
            done.append("drawn")
        else:
            # Одна автоматическая попытка: иначе первое же вступление запустит необратимую жеребьевку на двоих
            group.auto_draw = False
            done.append("auto_draw_failed")
    if group.status == "DRAWN" and group.exchange_at - REMINDER_LEAD <= now < group.exchange_at:
        add_notifications(member_user_ids(group.id), group.id, "exchange_soon", str(group.id))
        done.append("exchange_soon")
    if group.status == "DRAWN" and now >= group.exchange_at:
        group.status = "EXCHANGE"
        done.append("exchange")
    if group.status == "EXCHANGE":
        # Ручная жеребьевка после даты вручения не должна закрыть группу на следующем же проходе
        started = max(group.exchange_at, group.drawn_at or group.exchange_at)
        if now >= started + COMPLETION_DELAY:
            group.status = "COMPLETED"
            group.completed_at = now
            done.append("completed")
    return done


def advance_group(group_id: uuid.UUID, now: datetime) -> list[str]:
    try:
        # K11: все условия перехода проверяются по строке, перечитанной под блокировкой
        group = lock_group(group_id)
        done = [] if group is None else apply_due_steps(group, now)
        db.session.commit()
        return done
    except Exception:
        db.session.rollback()
        raise


def expired_group_ids(now: datetime, days: int) -> list[uuid.UUID]:
    unerased = (
        select(Message.id)
        .join(Assignment, Assignment.id == Message.assignment_id)
        .where(Assignment.group_id == Group.id, Message.body != ERASED_BODY)
    )
    query = select(Group.id).where(
        Group.status == "COMPLETED", Group.completed_at <= now - timedelta(days=days), exists(unerased)
    )
    ids = db.session.scalars(query.order_by(Group.completed_at, Group.id)).all()
    db.session.rollback()
    return list(ids)


def erase_group_messages(group_id: uuid.UUID, now: datetime, days: int) -> int:
    """Единая политика хранения: текст всех сообщений завершенной группы, независимо от удалений аккаунтов"""
    try:
        group = lock_group(group_id)
        # Срок перечитывается под блокировкой (K11); строки и seq остаются, поэтому cursor и polling не ломаются
        if group is None or group.status != "COMPLETED" or group.completed_at > now - timedelta(days=days):
            db.session.commit()
            return 0
        chats = select(Assignment.id).where(Assignment.group_id == group_id)
        erase = update(Message).where(Message.assignment_id.in_(chats), Message.body != ERASED_BODY)
        result = db.session.execute(erase.values(body=ERASED_BODY))
        db.session.commit()
        return result.rowcount
    except Exception:
        db.session.rollback()
        raise


def run_tick(now: datetime) -> int:
    """Выполняет все наступившие переходы и возвращает число групп, обработка которых не удалась"""
    failed = 0
    for group_id in due_group_ids(now):
        try:
            done = advance_group(group_id, now)
        except Exception as error:
            # Только тип: текст и traceback ошибки БД содержат параметры запроса, то есть пары
            log.error("группа %s: ошибка %s", group_id, type(error).__name__)
            failed += 1
        else:
            if done:
                log.info("группа %s: %s", group_id, ", ".join(done))
    days = current_app.config.get("MESSAGE_RETENTION_DAYS", DEFAULT_MESSAGE_RETENTION_DAYS)
    for group_id in expired_group_ids(now, days):
        try:
            erased = erase_group_messages(group_id, now, days)
        except Exception as error:
            log.error("группа %s: очистка переписки, ошибка %s", group_id, type(error).__name__)
            failed += 1
        else:
            if erased:
                log.info("группа %s: переписка очищена (%d)", group_id, erased)
    return failed


def own_assignment(group_id: uuid.UUID, user_id: uuid.UUID, side) -> Assignment:
    assignment = db.session.scalar(
        select(Assignment)
        .join(Membership, Membership.id == side)
        .where(Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active")
        .execution_options(populate_existing=True)
    )
    if assignment is None:
        raise GroupNotFoundError("Назначение не найдено.")
    return assignment


def mark_gift(
    group_id: uuid.UUID, user_id: uuid.UUID, side, field: str, statuses: tuple, desired: str, closed: str
) -> None:
    try:
        group = lock_group(group_id)
        assignment = own_assignment(group_id, user_id, side)
        if group.status not in statuses:
            raise GroupConflictError(closed, group.status)
        if desired not in ("true", "false"):
            raise GiftStateError("Некорректное значение отметки.")
        if desired == "false":
            setattr(assignment, field, None)
        elif getattr(assignment, field) is None:
            setattr(assignment, field, utc_now())
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def set_purchased(group_id: uuid.UUID, user_id: uuid.UUID, desired: str) -> None:
    closed = "Отметку о покупке можно менять только до завершения группы."
    mark_gift(group_id, user_id, Assignment.giver_id, "purchased_at", PURCHASE_STATUSES, desired, closed)


def set_received(group_id: uuid.UUID, user_id: uuid.UUID, desired: str) -> None:
    closed = "Отметить получение можно с даты вручения и до завершения группы."
    mark_gift(group_id, user_id, Assignment.receiver_id, "received_at", RECEIVE_STATUSES, desired, closed)


def reveal(group_id: uuid.UUID, user_id: uuid.UUID) -> None:
    closed = "Раскрыть себя можно начиная с даты вручения."
    mark_gift(group_id, user_id, Assignment.giver_id, "revealed_at", REVEAL_STATUSES, "true", closed)


def revealed_santa(assignment_id: uuid.UUID) -> dict | None:
    # Имя дарителя выбирается только одним запросом с условием раскрытия
    row = db.session.execute(
        select(User.display_name, User.avatar_key)
        .select_from(Assignment)
        .join(Membership, Membership.id == Assignment.giver_id)
        .outerjoin(User, User.id == Membership.user_id)
        .where(Assignment.id == assignment_id, Assignment.revealed_at.is_not(None))
    ).first()
    if row is None:
        return None
    return {"display_name": row.display_name or ANONYMIZED_NAME, "avatar_key": row.avatar_key}


def progress_view(group_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    given, incoming = aliased(Assignment), aliased(Assignment)
    own = db.session.execute(
        select(
            Group.name,
            Group.status,
            given.id.label("given_id"),
            given.purchased_at,
            given.revealed_at,
            incoming.id.label("incoming_id"),
            incoming.received_at,
        )
        .select_from(Membership)
        .join(Group, Group.id == Membership.group_id)
        .outerjoin(given, given.giver_id == Membership.id)
        .outerjoin(incoming, incoming.receiver_id == Membership.id)
        .where(Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active")
    ).first()
    if own is None:
        raise GroupNotFoundError("Группа не найдена.")
    giving = own.given_id is not None
    return {
        "group": {"id": group_id, "name": own.name, "status": own.status},
        "progress": progress_counts(group_id),
        "has_assignment": giving,
        "my_purchased": own.purchased_at is not None,
        "my_received": own.received_at is not None,
        "is_revealed": own.revealed_at is not None,
        "can_purchase": giving and own.status in PURCHASE_STATUSES,
        "can_receive": own.incoming_id is not None and own.status in RECEIVE_STATUSES,
        "can_reveal": giving and own.status in REVEAL_STATUSES and own.revealed_at is None,
        "santa": None if own.incoming_id is None else revealed_santa(own.incoming_id),
    }
