from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from flask import Flask, Response, make_response, render_template, request

ROOT_DIR = Path(__file__).resolve().parents[2]
APP_TEMPLATES_DIR = ROOT_DIR / "app" / "templates"
APP_STATIC_DIR = ROOT_DIR / "app" / "static"

PREVIEW_CSRF_TOKEN = "hushly-preview-csrf-token"


@dataclass(frozen=True)
class PreviewUser:
    is_authenticated: bool = False
    display_name: str = ""
    avatar_key: str = ""


def _preview_group_urls() -> dict[str, str]:
    return {
        "detail": "/groups/empty",
        "wishlist": "/groups/empty/wishlist",
        "recipient": "/groups/empty/recipient",
        "chat": "/groups/empty/chats",
        "progress": "/groups/empty/progress",
    }


def create_preview_app() -> Flask:
    """Thin standalone preview runner over production app/templates without create_app or DB."""
    app = Flask(
        __name__,
        template_folder=str(APP_TEMPLATES_DIR),
        static_folder=str(APP_STATIC_DIR),
        static_url_path="/static",
    )
    app.secret_key = "hushly-local-preview-only"

    @app.context_processor
    def inject_preview_context() -> dict[str, object]:
        return {
            "current_user": PreviewUser(),
            "csrf_token": lambda: PREVIEW_CSRF_TOKEN,
            "unread_notifications_count": 0,
            "group_urls": _preview_group_urls(),
        }

    @app.get("/")
    def landing() -> str:
        return render_template("landing.html")

    @app.route("/login", methods=["GET", "POST"])
    def login() -> str:
        return render_template("auth/login.html", form=None)

    @app.route("/register", methods=["GET", "POST"])
    def register() -> str:
        return render_template("auth/register.html", form=None)

    @app.post("/logout")
    def logout() -> Response:
        resp = make_response("", 302)
        resp.headers["Location"] = "/login"
        return resp

    @app.route("/profile", methods=["GET", "POST"])
    def profile() -> str:
        return render_template("auth/profile.html", form=None, profile={})

    @app.post("/profile/delete")
    def profile_delete() -> Response:
        resp = make_response("", 302)
        resp.headers["Location"] = "/login"
        return resp

    @app.get("/groups")
    def groups_index() -> str:
        return render_template("groups/index.html", groups=[])

    @app.route("/groups/new", methods=["GET", "POST"])
    def groups_new() -> str:
        return render_template("groups/new.html", form=None)

    @app.get("/groups/empty")
    def groups_detail() -> str:
        return render_template(
            "groups/detail.html",
            group={},
            my_role="organizer",
            members=[],
            exclusions=[],
            progress=None,
            invite_url="",
            invite_code="",
            invite_expires_at="",
        )

    @app.post("/groups/empty/invite")
    def groups_invite_preview() -> tuple[str, int]:
        token = request.headers.get("X-CSRFToken") or request.form.get("csrf_token")
        if token != PREVIEW_CSRF_TOKEN:
            return (
                render_template(
                    "groups/_invite.html",
                    invite_error="Отсутствует или неверен CSRF-токен.",
                ),
                422,
            )
        return (
            render_template(
                "groups/_invite.html",
                invite_error="В автономном предпросмотре ссылки приглашений не сохраняются в БД.",
            ),
            409,
        )

    @app.route("/join/empty", methods=["GET", "POST"])
    def groups_join() -> str:
        return render_template("groups/join.html", group={})

    @app.route("/wishlist", methods=["GET", "POST"])
    @app.route("/groups/empty/wishlist", methods=["GET", "POST"])
    def wishlist_index() -> str:
        return render_template(
            "wishlist/index.html",
            group={},
            wishlist_items=[],
            preferences="",
            unwanted_gifts="",
        )

    @app.get("/recipient")
    @app.get("/groups/empty/recipient")
    def recipient_index() -> str:
        return render_template(
            "draw/recipient.html",
            group={},
            recipient=None,
            wishlist={},
            budget=None,
            assignment=None,
            can_reveal=False,
        )

    @app.get("/chat")
    @app.get("/groups/empty/chats")
    def chat_preview() -> str:
        return render_template("partials/chat_shell.html", group={}, messages=[])

    @app.get("/progress")
    @app.get("/groups/empty/progress")
    def progress_index() -> str:
        return render_template(
            "progress/index.html",
            group={},
            progress={},
            has_assignment=False,
            my_purchased=False,
            my_received=False,
        )

    @app.get("/notifications")
    def notifications_index() -> str:
        active_filter = request.args.get("filter", "all")
        if active_filter not in ("all", "unread"):
            active_filter = "all"
        return render_template(
            "notifications/index.html",
            notifications=[],
            current_filter=active_filter,
        )

    @app.post("/preview/htmx-check")
    def htmx_check() -> Response:
        mode = request.form.get("mode", "422")
        header_token = request.headers.get("X-CSRFToken", "")

        if mode == "401":
            resp = make_response("", 401)
            resp.headers["HX-Redirect"] = "/login"
            return resp

        if header_token != PREVIEW_CSRF_TOKEN:
            html = (
                '<div class="n-alert n-alert-error" role="alert">'
                "<div><strong>Ошибка CSRF:</strong> заголовок X-CSRFToken не передан.</div>"
                "</div>"
            )
            return make_response(html, 422)

        if mode == "409":
            html = (
                '<div class="n-alert n-alert-warning" role="status">'
                "<div><strong>409 Conflict:</strong> заголовок X-CSRFToken принят.</div>"
                "</div>"
            )
            return make_response(html, 409)

        html = (
            '<div class="n-alert n-alert-error" role="alert">'
            "<div><strong>422 Unprocessable Entity:</strong> заголовок X-CSRFToken принят.</div>"
            "</div>"
        )
        return make_response(html, 422)

    return app


app = create_preview_app()

if __name__ == "__main__":
    app.run(debug=False)
