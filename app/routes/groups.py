from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace

from flask import Blueprint, Flask, Response, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app.extensions import db, login_manager
from app.services import groups as group_service
from app.services.groups import (
    GroupConflictError,
    GroupForbiddenError,
    GroupNotFoundError,
    GroupValidationError,
    InviteInvalidError,
    UserGoneError,
)

bp = Blueprint("groups", __name__)


@dataclass
class _Field:
    """Поле формы с введённым значением и списком ошибок"""

    data: str | bool = ""
    errors: list[str] = field(default_factory=list)


def group_urls(group_id: uuid.UUID) -> dict[str, str | None]:
    """Собирает ссылки только для зарегистрированных вложенных разделов группы"""
    views = current_app.view_functions
    return {
        "detail": url_for("groups.detail", group_id=group_id),
        "wishlist": url_for("wishlists.index", group_id=group_id) if "wishlists.index" in views else None,
        "recipient": url_for("draw.recipient", group_id=group_id) if "draw.recipient" in views else None,
        "chat": url_for("chat.index", group_id=group_id) if "chat.index" in views else None,
        "progress": url_for("progress.index", group_id=group_id) if "progress.index" in views else None,
    }


def writer_id() -> uuid.UUID:
    user_id = current_user.id
    # K11: user_loader уже открыл транзакцию, а запись должна начинаться с блокировки группы.
    # close() ничего не коммитит и не сбрасывает загруженные поля current_user, поэтому повторного SELECT нет
    db.session.close()
    return user_id


def _invite_context(
    group_id: uuid.UUID,
    *,
    invite_url: str = "",
    invite_active: bool = False,
    invite_expires_at: str = "",
    group_status: str = "OPEN",
    invite_error: str | None = None,
) -> dict[str, object]:
    """Собирает контекст фрагмента приглашения"""
    return {
        "invite_url": invite_url,
        "invite_active": invite_active,
        "invite_expires_at": invite_expires_at,
        "group_status": group_status,
        "invite_error": invite_error,
        "invite_action": url_for("groups.invite", group_id=group_id),
        "invite_revoke_action": url_for("groups.revoke_invite", group_id=group_id),
    }


def register_groups(app: Flask) -> None:
    """Регистрирует Blueprint групп и приглашений"""
    app.register_blueprint(bp)


@bp.get("/groups")
@login_required
def index() -> str:
    """Отображает список групп текущего пользователя"""
    return render_template("groups/index.html", groups=group_service.list_user_groups(current_user.id))


@bp.route("/groups/new", methods=["GET", "POST"])
@login_required
def create() -> Response | tuple[str, int] | str:
    """Создаёт новую группу обмена подарками"""
    if request.method == "GET":
        return render_template("groups/new.html", form=None)

    name = request.form.get("name") or ""
    budget = request.form.get("budget") or ""
    draw_at = request.form.get("draw_at") or ""
    exchange_at = request.form.get("exchange_at") or ""
    auto_draw = request.form.get("auto_draw") in ("1", "true", "on", "yes")

    try:
        group = group_service.create_group(
            current_user.id,
            name=name,
            budget_raw=budget,
            draw_at_raw=draw_at,
            exchange_at_raw=exchange_at,
            auto_draw=auto_draw,
        )
    except GroupValidationError as exc:
        form = SimpleNamespace(
            name=_Field(name.strip(), exc.errors.get("name", [])),
            budget=_Field(budget.strip(), exc.errors.get("budget", [])),
            draw_at=_Field(draw_at.strip(), exc.errors.get("draw_at", [])),
            exchange_at=_Field(exchange_at.strip(), exc.errors.get("exchange_at", [])),
            auto_draw=_Field(auto_draw),
        )
        return render_template("groups/new.html", form=form, form_error="Проверьте заполненные поля."), 422
    except UserGoneError:
        return login_manager.unauthorized()

    flash("Группа создана.", "success")
    return redirect(url_for("groups.detail", group_id=group.id))


@bp.get("/groups/<uuid:group_id>")
@login_required
def detail(group_id: uuid.UUID) -> str:
    """Отображает карточку группы и список участников"""
    try:
        context = group_service.get_group_detail(group_id, current_user.id)
    except GroupNotFoundError:
        abort(404)

    draw_action = (
        url_for("draw.run", group_id=group_id)
        if "draw.run" in current_app.view_functions
        else f"/groups/{group_id}/draw"
    )
    return render_template(
        "groups/detail.html",
        **context,
        group_urls=group_urls(group_id),
        invite_action=url_for("groups.invite", group_id=group_id),
        invite_revoke_action=url_for("groups.revoke_invite", group_id=group_id),
        leave_action=url_for("groups.leave", group_id=group_id),
        draw_action=draw_action,
    )


@bp.post("/groups/<uuid:group_id>/invite")
@login_required
def invite(group_id: uuid.UUID) -> tuple[str, int] | str:
    """Выпускает новую ссылку-приглашение и возвращает HTML-фрагмент"""
    try:
        raw_token, expires_at = group_service.create_invite(group_id, current_user.id)
    except GroupNotFoundError:
        abort(404)
    except GroupForbiddenError:
        abort(403)
    except GroupConflictError as exc:
        ctx = _invite_context(
            group_id,
            group_status=exc.group_status or "DRAWN",
            invite_error=str(exc),
        )
        return render_template("groups/_invite.html", **ctx), 409

    invite_url = url_for("groups.join", token=raw_token, _external=True)
    ctx = _invite_context(
        group_id,
        invite_url=invite_url,
        invite_active=True,
        invite_expires_at=expires_at,
    )
    return render_template("groups/_invite.html", **ctx)


@bp.post("/groups/<uuid:group_id>/invite/revoke")
@login_required
def revoke_invite(group_id: uuid.UUID) -> tuple[str, int] | str:
    """Отзывает действующую ссылку-приглашение и возвращает HTML-фрагмент"""
    try:
        group_service.revoke_invite(group_id, current_user.id)
    except GroupNotFoundError:
        abort(404)
    except GroupForbiddenError:
        abort(403)
    except GroupConflictError as exc:
        ctx = _invite_context(
            group_id,
            group_status=exc.group_status or "DRAWN",
            invite_error=str(exc),
        )
        return render_template("groups/_invite.html", **ctx), 409

    return render_template("groups/_invite.html", **_invite_context(group_id))


@bp.post("/groups/<uuid:group_id>/leave")
@login_required
def leave(group_id: uuid.UUID) -> Response:
    """Удаляет текущего участника из открытой группы"""
    try:
        group_service.leave_group(group_id, current_user.id)
    except GroupNotFoundError:
        abort(404)
    except GroupConflictError:
        abort(409)

    flash("Вы вышли из группы.", "info")
    return redirect(url_for("groups.index"))


@bp.route("/join/<token>", methods=["GET", "POST"])
def join(token: str) -> Response | tuple[str, int] | str:
    """Показывает предпросмотр группы по ссылке и присоединяет участника"""
    join_action = url_for("groups.join", token=token)

    if request.method == "GET":
        try:
            preview = group_service.get_invite_preview(token)
        except InviteInvalidError as exc:
            return render_template("groups/join.html", group=None, invite_error=str(exc), join_action=join_action), 404
        except GroupConflictError as exc:
            return render_template("groups/join.html", group=None, invite_error=str(exc), join_action=join_action), 409
        return render_template("groups/join.html", group=preview, join_action=join_action)

    if not current_user.is_authenticated:
        return login_manager.unauthorized()

    try:
        group_id, joined = group_service.join_group_by_token(token, current_user.id)
    except InviteInvalidError as exc:
        return render_template("groups/join.html", group=None, invite_error=str(exc), join_action=join_action), 404
    except GroupConflictError as exc:
        return render_template("groups/join.html", group=None, invite_error=str(exc), join_action=join_action), 409
    except UserGoneError:
        return login_manager.unauthorized()

    if joined:
        flash("Вы вступили в группу.", "success")
    else:
        flash("Вы уже участвуете в этой группе.", "info")
    return redirect(url_for("groups.detail", group_id=group_id))
