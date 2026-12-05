import uuid

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.exceptions import NotFound

from app.routes.groups import group_urls, writer_id
from app.services import chat as chat_service
from app.services.chat import WRITABLE_STATUSES, MessageValidationError
from app.services.groups import GroupConflictError, GroupNotFoundError

bp = Blueprint("chat", __name__)
CHANNEL_PATH = "/groups/<uuid:group_id>/chats/<any(recipient, santa):channel>"
MAX_CURSOR = 2**31 - 1


@bp.errorhandler(GroupNotFoundError)
def not_found(error):
    return NotFound()


def messages_url(group_id: uuid.UUID, channel: str, **cursor: int) -> str:
    return url_for("chat.messages", group_id=group_id, channel=channel, **cursor)


def composer_context(group_id: uuid.UUID, channel: str, can_send: bool, body: str = "", error: str | None = None):
    return {
        "channel": channel,
        "can_send": can_send,
        "post_url": url_for("chat.send", group_id=group_id, channel=channel),
        "client_token": uuid.uuid4(),
        "body": body,
        "error": error,
    }


def render_page(group_id: uuid.UUID, channel: str, status: int = 200, body: str = "", error: str | None = None):
    view = chat_service.chat_view(group_id, current_user.id, channel)
    context = view | composer_context(group_id, channel, view["can_send"], body, error)
    context["channel_urls"] = {
        name: url_for("chat.index", group_id=group_id, channel=name) for name in ("recipient", "santa")
    }
    if view["assigned"]:
        messages = view["messages"]
        context["poll_url"] = messages_url(group_id, channel, after=messages[-1]["seq"] if messages else 0)
        if view["has_older"]:
            context["older_url"] = messages_url(group_id, channel, before=messages[0]["seq"])
    return render_template("chat/index.html", **context, group_urls=group_urls(group_id)), status


def rejected(group_id: uuid.UUID, channel: str, status: int, can_send: bool, body: str, error: str):
    if "HX-Request" not in request.headers:
        return render_page(group_id, channel, status, body, error)
    context = composer_context(group_id, channel, can_send, body, error)
    return render_template("chat/_composer.html", **context, autofocus=True), status


def read_cursor() -> dict[str, int]:
    given = [name for name in ("after", "before") if name in request.args]
    if len(given) != 1:
        abort(400)
    value = request.args[given[0]]
    if not (value.isascii() and value.isdigit() and len(value) <= 10 and int(value) <= MAX_CURSOR):
        abort(400)
    return {given[0]: int(value)}


@bp.get("/groups/<uuid:group_id>/chats")
@bp.get(CHANNEL_PATH)
@login_required
def index(group_id: uuid.UUID, channel: str = "recipient"):
    return render_page(group_id, channel)


@bp.get(f"{CHANNEL_PATH}/messages")
@login_required
def messages(group_id: uuid.UUID, channel: str):
    cursor = read_cursor()
    found, has_more = chat_service.read_messages(group_id, current_user.id, channel, **cursor)
    context = {"channel": channel, "messages": found}
    if "before" in cursor:
        if has_more:
            context["older_url"] = messages_url(group_id, channel, before=found[0]["seq"])
    elif found:
        context["poll_url"] = messages_url(group_id, channel, after=found[-1]["seq"])
        context["poll_now"] = has_more
        context["drop_empty"] = cursor["after"] == 0
    else:
        # 204 не заменяет элемент опроса: cursor остается прежним
        return "", 204
    return render_template("chat/_messages.html", **context)


@bp.post(f"{CHANNEL_PATH}/messages")
@login_required
def send(group_id: uuid.UUID, channel: str):
    body = request.form.get("body", "")
    try:
        chat_service.send_message(group_id, writer_id(), channel, body, request.form.get("client_token", ""))
    except MessageValidationError as error:
        return rejected(group_id, channel, 422, True, body, str(error))
    except GroupConflictError as error:
        return rejected(group_id, channel, 409, error.group_status in WRITABLE_STATUSES, body, str(error))
    if "HX-Request" not in request.headers:
        return redirect(url_for("chat.index", group_id=group_id, channel=channel), 303)
    # Отправка меняет только форму: сообщение в ленту добавляет опрос, получивший это событие
    context = composer_context(group_id, channel, True)
    return render_template("chat/_composer.html", **context, autofocus=True), {"HX-Trigger": "chat:sent"}
