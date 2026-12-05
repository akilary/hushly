import uuid
from datetime import UTC, datetime
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.extensions import db, login_manager


def utc_now() -> datetime:
    return datetime.now(UTC)


def timestamp(**options):
    return mapped_column(db.DateTime(timezone=True), **options)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    # SQL trim() убирает только пробелы; табуляции и переносы отсекает normalize_email
    __table_args__ = (CheckConstraint("email = lower(trim(email))", name="ck_users_email_normalized"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(db.String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(db.String(255))
    display_name: Mapped[str] = mapped_column(db.String(80))
    avatar_key: Mapped[str | None] = mapped_column(db.String(32))
    created_at: Mapped[datetime] = timestamp(default=utc_now)

    # ORM не обнуляет FK: обезличивание остается явным действием сервиса удаления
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
    # Хеш состава и исключений последней невозможной жеребьевки: повтор без изменений отклоняется
    failed_inputs_hash: Mapped[str | None] = mapped_column(db.String(64))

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
    token_hash: Mapped[str] = mapped_column(db.String(64), unique=True)
    expires_at: Mapped[datetime] = timestamp()
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = timestamp(server_default=func.now())

    group: Mapped[Group] = relationship(back_populates="invitations")


class WishlistItem(db.Model):
    __tablename__ = "wishlist_items"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    membership_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("memberships.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(db.String(120))
    description: Mapped[str | None] = mapped_column(db.Text)
    product_url: Mapped[str | None] = mapped_column(db.String(500))
    created_at: Mapped[datetime] = timestamp(server_default=func.now())


def same_group_member(column: str, name: str, **options) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["group_id", column], ["memberships.group_id", "memberships.id"], name=name, **options
    )


class Exclusion(db.Model):
    __tablename__ = "exclusions"
    __table_args__ = (
        same_group_member("member_a_id", "fk_exclusions_member_a", ondelete="CASCADE"),
        same_group_member("member_b_id", "fk_exclusions_member_b", ondelete="CASCADE"),
        # Упорядоченная пара исключает и a = b, и ту же пару в обратном порядке
        CheckConstraint("member_a_id < member_b_id", name="ck_exclusions_ordered_pair"),
        UniqueConstraint("group_id", "member_a_id", "member_b_id", name="uq_exclusions_pair"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID]
    member_a_id: Mapped[uuid.UUID]
    member_b_id: Mapped[uuid.UUID]


class Assignment(db.Model):
    __tablename__ = "assignments"
    __table_args__ = (
        same_group_member("giver_id", "fk_assignments_giver"),
        same_group_member("receiver_id", "fk_assignments_receiver"),
        CheckConstraint("giver_id <> receiver_id", name="ck_assignments_not_self"),
        UniqueConstraint("group_id", "giver_id", name="uq_assignments_group_giver"),
        UniqueConstraint("group_id", "receiver_id", name="uq_assignments_group_receiver"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID]
    giver_id: Mapped[uuid.UUID]
    receiver_id: Mapped[uuid.UUID]
    purchased_at: Mapped[datetime | None] = timestamp()
    received_at: Mapped[datetime | None] = timestamp()
    revealed_at: Mapped[datetime | None] = timestamp()


class Message(db.Model):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("seq >= 1", name="ck_messages_seq"),
        CheckConstraint("sender_role IN ('giver', 'receiver')", name="ck_messages_sender_role"),
        UniqueConstraint("assignment_id", "seq", name="uq_messages_assignment_seq"),
        UniqueConstraint("assignment_id", "sender_role", "client_token", name="uq_messages_assignment_token"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    assignment_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("assignments.id"))
    # Номер внутри переписки: порядок и cursor; created_at их не задает
    seq: Mapped[int]
    sender_role: Mapped[str] = mapped_column(db.String(16))
    body: Mapped[str] = mapped_column(db.String(1000))
    client_token: Mapped[uuid.UUID]
    created_at: Mapped[datetime] = timestamp(server_default=func.now())


class Notification(db.Model):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('draw_done', 'draw_impossible', 'message', 'exchange_soon')", name="ck_notifications_kind"
        ),
        CheckConstraint("email_status IN ('pending', 'sent', 'failed')", name="ck_notifications_email_status"),
        CheckConstraint("attempts >= 0", name="ck_notifications_attempts"),
        UniqueConstraint("user_id", "dedup_key", name="uq_notifications_user_dedup_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("users.id", ondelete="CASCADE"))
    group_id: Mapped[uuid.UUID] = mapped_column(db.ForeignKey("groups.id"))
    kind: Mapped[str] = mapped_column(db.String(32))
    dedup_key: Mapped[str] = mapped_column(db.String(200))
    read_at: Mapped[datetime | None] = timestamp()
    email_status: Mapped[str] = mapped_column(db.String(16), default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime | None] = timestamp()
    created_at: Mapped[datetime] = timestamp(server_default=func.now())


@login_manager.user_loader
def load_user(user_id: object) -> User | None:
    # Чужой тип в сессии означает анонима, а не ошибку сервера
    if not isinstance(user_id, str):
        return None
    try:
        key = uuid.UUID(user_id)
    except ValueError:
        return None
    return db.session.get(User, key)
