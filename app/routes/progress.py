import uuid
from collections.abc import Callable

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.exceptions import NotFound

from app.routes.groups import group_urls, writer_id
from app.services import lifecycle
from app.services.groups import GroupConflictError, GroupNotFoundError
from app.services.lifecycle import GiftStateError

bp = Blueprint("progress", __name__)


@bp.errorhandler(GroupNotFoundError)
def not_found(error):
    return NotFound()


def render_page(group_id: uuid.UUID, status: int = 200, error: str | None = None):
    context = lifecycle.progress_view(group_id, current_user.id)
    actions = {
        f"{name}_action": url_for(f"progress.{name}", group_id=group_id) for name in ("purchased", "received", "reveal")
    }
    page = render_template(
        "progress/index.html", **context, **actions, progress_error=error, group_urls=group_urls(group_id)
    )
    return page, status


def apply(group_id: uuid.UUID, change: Callable[[uuid.UUID], None], message: str):
    try:
        change(writer_id())
    except GroupConflictError as error:
        return render_page(group_id, 409, str(error))
    except GiftStateError as error:
        return render_page(group_id, 422, str(error))
    flash(message, "success")
    return redirect(url_for("progress.index", group_id=group_id), 303)


@bp.get("/groups/<uuid:group_id>/progress")
@login_required
def index(group_id: uuid.UUID):
    return render_page(group_id)


@bp.post("/groups/<uuid:group_id>/gift/purchased")
@login_required
def purchased(group_id: uuid.UUID):
    desired = request.form.get("desired_state", "")
    return apply(group_id, lambda user_id: lifecycle.set_purchased(group_id, user_id, desired), "Отметка сохранена.")


@bp.post("/groups/<uuid:group_id>/gift/received")
@login_required
def received(group_id: uuid.UUID):
    desired = request.form.get("desired_state", "")
    return apply(group_id, lambda user_id: lifecycle.set_received(group_id, user_id, desired), "Отметка сохранена.")


@bp.post("/groups/<uuid:group_id>/reveal")
@login_required
def reveal(group_id: uuid.UUID):
    return apply(group_id, lambda user_id: lifecycle.reveal(group_id, user_id), "Получатель теперь видит ваше имя.")
