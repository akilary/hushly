import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from email.message import EmailMessage

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import Group, Membership, Notification, User
from app.services.groups import format_local_dt

LIST_LIMIT = 100
MAIL_LIMIT = 100
# Пауза до следующей попытки после неудачи; число пауз плюс один — предел попыток
RETRY_DELAYS = (timedelta(minutes=5), timedelta(minutes=15), timedelta(hours=1), timedelta(hours=4))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
# Старые события не рассылаются, например после первого подключения почты к накопленной базе
MAX_MAIL_AGE = timedelta(hours=48)
MAX_FAILURES_IN_ROW = 3
TITLES = {
    "draw_done": "Жеребьёвка проведена",
    "draw_impossible": "Жеребьёвка не удалась",
    "message": "Новое сообщение",
    "exchange_soon": "Скоро вручение",
}

log = logging.getLogger(__name__)


def add_notifications(user_ids: Iterable[uuid.UUID], group_id: uuid.UUID, kind: str, key: str) -> None:
    # Без commit: уведомления сохраняются только вместе с транзакцией вызывающего сервиса (CTR-01)
    rows = [
        {"user_id": user_id, "group_id": group_id, "kind": kind, "dedup_key": f"{kind}:{key}"}
        for user_id in user_ids
    ]
    if rows:
        statement = insert(Notification).values(rows)
        db.session.execute(statement.on_conflict_do_nothing(constraint="uq_notifications_user_dedup_key"))


def describe(kind: str, dedup_key: str, group_id: uuid.UUID, name: str, exchange_at: datetime) -> tuple[str, str]:
    """Возвращает текст события и путь к связанной странице; имен участников и текста сообщений в них нет"""
    path = f"/groups/{group_id}"
    if kind == "draw_done":
        return f"В группе «{name}» проведена жеребьёвка: ваш получатель уже назначен.", f"{path}/recipient"
    if kind == "draw_impossible":
        text = (
            f"В группе «{name}» не удалось распределить пары при текущем составе и исключениях. "
            "Измените их и запустите жеребьёвку вручную."
        )
        return text, path
    if kind == "exchange_soon":
        return f"Скоро вручение подарков в группе «{name}»: {format_local_dt(exchange_at)} (Алматы).", path
    # Ключ сообщения: "message:<канал адресата>:<id сообщения>"
    channel = dedup_key.split(":")[1]
    sender = "вашего Тайного Санты" if channel == "santa" else "вашего получателя"
    return f"Новое сообщение от {sender} в группе «{name}».", f"{path}/chats/{channel}"


def unread_count(user_id: uuid.UUID) -> int:
    return db.session.scalar(
        select(func.count()).select_from(Notification).where(
            Notification.user_id == user_id, Notification.read_at.is_(None)
        )
    )


def notifications_view(user_id: uuid.UUID, only_unread: bool) -> dict:
    query = (
        select(Notification, Group.name, Group.exchange_at, Membership.id)
        .join(Group, Group.id == Notification.group_id)
        .outerjoin(
            Membership, and_(Membership.group_id == Notification.group_id, Membership.user_id == Notification.user_id)
        )
        .where(Notification.user_id == user_id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(LIST_LIMIT)
    )
    if only_unread:
        query = query.where(Notification.read_at.is_(None))
    items = []
    for notification, name, exchange_at, membership_id in db.session.execute(query):
        text, path = describe(notification.kind, notification.dedup_key, notification.group_id, name, exchange_at)
        items.append(
            {
                "id": notification.id,
                "kind": notification.kind,
                "type_label": TITLES[notification.kind],
                "created_at": format_local_dt(notification.created_at),
                "message": text,
                # Без членства ссылка привела бы на 404
                "url": path if membership_id else None,
                "read_at": notification.read_at,
            }
        )
    total = db.session.scalar(select(func.count()).select_from(Notification).where(Notification.user_id == user_id))
    return {"notifications": items, "total_count": total}


def mark_read(user_id: uuid.UUID, notification_id: uuid.UUID | None = None) -> bool:
    """Отмечает одно или все свои уведомления; False, если указанное уведомление не принадлежит пользователю"""
    conditions = [Notification.user_id == user_id]
    if notification_id is not None:
        conditions.append(Notification.id == notification_id)
    try:
        changed = db.session.execute(
            update(Notification)
            .where(*conditions)
            .values(read_at=func.coalesce(Notification.read_at, func.now()))
            .execution_options(synchronize_session=False)
        ).rowcount
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return notification_id is None or changed == 1


def pending(now: datetime):
    return (
        select(Notification)
        .where(
            Notification.email_status == "pending",
            or_(Notification.next_attempt_at.is_(None), Notification.next_attempt_at <= now),
        )
        .order_by(Notification.created_at, Notification.id)
        # Строку, взятую другим worker, второй не ждет и не отправляет повторно
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )


def claim_letter(now: datetime) -> dict | None:
    """Бронирует следующее письмо и коммитит бронь до отправки; None, если отправлять нечего"""
    try:
        first = db.session.scalar(pending(now).limit(1))
        if first is None:
            db.session.rollback()
            return None
        rows = [first]
        if first.kind == "message":
            # Накопившиеся сообщения одной переписки уходят одним письмом
            prefix = first.dedup_key.rsplit(":", 1)[0] + ":"
            rows += db.session.scalars(
                pending(now).where(
                    Notification.id != first.id,
                    Notification.user_id == first.user_id,
                    Notification.group_id == first.group_id,
                    Notification.dedup_key.startswith(prefix, autoescape=True),
                )
            ).all()
        email = db.session.scalar(select(User.email).where(User.id == first.user_id))
        group = db.session.execute(
            select(Group.name, Group.status, Group.exchange_at).where(Group.id == first.group_id)
        ).one()
        newest = max(row.created_at for row in rows)
        outdated = newest < now - MAX_MAIL_AGE or (
            first.kind == "exchange_soon" and (group.status != "DRAWN" or group.exchange_at <= now)
        )
        for row in rows:
            if outdated:
                row.email_status = "failed"
                row.next_attempt_at = None
            else:
                row.attempts += 1
                row.next_attempt_at = now + RETRY_DELAYS[min(row.attempts, len(RETRY_DELAYS)) - 1]
        text, path = describe(first.kind, first.dedup_key, first.group_id, group.name, group.exchange_at)
        letter = {
            "ids": [row.id for row in rows],
            "to": email,
            "subject": f"Hushly: {TITLES[first.kind].lower()}",
            "text": text if len(rows) == 1 else f"{text} Новых сообщений: {len(rows)}.",
            "path": path,
            "outdated": outdated,
        }
        db.session.commit()
        return letter
    except Exception:
        db.session.rollback()
        raise


def compose(letter: dict, sender: str, base_url: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = letter["to"]
    message["Subject"] = letter["subject"]
    link = f"\n\n{base_url.rstrip('/')}{letter['path']}" if base_url else ""
    message.set_content(f"{letter['text']}{link}\n")
    return message


def finish_letter(ids: list[uuid.UUID], delivered: bool) -> None:
    if delivered:
        statement = update(Notification).values(email_status="sent", next_attempt_at=None)
    else:
        statement = update(Notification).where(Notification.attempts >= MAX_ATTEMPTS)
        statement = statement.values(email_status="failed", next_attempt_at=None)
    try:
        db.session.execute(statement.where(Notification.id.in_(ids)).execution_options(synchronize_session=False))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def deliver_emails(send: Callable[[EmailMessage], None], sender: str, base_url: str, now: datetime) -> int:
    """Отправляет ожидающие письма после commit их событий и возвращает число неудачных отправок"""
    failed = in_row = 0
    for _ in range(MAIL_LIMIT):
        letter = claim_letter(now)
        if letter is None:
            break
        if letter["outdated"]:
            continue
        try:
            send(compose(letter, sender, base_url))
        except Exception as error:
            # Только тип: текст ошибки SMTP может содержать адрес получателя
            log.warning("письмо %s: ошибка %s", letter["ids"][0], type(error).__name__)
            finish_letter(letter["ids"], delivered=False)
            failed += 1
            in_row += 1
            if in_row == MAX_FAILURES_IN_ROW:
                break
        else:
            finish_letter(letter["ids"], delivered=True)
            in_row = 0
    return failed
