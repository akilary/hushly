import uuid

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.exceptions import Forbidden, NotFound

from app.routes.groups import group_urls
from app.services import draw_service
from app.services.draw_service import InvalidExclusion
from app.services.groups import GroupConflictError, GroupForbiddenError, GroupNotFoundError, format_budget
from app.services.lifecycle import PURCHASE_STATUSES, REVEAL_STATUSES

bp = Blueprint("draw", __name__)


@bp.errorhandler(GroupNotFoundError)
def not_found(error):
    return NotFound()


@bp.errorhandler(GroupForbiddenError)
def forbidden(error):
    return Forbidden()


def render_exclusions(group_id: uuid.UUID, error: str | None = None, status: int = 200):
    context = draw_service.exclusions_view(group_id, current_user.id)
    context["error"] = error
    return render_template("groups/_exclusions.html", **context), status


@bp.get("/groups/<uuid:group_id>/exclusions")
@login_required
def exclusions(group_id: uuid.UUID):
    return render_exclusions(group_id)


@bp.post("/groups/<uuid:group_id>/exclusions")
@login_required
def add_exclusion(group_id: uuid.UUID):
    try:
        draw_service.add_exclusion(
            group_id, current_user.id, request.form.get("member_a", ""), request.form.get("member_b", "")
        )
    except InvalidExclusion as error:
        return render_exclusions(group_id, str(error), 422)
    except GroupConflictError as error:
        return render_exclusions(group_id, str(error), 409)
    return render_exclusions(group_id)


@bp.post("/groups/<uuid:group_id>/exclusions/<uuid:exclusion_id>/delete")
@login_required
def delete_exclusion(group_id: uuid.UUID, exclusion_id: uuid.UUID):
    try:
        draw_service.delete_exclusion(group_id, current_user.id, exclusion_id)
    except GroupConflictError as error:
        return render_exclusions(group_id, str(error), 409)
    return render_exclusions(group_id)


@bp.post("/groups/<uuid:group_id>/draw")
@login_required
def run(group_id: uuid.UUID):
    try:
        error = draw_service.run_draw(group_id, current_user.id)
    except GroupConflictError as conflict:
        error = str(conflict)
    if error:
        flash(error, "error")
    else:
        flash("Жеребьёвка проведена. Каждый участник видит только своего получателя.", "success")
    return redirect(url_for("groups.detail", group_id=group_id), 303)


@bp.get("/groups/<uuid:group_id>/recipient")
@login_required
def recipient(group_id: uuid.UUID):
    context = draw_service.recipient_view(group_id, current_user.id)
    context["budget"] = format_budget(context["budget"])
    status, assignment = context["group"]["status"], context["assignment"]
    if assignment is not None:
        if status in PURCHASE_STATUSES:
            context["purchased_action"] = url_for("progress.purchased", group_id=group_id)
        if status in REVEAL_STATUSES and assignment["revealed_at"] is None:
            context["reveal_action"] = url_for("progress.reveal", group_id=group_id)
            context["can_reveal"] = True
    return render_template("draw/recipient.html", **context, group_urls=group_urls(group_id))
