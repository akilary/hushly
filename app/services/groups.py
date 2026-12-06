from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from sqlalchemy import case, func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Assignment, Group, Invitation, Membership, User, utc_now

LOCAL_TZ = ZoneInfo("Asia/Almaty")
MAX_GROUP_NAME_LEN = 120
MAX_BUDGET = Decimal("9999999999.99")
DEFAULT_INVITE_TTL = timedelta(days=7)


class GroupError(Exception):
    """Базовая ошибка операций с группами и приглашениями"""


class GroupNotFoundError(GroupError):
    """Группа не найдена или недоступна текущему пользователю"""


class UserGoneError(GroupError):
    """Аккаунт удален параллельным запросом, пока шла операция"""


class GroupForbiddenError(GroupError):
    """У пользователя недостаточно прав для действия в группе"""


class GroupConflictError(GroupError):
    """Операция недоступна в текущем статусе группы"""

    def __init__(self, message: str, group_status: str | None = None) -> None:
        super().__init__(message)
        self.group_status = group_status


class InviteInvalidError(GroupError):
    """Ссылка-приглашение недействительна, отозвана или истекла"""


class GroupValidationError(GroupError):
    """Ошибки валидации параметров новой группы"""

    def __init__(self, errors: dict[str, list[str]]) -> None:
        super().__init__("Некорректные данные группы.")
        self.errors = errors


def _as_utc(dt: datetime) -> datetime:
    """Приводит дату к UTC с учётом naive-значений из SQLite"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def format_local_dt(dt: datetime) -> str:
    """Форматирует дату и время в часовом поясе проекта"""
    return _as_utc(dt).astimezone(LOCAL_TZ).strftime("%d.%m.%Y, %H:%M")


def format_budget(amount: Decimal) -> str:
    """Форматирует сумму бюджета без суффикса валюты"""
    if amount == amount.to_integral_value():
        return f"{int(amount):,}".replace(",", " ")
    return f"{amount:,.2f}".replace(",", " ")


def hash_invite_token(token: str) -> str:
    """Возвращает SHA-256 hex-хеш токена приглашения"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _parse_budget(raw: str) -> Decimal | None:
    """Разбирает и проверяет бюджет по ограничениям модели Group"""
    cleaned = raw.strip().replace(" ", "").replace("\u00a0", "")
    if not cleaned or "_" in cleaned:
        return None
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0 or amount > MAX_BUDGET:
        return None
    exponent = amount.normalize().as_tuple().exponent
    if not isinstance(exponent, int) or exponent < -2:
        return None
    return amount.quantize(Decimal("0.01"))


def _parse_datetime(raw: str) -> datetime | None:
    """Разбирает ISO дату и время и переводит в UTC"""
    value = raw.strip()
    if not value or "-" not in value or ":" not in value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=LOCAL_TZ)
    return dt.astimezone(UTC)


def _active_invite_for_group(group_id: uuid.UUID, current_time: datetime) -> Invitation | None:
    """Находит действующее приглашение группы"""
    invitations = db.session.execute(
        db.select(Invitation)
        .where(Invitation.group_id == group_id, Invitation.active.is_(True))
        .order_by(Invitation.created_at.desc(), Invitation.id.desc())
    ).scalars().all()
    for invitation in invitations:
        if _as_utc(invitation.expires_at) > current_time:
            return invitation
    return None


def lock_group(group_id: uuid.UUID) -> Group | None:
    """Блокирует строку группы и принудительно обновляет её состояние в сессии"""
    return db.session.execute(
        db.select(Group)
        .where(Group.id == group_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def lock_user(user_id: uuid.UUID) -> None:
    """Берет строку пользователя под общей блокировкой после группы

    Параллельное удаление аккаунта держит ее на запись и ждет конца операции, затем перечитывает состав групп;
    удаленный пользователь дает доменную ошибку, а не нарушение внешнего ключа при вставке членства.
    """
    found = db.session.scalar(db.select(User.id).where(User.id == user_id).with_for_update(read=True))
    if found is None:
        raise UserGoneError("Аккаунт удален.")


def _lock_group_for_organizer(group_id: uuid.UUID, user_id: uuid.UUID) -> Group:
    """Блокирует строку группы и проверяет права организатора и статус OPEN"""
    group = lock_group(group_id)
    if group is None:
        raise GroupNotFoundError("Группа не найдена.")

    membership = db.session.execute(
        db.select(Membership)
        .where(
            Membership.group_id == group.id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if membership is None:
        raise GroupNotFoundError("Группа не найдена.")
    if membership.role != "organizer":
        raise GroupForbiddenError("Управлять приглашениями может только организатор.")
    if group.status != "OPEN":
        raise GroupConflictError(
            "Приглашения доступны только пока группа открыта.",
            group_status=group.status,
        )
    return group


def list_user_groups(user_id: uuid.UUID) -> list[dict[str, str]]:
    """Возвращает список групп текущего пользователя"""
    rows = db.session.execute(
        db.select(Group, Membership.role)
        .join(Membership, Membership.group_id == Group.id)
        .where(Membership.user_id == user_id, Membership.status == "active")
        .order_by(Group.created_at.desc(), Group.id.desc())
    ).all()
    return [
        {
            "id": str(group.id),
            "name": group.name,
            "status": group.status,
            "my_role": role,
        }
        for group, role in rows
    ]


def create_group(
    user_id: uuid.UUID,
    *,
    name: str,
    budget_raw: str,
    draw_at_raw: str,
    exchange_at_raw: str,
    auto_draw: bool,
) -> Group:
    """Создаёт группу и добавляет создателя организатором в одной транзакции"""
    clean_name = name.strip()
    errors = {"name": [], "budget": [], "draw_at": [], "exchange_at": []}

    if not clean_name:
        errors["name"].append("Укажите название группы.")
    elif len(clean_name) > MAX_GROUP_NAME_LEN:
        errors["name"].append(f"Название не должно превышать {MAX_GROUP_NAME_LEN} символов.")

    budget = _parse_budget(budget_raw)
    if budget is None:
        errors["budget"].append("Укажите положительную сумму в KZT (не более 2 знаков после запятой).")

    draw_at = _parse_datetime(draw_at_raw)
    if draw_at is None:
        errors["draw_at"].append("Укажите корректную дату и время жеребьёвки.")

    exchange_at = _parse_datetime(exchange_at_raw)
    if exchange_at is None:
        errors["exchange_at"].append("Укажите корректную дату и время вручения.")

    if draw_at is not None and exchange_at is not None and exchange_at <= draw_at:
        errors["exchange_at"].append("Дата вручения должна быть позже даты жеребьёвки.")

    if any(errors.values()):
        raise GroupValidationError(errors)

    group = Group(
        name=clean_name,
        budget=budget,
        draw_at=draw_at,
        exchange_at=exchange_at,
        auto_draw=auto_draw,
        status="OPEN",
    )
    try:
        lock_user(user_id)
        db.session.add(group)
        db.session.flush()
        db.session.add(Membership(group_id=group.id, user_id=user_id, role="organizer", status="active"))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return group


def progress_counts(group_id: uuid.UUID) -> dict[str, int]:
    """Возвращает только агрегаты группы без имён, пар и времени отметок"""
    row = db.session.execute(
        db.select(
            func.count(Assignment.id),
            func.count(Assignment.purchased_at),
            func.count(Assignment.received_at),
            func.count(Assignment.revealed_at),
        ).where(Assignment.group_id == group_id)
    ).one()
    return dict(zip(("total", "purchased", "received", "revealed"), row))


def get_group_detail(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> dict[str, object]:
    """Собирает безопасный контекст страницы группы для её участника"""
    row = db.session.execute(
        db.select(Group, Membership)
        .join(Membership, Membership.group_id == Group.id)
        .where(
            Group.id == group_id,
            Membership.user_id == user_id,
            Membership.status == "active",
        )
    ).first()
    if row is None:
        raise GroupNotFoundError("Группа не найдена.")

    group, membership = row
    member_rows = db.session.execute(
        db.select(Membership.role, User.display_name, User.avatar_key)
        .outerjoin(User, User.id == Membership.user_id)
        .where(Membership.group_id == group.id, Membership.status == "active")
        .order_by(
            case((Membership.role == "organizer", 0), else_=1),
            Membership.joined_at.asc(),
            Membership.id.asc(),
        )
    ).all()

    members = [
        {
            "display_name": display_name if display_name is not None else "Удалённый участник",
            "avatar_key": avatar_key,
            "role": role,
        }
        for role, display_name, avatar_key in member_rows
    ]

    current_time = _as_utc(now) if now is not None else utc_now()
    active_invite = (
        _active_invite_for_group(group.id, current_time)
        if membership.role == "organizer" and group.status == "OPEN"
        else None
    )

    return {
        "group": {
            "id": str(group.id),
            "name": group.name,
            "budget": format_budget(group.budget),
            "draw_at": format_local_dt(group.draw_at),
            "exchange_at": format_local_dt(group.exchange_at),
            "status": group.status,
        },
        "my_role": membership.role,
        "members": members,
        "progress": progress_counts(group.id),
        "auto_draw": group.auto_draw,
        "invite_active": active_invite is not None,
        "invite_expires_at": format_local_dt(active_invite.expires_at) if active_invite is not None else "",
    }


def create_invite(
    group_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    now: datetime | None = None,
    ttl: timedelta = DEFAULT_INVITE_TTL,
) -> tuple[str, str]:
    """Создаёт новую многоразовую ссылку-приглашение и отзывает старые активные"""
    current_time = _as_utc(now) if now is not None else utc_now()
    expires_at = current_time + ttl
    raw_token = secrets.token_urlsafe(32)

    try:
        group = _lock_group_for_organizer(group_id, user_id)
        # БД не ограничивает число активных приглашений, поэтому деактивируем предыдущие под блокировкой группы
        db.session.execute(
            db.update(Invitation)
            .where(Invitation.group_id == group.id, Invitation.active.is_(True))
            .values(active=False)
        )
        db.session.add(
            Invitation(
                group_id=group.id,
                token_hash=hash_invite_token(raw_token),
                expires_at=expires_at,
                active=True,
            )
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return raw_token, format_local_dt(expires_at)


def revoke_invite(group_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Отзывает все активные приглашения группы"""
    try:
        group = _lock_group_for_organizer(group_id, user_id)
        db.session.execute(
            db.update(Invitation)
            .where(Invitation.group_id == group.id, Invitation.active.is_(True))
            .values(active=False)
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def get_invite_preview(token: str, *, now: datetime | None = None) -> dict[str, str]:
    """Возвращает безопасные данные группы для экрана вступления"""
    if not token:
        raise InviteInvalidError("Ссылка-приглашение недействительна.")

    row = db.session.execute(
        db.select(Invitation, Group)
        .join(Group, Group.id == Invitation.group_id)
        .where(Invitation.token_hash == hash_invite_token(token))
    ).first()
    current_time = _as_utc(now) if now is not None else utc_now()
    if row is None:
        raise InviteInvalidError("Ссылка-приглашение недействительна, отозвана или истекла.")

    invitation, group = row
    if not invitation.active or _as_utc(invitation.expires_at) <= current_time:
        raise InviteInvalidError("Ссылка-приглашение недействительна, отозвана или истекла.")
    if group.status != "OPEN":
        raise GroupConflictError(
            "Вступление в группу закрыто: жеребьёвка уже проведена.",
            group_status=group.status,
        )

    return {
        "name": group.name,
        "budget": format_budget(group.budget),
        "exchange_at": format_local_dt(group.exchange_at),
    }


def join_group_by_token(
    token: str,
    user_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> tuple[uuid.UUID, bool]:
    """Присоединяет пользователя к группе по токену без создания дубликата"""
    if not token:
        raise InviteInvalidError("Ссылка-приглашение недействительна.")

    token_hash = hash_invite_token(token)
    try:
        inv_group_id = db.session.execute(
            db.select(Invitation.group_id).where(Invitation.token_hash == token_hash)
        ).scalar_one_or_none()
        if inv_group_id is None:
            raise InviteInvalidError("Ссылка-приглашение недействительна, отозвана или истекла.")

        group = lock_group(inv_group_id)
        if group is None:
            raise InviteInvalidError("Ссылка-приглашение недействительна, отозвана или истекла.")

        # Перечитываем приглашение после блокировки группы, чтобы увидеть конкурентный отзыв или старт жеребьёвки
        invitation = db.session.execute(
            db.select(Invitation)
            .where(
                Invitation.group_id == group.id,
                Invitation.token_hash == token_hash,
            )
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        current_time = _as_utc(now) if now is not None else utc_now()
        if invitation is None or not invitation.active or _as_utc(invitation.expires_at) <= current_time:
            raise InviteInvalidError("Ссылка-приглашение недействительна, отозвана или истекла.")
        if group.status != "OPEN":
            raise GroupConflictError(
                "Вступление в группу закрыто: жеребьёвка уже проведена.",
                group_status=group.status,
            )

        group_id = group.id
        existing = db.session.execute(
            db.select(Membership.id).where(
                Membership.group_id == group_id,
                Membership.user_id == user_id,
            )
        ).scalar_one_or_none()
        if existing is not None:
            db.session.commit()
            return group_id, False

        lock_user(user_id)
        db.session.add(Membership(group_id=group_id, user_id=user_id, role="member", status="active"))
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            duplicate = db.session.execute(
                db.select(Membership.id).where(
                    Membership.group_id == group_id,
                    Membership.user_id == user_id,
                )
            ).scalar_one_or_none()
            if duplicate is not None:
                return group_id, False
            raise
    except Exception:
        db.session.rollback()
        raise
    return group_id, True


def leave_group(group_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Удаляет членство участника из открытой группы под блокировкой строки группы"""
    try:
        group = lock_group(group_id)
        if group is None:
            raise GroupNotFoundError("Группа не найдена.")

        membership = db.session.execute(
            db.select(Membership)
            .where(
                Membership.group_id == group.id,
                Membership.user_id == user_id,
                Membership.status == "active",
            )
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if membership is None:
            raise GroupNotFoundError("Группа не найдена.")
        if group.status != "OPEN":
            raise GroupConflictError(
                "Нельзя выйти из группы после проведения жеребьёвки.",
                group_status=group.status,
            )
        if membership.role == "organizer":
            raise GroupConflictError(
                "Организатор не может выйти из группы.",
                group_status=group.status,
            )

        db.session.delete(membership)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
