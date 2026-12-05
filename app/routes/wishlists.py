import uuid
from types import SimpleNamespace

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.exceptions import NotFound

from app.extensions import db
from app.routes.groups import group_urls
from app.services import wishlists as wishlist_service
from app.services.groups import GroupConflictError, GroupNotFoundError
from app.services.wishlists import ITEM_LIMITS, PREFERENCE_LIMITS, WishlistValidationError

bp = Blueprint("wishlists", __name__)


@bp.errorhandler(GroupNotFoundError)
def not_found(error):
    return NotFound()


@bp.errorhandler(GroupConflictError)
def closed(error):
    # K14: изменение завершенной группы отдает ту же страницу в режиме чтения
    return render_page(request.view_args["group_id"], 409)


def render_page(group_id: uuid.UUID, status: int = 200, **form_context):
    context = wishlist_service.wishlist_view(group_id, current_user.id)
    page = render_template("wishlist/index.html", **context, **form_context, group_urls=group_urls(group_id))
    return page, status


def writer_id() -> uuid.UUID:
    user_id = current_user.id
    # K11: user_loader уже открыл транзакцию, а запись должна начинаться с блокировки группы.
    # close() ничего не коммитит и не сбрасывает загруженные поля current_user, поэтому повторного SELECT нет
    db.session.close()
    return user_id


def submitted(fields: dict) -> dict[str, str]:
    return {name: request.form.get(name, "") for name in fields}


def form_with_errors(values: dict[str, str], errors: dict[str, list[str]]) -> SimpleNamespace:
    fields = {name: SimpleNamespace(data=value, errors=errors.get(name, [])) for name, value in values.items()}
    return SimpleNamespace(**fields)


def saved(group_id: uuid.UUID, message: str):
    flash(message, "success")
    return redirect(url_for("wishlists.index", group_id=group_id), 303)


@bp.get("/groups/<uuid:group_id>/wishlist")
@login_required
def index(group_id: uuid.UUID):
    return render_page(group_id)


@bp.post("/groups/<uuid:group_id>/wishlist/preferences")
@login_required
def preferences(group_id: uuid.UUID):
    values = submitted(PREFERENCE_LIMITS)
    try:
        wishlist_service.update_preferences(group_id, writer_id(), **values)
    except WishlistValidationError as error:
        form = form_with_errors(values, error.errors)
        return render_page(group_id, 422, preferences_form=form, preferences_error=str(error))
    return saved(group_id, "Предпочтения сохранены.")


@bp.post("/groups/<uuid:group_id>/wishlist/items")
@login_required
def add_item(group_id: uuid.UUID):
    values = submitted(ITEM_LIMITS)
    try:
        wishlist_service.add_item(group_id, writer_id(), **values)
    except WishlistValidationError as error:
        form = form_with_errors(values, error.errors)
        return render_page(group_id, 422, item_form=form, item_error=str(error))
    return saved(group_id, "Позиция добавлена.")


@bp.post("/groups/<uuid:group_id>/wishlist/items/<uuid:item_id>/edit")
@login_required
def edit_item(group_id: uuid.UUID, item_id: uuid.UUID):
    values = submitted(ITEM_LIMITS)
    try:
        wishlist_service.edit_item(group_id, writer_id(), item_id, **values)
    except WishlistValidationError as error:
        form = form_with_errors(values, error.errors)
        return render_page(group_id, 422, editing_item_id=item_id, edit_form=form, edit_error=str(error))
    return saved(group_id, "Позиция обновлена.")


@bp.post("/groups/<uuid:group_id>/wishlist/items/<uuid:item_id>/delete")
@login_required
def delete_item(group_id: uuid.UUID, item_id: uuid.UUID):
    wishlist_service.delete_item(group_id, writer_id(), item_id)
    return saved(group_id, "Позиция удалена.")
