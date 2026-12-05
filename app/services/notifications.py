import uuid
from collections.abc import Iterable

from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.models import Notification


def add_notifications(user_ids: Iterable[uuid.UUID], group_id: uuid.UUID, kind: str, key: str) -> None:
    # Без commit: уведомления сохраняются только вместе с транзакцией вызывающего сервиса (CTR-01)
    rows = [
        {"user_id": user_id, "group_id": group_id, "kind": kind, "dedup_key": f"{kind}:{key}"}
        for user_id in user_ids
    ]
    if rows:
        statement = insert(Notification).values(rows)
        db.session.execute(statement.on_conflict_do_nothing(constraint="uq_notifications_user_dedup_key"))
