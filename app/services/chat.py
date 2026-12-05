import uuid

from sqlalchemy import func, select
from sqlalchemy.engine import Row
from sqlalchemy.orm import aliased

from app.extensions import db
from app.models import Assignment, Group, Membership, Message, User
from app.services.draw_service import ANONYMIZED_NAME
from app.services.groups import GroupConflictError, GroupNotFoundError, format_local_dt, lock_group
from app.services.lifecycle import revealed_santa
from app.services.notifications import add_notifications
from app.services.wishlists import clean_fields

PAGE_SIZE = 50
MAX_BODY = 1000
SENDER_ROLES = {"recipient": "giver", "santa": "receiver"}
ADDRESSEE_CHANNELS = {"recipient": "santa", "santa": "recipient"}
WRITABLE_STATUSES = ("DRAWN", "EXCHANGE")


class MessageValidationError(Exception):
    pass


def find_chat(group_id: uuid.UUID, user_id: uuid.UUID, channel: str) -> Row:
    # Переписка выводится только из членства текущего пользователя: id назначения клиент не передает
    mine, theirs = Assignment.giver_id, Assignment.receiver_id
    if channel == "santa":
        mine, theirs = theirs, mine
    partner = aliased(Membership)
    # Один запрос — один снимок: статус группы не расходится с назначением во время жеребьевки
    row = db.session.execute(
        select(Group.name, Group.status, Assignment.id.label("assignment_id"), partner.user_id.label("partner_id"))
        .select_from(Membership)
        .join(Group, Group.id == Membership.group_id)
        .outerjoin(Assignment, mine == Membership.id)
        .outerjoin(partner, partner.id == theirs)
        .where(Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active")
    ).first()
    if row is None:
        raise GroupNotFoundError("Группа не найдена.")
    return row


def find_assigned_chat(group_id: uuid.UUID, user_id: uuid.UUID, channel: str) -> Row:
    chat = find_chat(group_id, user_id, channel)
    if chat.assignment_id is None:
        raise GroupNotFoundError("Переписка не найдена.")
    return chat


def message_page(
    assignment_id: uuid.UUID, channel: str, after: int | None = None, before: int | None = None
) -> tuple[list[dict], bool]:
    """Возвращает до PAGE_SIZE сообщений по возрастанию seq и признак, что в ту же сторону есть еще"""
    query = select(Message.seq, Message.sender_role, Message.body, Message.created_at).where(
        Message.assignment_id == assignment_id
    )
    if after is not None:
        # Самые ранние из новых: cursor продвигается без пропусков
        query = query.where(Message.seq > after).order_by(Message.seq)
    else:
        if before is not None:
            query = query.where(Message.seq < before)
        query = query.order_by(Message.seq.desc())
    rows = db.session.execute(query.limit(PAGE_SIZE + 1)).all()
    has_more = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]
    if after is None:
        rows.reverse()
    messages = [
        {
            "seq": row.seq,
            "is_mine": row.sender_role == SENDER_ROLES[channel],
            "body": row.body,
            "created_at": format_local_dt(row.created_at),
            "created_iso": row.created_at.isoformat(),
        }
        for row in rows
    ]
    return messages, has_more


def read_messages(
    group_id: uuid.UUID, user_id: uuid.UUID, channel: str, after: int | None = None, before: int | None = None
) -> tuple[list[dict], bool]:
    chat = find_assigned_chat(group_id, user_id, channel)
    return message_page(chat.assignment_id, channel, after, before)


def chat_view(group_id: uuid.UUID, user_id: uuid.UUID, channel: str) -> dict:
    chat = find_chat(group_id, user_id, channel)
    assigned = chat.assignment_id is not None
    messages, has_older = message_page(chat.assignment_id, channel) if assigned else ([], False)
    # Имя собеседника читается напрямую только в канале получателя: имя Санты — лишь после его раскрытия
    recipient_name = santa_name = None
    if assigned and channel == "recipient":
        name = db.session.scalar(select(User.display_name).where(User.id == chat.partner_id))
        recipient_name = name or ANONYMIZED_NAME
    elif assigned:
        santa = revealed_santa(chat.assignment_id)
        santa_name = santa["display_name"] if santa else None
    return {
        "group": {"id": group_id, "name": chat.name, "status": chat.status},
        "channel": channel,
        "assigned": assigned,
        "recipient_name": recipient_name,
        "santa_name": santa_name,
        "can_send": assigned and chat.status in WRITABLE_STATUSES,
        "messages": messages,
        "has_older": has_older,
    }


def normalize_body(body: str) -> str:
    return body.replace("\r\n", "\n").strip()


def parse_token(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise MessageValidationError("Не удалось отправить сообщение. Отправьте его еще раз.") from None


def store_message(group_id: uuid.UUID, chat: Row, channel: str, body: str, token: uuid.UUID) -> None:
    values, errors = clean_fields({"body": body}, {"body": MAX_BODY})
    if errors:
        raise MessageValidationError(errors["body"][0])
    if values["body"] is None:
        raise MessageValidationError("Введите сообщение.")
    # Номер выдается под блокировкой группы: сообщения становятся видны строго по порядку seq
    last = db.session.scalar(select(func.max(Message.seq)).where(Message.assignment_id == chat.assignment_id))
    message = Message(
        id=uuid.uuid4(),
        assignment_id=chat.assignment_id,
        seq=(last or 0) + 1,
        sender_role=SENDER_ROLES[channel],
        body=values["body"],
        client_token=token,
    )
    db.session.add(message)
    if chat.partner_id is not None:
        add_notifications([chat.partner_id], group_id, "message", f"{ADDRESSEE_CHANNELS[channel]}:{message.id}")


def send_message(group_id: uuid.UUID, user_id: uuid.UUID, channel: str, body: str, client_token: str) -> None:
    try:
        # K11: членство, назначение и статус читаются только после блокировки группы
        lock_group(group_id)
        chat = find_assigned_chat(group_id, user_id, channel)
        token = parse_token(client_token)
        sent = db.session.scalar(
            select(Message.body).where(
                Message.assignment_id == chat.assignment_id,
                Message.sender_role == SENDER_ROLES[channel],
                Message.client_token == token,
            )
        )
        # Повтор уже сохраненной отправки успешен и после завершения группы
        if sent is None:
            if chat.status not in WRITABLE_STATUSES:
                raise GroupConflictError("Группа завершена: переписка доступна только для чтения.", chat.status)
            store_message(group_id, chat, channel, body, token)
        elif sent != normalize_body(body):
            raise GroupConflictError(
                "Предыдущее сообщение уже отправлено. Проверьте текст и отправьте его еще раз.", chat.status
            )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
