import ipaddress
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import idna
from sqlalchemy import delete, func, select

from app.extensions import db
from app.models import Group, Membership, WishlistItem
from app.services.groups import GroupConflictError, GroupNotFoundError, format_budget, lock_group

MAX_ITEMS = 50
PREFERENCE_LIMITS = {"preferences": 500, "unwanted_gifts": 500}
ITEM_LIMITS = {"title": 120, "description": 400, "product_url": 500}
ASCII_LABEL = re.compile(r"[a-z0-9_-]*")
BRACKETED = re.compile(r"\[([0-9a-fA-F:.]+)\](:\d*)?")
NUMBER = re.compile(r"[0-9]+|0x[0-9a-f]*")


class WishlistValidationError(Exception):
    def __init__(self, errors: dict[str, list[str]], message: str = "Проверьте заполненные поля.") -> None:
        super().__init__(message)
        self.errors = errors


def is_web_host(netloc: str, host: str) -> bool:
    # urlsplit принимает часть хостов, которые браузер (WHATWG URL) отклоняет
    address = netloc.rpartition("@")[2]
    try:
        if "[" in address or "]" in address:
            bracketed = BRACKETED.fullmatch(address)
            if bracketed is None:
                return False
            ipaddress.IPv6Address(bracketed[1])
            return True
        # UTS #46 приводит хост к виду, который увидит браузер: часть символов меняется или исчезает
        name = idna.uts46_remap(host, std3_rules=False).removesuffix(".")
        if not name:
            return False
        labels = name.split(".")
        # Хост с числом в конце браузер читает как IPv4; принимается только запись из четырех чисел
        if NUMBER.fullmatch(labels[-1]):
            ipaddress.IPv4Address(name)
        for label in labels:
            if not label.isascii() or label.startswith("xn--"):
                idna.ulabel(label)  # проверяет Punycode, допустимость символов и bidi; IDNAError — ValueError
            elif not ASCII_LABEL.fullmatch(label):
                return False
    except ValueError:
        return False
    return True


def is_web_url(value: str) -> bool:
    # "\" браузер читает как "/" и может увидеть другой хост, чем urlsplit
    if not value.isprintable() or " " in value or "\\" in value:
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and port != 0 and is_web_host(parts.netloc, parts.hostname or "")


def clean_fields(raw: dict[str, str], limits: dict[str, int]) -> tuple[dict, dict]:
    values, errors = {}, {}
    for name, limit in limits.items():
        value = raw[name].replace("\r\n", "\n").strip()
        if len(value) > limit:
            errors[name] = [f"Не больше {limit} символов."]
        elif "\x00" in value:
            # PostgreSQL не хранит NUL в тексте
            errors[name] = ["Удалите недопустимые символы."]
        values[name] = value or None
    return values, errors


def clean_preferences(preferences: str, unwanted_gifts: str) -> dict[str, str | None]:
    values, errors = clean_fields({"preferences": preferences, "unwanted_gifts": unwanted_gifts}, PREFERENCE_LIMITS)
    if errors:
        raise WishlistValidationError(errors)
    return values


def clean_item(title: str, description: str, product_url: str) -> dict[str, str | None]:
    raw = {"title": title, "description": description, "product_url": product_url}
    values, errors = clean_fields(raw, ITEM_LIMITS)
    if values["title"] is None:
        errors["title"] = ["Введите название подарка."]
    url = values["product_url"]
    if url and "product_url" not in errors and not is_web_url(url):
        errors["product_url"] = ["Укажите ссылку вида https://example.com без пробелов."]
    if errors:
        raise WishlistValidationError(errors)
    return values


@contextmanager
def editing(group_id: uuid.UUID, user_id: uuid.UUID) -> Iterator[Membership]:
    try:
        # K11: все проверки — только после блокировки группы, по заново прочитанным строкам
        group = lock_group(group_id)
        membership = db.session.scalar(
            select(Membership)
            .where(Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active")
            .execution_options(populate_existing=True)
        )
        if group is None or membership is None:
            raise GroupNotFoundError("Группа не найдена.")
        if group.status == "COMPLETED":
            raise GroupConflictError("Группа завершена: вишлист доступен только для чтения.", group.status)
        yield membership
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def update_preferences(group_id: uuid.UUID, user_id: uuid.UUID, preferences: str, unwanted_gifts: str) -> None:
    with editing(group_id, user_id) as membership:
        for name, value in clean_preferences(preferences, unwanted_gifts).items():
            setattr(membership, name, value)


def add_item(group_id: uuid.UUID, user_id: uuid.UUID, title: str, description: str, product_url: str) -> None:
    with editing(group_id, user_id) as membership:
        values = clean_item(title, description, product_url)
        count = db.session.scalar(
            select(func.count()).select_from(WishlistItem).where(WishlistItem.membership_id == membership.id)
        )
        if count >= MAX_ITEMS:
            raise WishlistValidationError({}, f"В вишлисте может быть не больше {MAX_ITEMS} позиций.")
        db.session.add(WishlistItem(membership_id=membership.id, **values))


def edit_item(
    group_id: uuid.UUID, user_id: uuid.UUID, item_id: uuid.UUID, title: str, description: str, product_url: str
) -> None:
    with editing(group_id, user_id) as membership:
        item = db.session.scalar(
            select(WishlistItem)
            .where(WishlistItem.id == item_id, WishlistItem.membership_id == membership.id)
            .execution_options(populate_existing=True)
        )
        if item is None:
            raise GroupNotFoundError("Позиция не найдена.")
        for name, value in clean_item(title, description, product_url).items():
            setattr(item, name, value)


def delete_item(group_id: uuid.UUID, user_id: uuid.UUID, item_id: uuid.UUID) -> None:
    with editing(group_id, user_id) as membership:
        deleted = db.session.execute(
            delete(WishlistItem).where(WishlistItem.id == item_id, WishlistItem.membership_id == membership.id)
        )
        if deleted.rowcount == 0:
            raise GroupNotFoundError("Позиция не найдена.")


def read_wishlist(membership_id: uuid.UUID | None) -> dict:
    # K14: один запрос — один снимок; после обезличивания не вернутся ни пожелания, ни позиции
    rows = db.session.execute(
        select(
            Membership.preferences,
            Membership.unwanted_gifts,
            WishlistItem.id,
            WishlistItem.title,
            WishlistItem.description,
            WishlistItem.product_url,
        )
        .select_from(Membership)
        .outerjoin(WishlistItem, WishlistItem.membership_id == Membership.id)
        .where(Membership.id == membership_id, Membership.status == "active", Membership.user_id.is_not(None))
        .order_by(WishlistItem.created_at, WishlistItem.id)
    ).all()
    return {
        "preferences": rows[0].preferences if rows else None,
        "unwanted_gifts": rows[0].unwanted_gifts if rows else None,
        "items": [
            {"id": row.id, "title": row.title, "description": row.description, "product_url": row.product_url}
            for row in rows
            if row.id is not None
        ],
    }


def get_membership_wishlist(membership_id: uuid.UUID | None) -> dict:
    # Доступ не проверяется: membership_id берется только из назначения текущего пользователя
    wishlist = read_wishlist(membership_id)
    items = [{name: item[name] for name in ITEM_LIMITS} for item in wishlist["items"]]
    return wishlist | {"items": items}


def wishlist_view(group_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    row = db.session.execute(
        select(Group.name, Group.budget, Group.status, Membership.id.label("membership_id"))
        .join(Membership, Membership.group_id == Group.id)
        .where(Group.id == group_id, Membership.user_id == user_id, Membership.status == "active")
    ).first()
    if row is None:
        raise GroupNotFoundError("Группа не найдена.")
    wishlist = read_wishlist(row.membership_id)
    return {
        "group": {"id": group_id, "name": row.name, "budget": format_budget(row.budget), "status": row.status},
        "preferences": wishlist["preferences"],
        "unwanted_gifts": wishlist["unwanted_gifts"],
        "wishlist_items": wishlist["items"],
    }
