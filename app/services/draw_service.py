import hashlib
import json
import random
import uuid
from datetime import datetime

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import aliased

from app.extensions import db
from app.models import Assignment, Exclusion, Group, Membership, User, utc_now
from app.services.draw import DrawImpossibleError, draw_pairs
from app.services.groups import GroupConflictError, GroupForbiddenError, GroupNotFoundError
from app.services.notifications import add_notifications
from app.services.wishlists import get_membership_wishlist

ANONYMIZED_NAME = "Удалённый участник"
UNCHANGED_INPUTS = "Состав и исключения не изменились после неудачной попытки."
NO_DISTRIBUTION = "Исключения не позволяют распределить пары — уберите часть исключений."


class InvalidExclusion(Exception):
    pass


def lock_group_for_organizer(group_id: uuid.UUID, user_id: uuid.UUID) -> Group:
    # K11: группа могла быть загружена в сессии раньше, поэтому ее строка перечитывается
    group = db.session.execute(
        select(Group).where(Group.id == group_id).with_for_update().execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if group is None:
        raise GroupNotFoundError("Группа не найдена.")
    check_organizer(group_id, user_id)
    return group


def check_organizer(group_id: uuid.UUID, user_id: uuid.UUID) -> None:
    role = db.session.scalar(
        select(Membership.role).where(
            Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active"
        )
    )
    if role is None:
        raise GroupNotFoundError("Группа не найдена.")
    if role != "organizer":
        raise GroupForbiddenError("Это действие доступно только организатору.")


def check_open(group: Group) -> None:
    if group.status != "OPEN":
        raise GroupConflictError("Жеребьёвка уже проведена.", group_status=group.status)


def participants(group_id: uuid.UUID) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    rows = db.session.execute(
        select(Membership.id, Membership.user_id, User.display_name)
        .join(User, User.id == Membership.user_id)
        .where(Membership.group_id == group_id, Membership.status == "active", Membership.user_id.is_not(None))
        .order_by(Membership.id)
    )
    return {member_id: (user_id, name) for member_id, user_id, name in rows}


def exclusion_pairs(group_id: uuid.UUID, members: dict) -> list[tuple[uuid.UUID, uuid.UUID]]:
    rows = db.session.execute(
        select(Exclusion.member_a_id, Exclusion.member_b_id).where(Exclusion.group_id == group_id)
    )
    return [(a, b) for a, b in rows if a in members and b in members]


def hash_draw_inputs(member_ids, exclusions: list) -> str:
    data = [sorted(str(member_id) for member_id in member_ids), sorted(f"{a}:{b}" for a, b in exclusions)]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def impossibility_reason(members: dict, exclusions: list) -> str | None:
    if len(members) < 2:
        return "Для жеребьёвки нужно минимум 2 участника."
    excluded_count = dict.fromkeys(members, 0)
    for a, b in exclusions:
        excluded_count[a] += 1
        excluded_count[b] += 1
    for member_id, count in excluded_count.items():
        if count == len(members) - 1:
            return f"У участника «{members[member_id][1]}» исключены все возможные получатели."
    return None


def check_pairs(pairs: dict, member_ids, exclusions) -> None:
    # Ошибка алгоритма не должна попасть в БД: результат проверяется независимо от draw_pairs
    expected = set(member_ids)
    forbidden = {frozenset(pair) for pair in exclusions}
    complete = set(pairs) == expected and set(pairs.values()) == expected
    broken = any(giver == receiver or frozenset((giver, receiver)) in forbidden for giver, receiver in pairs.items())
    if not complete or broken:
        raise RuntimeError("Жеребьёвка вернула некорректное распределение")


def draw_locked_group(
    group: Group, organizer_ids: list[uuid.UUID], now: datetime, rng: random.Random | None = None
) -> str | None:
    """Жеребьёвка под уже взятой блокировкой группы без commit; возвращает причину отказа или None"""
    members = participants(group.id)
    exclusions = exclusion_pairs(group.id, members)
    inputs_hash = hash_draw_inputs(members, exclusions)
    if inputs_hash == group.failed_inputs_hash:
        return UNCHANGED_INPUTS

    reason = impossibility_reason(members, exclusions)
    if reason is None:
        try:
            pairs = draw_pairs(list(members), exclusions, rng)
        except DrawImpossibleError:
            reason = NO_DISTRIBUTION
    if reason is not None:
        group.failed_inputs_hash = inputs_hash
        add_notifications(organizer_ids, group.id, "draw_impossible", f"{group.id}:{inputs_hash}")
        return reason

    check_pairs(pairs, members, exclusions)
    db.session.execute(
        insert(Assignment),
        [{"group_id": group.id, "giver_id": giver, "receiver_id": receiver} for giver, receiver in pairs.items()],
    )
    add_notifications([user for user, _ in members.values()], group.id, "draw_done", str(group.id))
    group.status = "DRAWN"
    group.drawn_at = now
    group.failed_inputs_hash = None
    return None


def run_draw(group_id: uuid.UUID, user_id: uuid.UUID, rng: random.Random | None = None) -> str | None:
    """Возвращает причину отказа, если распределение невозможно, и None после успешной жеребьёвки"""
    try:
        group = lock_group_for_organizer(group_id, user_id)
        check_open(group)
        reason = draw_locked_group(group, [user_id], utc_now(), rng)
        db.session.commit()
        return reason
    except Exception:
        db.session.rollback()
        raise


def parse_member_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise InvalidExclusion("Выберите участников из списка.") from None


def add_exclusion(group_id: uuid.UUID, user_id: uuid.UUID, first: str, second: str) -> None:
    try:
        group = lock_group_for_organizer(group_id, user_id)
        check_open(group)
        member_a, member_b = sorted((parse_member_id(first), parse_member_id(second)))
        if member_a == member_b:
            raise InvalidExclusion("Выберите двух разных участников.")
        if not {member_a, member_b} <= set(participants(group.id)):
            raise InvalidExclusion("Участник не найден в группе.")
        duplicate = db.session.scalar(
            select(Exclusion.id).where(
                Exclusion.group_id == group.id, Exclusion.member_a_id == member_a, Exclusion.member_b_id == member_b
            )
        )
        if duplicate is not None:
            raise GroupConflictError("Такое исключение уже есть.", group_status=group.status)
        db.session.add(Exclusion(group_id=group.id, member_a_id=member_a, member_b_id=member_b))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def delete_exclusion(group_id: uuid.UUID, user_id: uuid.UUID, exclusion_id: uuid.UUID) -> None:
    try:
        group = lock_group_for_organizer(group_id, user_id)
        check_open(group)
        deleted = db.session.execute(
            delete(Exclusion).where(Exclusion.id == exclusion_id, Exclusion.group_id == group.id)
        )
        if deleted.rowcount == 0:
            raise GroupNotFoundError("Исключение не найдено.")
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def exclusions_view(group_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    check_organizer(group_id, user_id)
    status = db.session.scalar(select(Group.status).where(Group.id == group_id))
    member_a, member_b = aliased(Membership), aliased(Membership)
    user_a, user_b = aliased(User), aliased(User)
    # Имена читаются тем же запросом, что и пары: иначе пара с только что вступившим останется без имени
    rows = db.session.execute(
        select(Exclusion.id, user_a.display_name, user_b.display_name)
        .join(member_a, member_a.id == Exclusion.member_a_id)
        .join(member_b, member_b.id == Exclusion.member_b_id)
        .outerjoin(user_a, user_a.id == member_a.user_id)
        .outerjoin(user_b, user_b.id == member_b.user_id)
        .where(Exclusion.group_id == group_id)
    )
    exclusions = [
        {"id": exclusion_id, "member_a_name": name_a or ANONYMIZED_NAME, "member_b_name": name_b or ANONYMIZED_NAME}
        for exclusion_id, name_a, name_b in rows
    ]
    members = [{"id": member_id, "display_name": name} for member_id, (_, name) in participants(group_id).items()]
    return {
        "group": {"id": group_id},
        "can_edit": status == "OPEN",
        "members": sorted(members, key=lambda member: member["display_name"]),
        "exclusions": sorted(exclusions, key=lambda item: (item["member_a_name"], item["member_b_name"])),
        "error": None,
    }


def recipient_view(group_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    receiver = aliased(Membership)
    # Один запрос — один снимок: статус группы не расходится с назначением во время жеребьевки
    row = db.session.execute(
        select(
            Group.name,
            Group.budget,
            Group.exchange_at,
            Group.status,
            receiver.id.label("receiver_id"),
            Assignment.purchased_at,
            Assignment.revealed_at,
            User.display_name,
            User.avatar_key,
        )
        .select_from(Membership)
        .join(Group, Group.id == Membership.group_id)
        .outerjoin(Assignment, Assignment.giver_id == Membership.id)
        .outerjoin(receiver, receiver.id == Assignment.receiver_id)
        .outerjoin(User, User.id == receiver.user_id)
        .where(Membership.group_id == group_id, Membership.user_id == user_id, Membership.status == "active")
    ).first()
    if row is None:
        raise GroupNotFoundError("Группа не найдена.")

    recipient = assignment = None
    if row.receiver_id is not None:
        recipient = {"display_name": row.display_name or ANONYMIZED_NAME, "avatar_key": row.avatar_key}
        assignment = {"purchased_at": row.purchased_at, "revealed_at": row.revealed_at}
    return {
        "group": {
            "id": group_id,
            "name": row.name,
            "budget": row.budget,
            "exchange_at": row.exchange_at,
            "status": row.status,
        },
        "budget": row.budget,
        "recipient": recipient,
        "assignment": assignment,
        "wishlist": get_membership_wishlist(row.receiver_id),
    }
