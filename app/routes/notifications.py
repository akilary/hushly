import uuid

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.services import notifications as service

bp = Blueprint("notifications", __name__)
FILTERS = ("all", "unread")


@bp.app_context_processor
def navigation_counter() -> dict:
    # Фрагментам HTMX счетчик навигации не нужен: опрос чата не должен добавлять запрос
    if "HX-Request" in request.headers or not current_user.is_authenticated:
        return {}
    return {
        "notifications_url": url_for("notifications.index"),
        "unread_notifications_count": service.unread_count(current_user.id),
    }


def current_filter(value: str) -> str:
    return value if value in FILTERS else "all"


def back_to_list():
    selected = current_filter(request.form.get("filter", ""))
    return redirect(url_for("notifications.index", filter=selected), 303)


@bp.get("/notifications")
@login_required
def index():
    selected = current_filter(request.args.get("filter", ""))
    view = service.notifications_view(current_user.id, only_unread=selected == "unread")
    return render_template("notifications/index.html", **view, current_filter=selected)


@bp.post("/notifications/<uuid:notification_id>/read")
@login_required
def read(notification_id: uuid.UUID):
    if not service.mark_read(current_user.id, notification_id):
        abort(404)
    return back_to_list()


@bp.post("/notifications/read-all")
@login_required
def read_all():
    service.mark_read(current_user.id)
    return back_to_list()
