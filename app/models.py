import uuid
from datetime import UTC, datetime
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.extensions import db, login_manager


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(**options):
    return mapped_column(db.DateTime(timezone=True), **options)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    # Уникальность email не должна обходиться регистром и пробелами по краям даже при прямой записи.
    # trim() в SQL убирает только пробелы; табуляции и переносы отсекает normalize_email.
    __table_args__ = (CheckConstraint("email = lower(trim(email))", name="ck_users_email_normalized"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(db.String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(db.String(255))
    display_name: Mapped[str] = mapped_column(db.String(80))
    avatar_key: Mapped[str | None] = mapped_column(db.String(32))
    created_at: Mapped[datetime] = timestamp(default=utc_now)

    # passive_deletes="all": ORM не обнуляет внешние ключи сам, удаление решает БД.
    # Обезличивание членства остается явным действием сервиса удаления.
    memberships: Mapped[list["Membership"]] = relationship(back_populates="user", passive_deletes="all")

    @validates("email")
    def normalize_email(self, key: str, value: str | None) -> str | None:
        return None if value is None else value.strip().lower()


class Group(db.Model):
    __tablename__ = "groups"
    __table_args__ = (
        CheckConstraint("status IN ('OPEN', 'DRAWN', 'EXCHANGE', 'COMPLETED')", name="ck_groups_status"),
        # Верхняя граница отсекает и NaN: PostgreSQL считает его больше любого числа
        CheckConstraint("budget > 0 AND budget <= 9999999999.99", name="ck_groups_budget_range"),
        CheckConstraint("draw_at <= exchange_at", name="ck_groups_dates_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(db.String(120))
    budget: Mapped[Decimal] = mapped_column(db.Numeric(12, 2))
    draw_at: Mapped[datetime] = timestamp()
    exchange_at: Mapped[datetime] = timestamp()
    auto_draw: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(db.String(16), default="OPEN")
    drawn_at: Mapped[datetime | None] = timestamp()
    completed_at: Mapped[datetime | None] = timestamp()
    created_at: Mapped[datetime] = timestamp(server_default=func.now())

    memberships: Mapped[list["Membership"]] = relationship(back_populates="group", passive_deletes="all")
    invitations: Mapped[list["Invitation"]] = relationship(back_populates="group", passive_deletes="all")


class Membership(db.Model):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_memberships_group_user"),
        # Цель составных FK назначений и исключений: оба участника из одной группы
        UniqueConstraint("group_id", "id", name="uq_memberships_group_id"),
        CheckConstraint("role IN ('organizer', 'member')", name="ck_memberships_role"),
        CheckConstraint("status IN ('active')", name="ck_memberships_status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("groups.id"))
    # NULL у обезличенного участника: строка остается ради целостности жеребьевки
    user_id: Mapped[uuid.UUID | None] = mapped_column(db.ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(db.String(16), default="member")
    status: Mapped[str] = mapped_column(db.String(16), default="active")
    preferences: Mapped[str | None] = mapped_column(db.Text)
    unwanted_gifts: Mapped[str | None] = mapped_column(db.Text)
    joined_at: Mapped[datetime] = timestamp(default=utc_now)

    group: Mapped[Group] = relationship(back_populates="memberships")
    user: Mapped[User | None] = relationship(back_populates="memberships")


class Invitation(db.Model):
    __tablename__ = "invitations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("groups.id"), index=True)
    # Сам токен не хранится: утечка базы не должна давать рабочие ссылки
    token_hash: Mapped[str] = mapped_column(db.String(64), unique=True)
    expires_at: Mapped[datetime] = timestamp()
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = timestamp(server_default=func.now())

    group: Mapped[Group] = relationship(back_populates="invitations")


@login_manager.user_loader
def load_user(user_id: object) -> User | None:
    # Значение берется из сессии: чужой тип означает анонима, а не ошибку сервера
    if not isinstance(user_id, str):
        return None
    try:
        key = uuid.UUID(user_id)
    except ValueError:
        return None
    return db.session.get(User, key)
