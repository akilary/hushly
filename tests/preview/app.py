from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from flask import Flask, Response, make_response, redirect, render_template, request

ROOT_DIR = Path(__file__).resolve().parents[2]
APP_TEMPLATES_DIR = ROOT_DIR / "app" / "templates"
APP_STATIC_DIR = ROOT_DIR / "app" / "static"

PREVIEW_CSRF_TOKEN = "hushly-preview-csrf-token"


@dataclass(frozen=True)
class PreviewUser:
    """Анонимная заглушка пользователя для предпросмотра шаблонов"""

    is_authenticated: bool = False
    display_name: str = ""
    avatar_key: str = ""


def _preview_group_urls() -> dict[str, str]:
    """Возвращает карту маршрутов пустой группы для навигации предпросмотра"""
    return {
        "detail": "/groups/empty",
        "wishlist": "/groups/empty/wishlist",
        "recipient": "/groups/empty/recipient",
        "chat": "/groups/empty/chats",
        "progress": "/groups/empty/progress",
    }


def create_preview_app() -> Flask:
    """Собирает изолированное Flask-приложение для просмотра всех экранов UI"""
    preview_app = Flask(
        __name__,
        template_folder=str(APP_TEMPLATES_DIR),
        static_folder=str(APP_STATIC_DIR),
        static_url_path="/static",
    )
    preview_app.secret_key = "hushly-local-preview-only"

    @preview_app.context_processor
    def inject_preview_context() -> dict[str, object]:
        """Подставляет базовый контекст шаблонов для режима предпросмотра"""
        return {
            "current_user": PreviewUser(),
            "csrf_token": lambda: PREVIEW_CSRF_TOKEN,
            "unread_notifications_count": 0,
            "home_url": "/",
            "notifications_url": "/notifications",
            "group_urls": _preview_group_urls(),
        }

    @preview_app.get("/")
    def landing() -> str:
        """Отдаёт главную посадочную страницу"""
        return render_template("landing.html")

    @preview_app.route("/login", methods=["GET", "POST"])
    def login() -> str:
        """Отдаёт экран входа"""
        return render_template("auth/login.html", form=None)

    @preview_app.route("/register", methods=["GET", "POST"])
    def register() -> str:
        """Отдаёт экран регистрации"""
        return render_template("auth/register.html", form=None)

    @preview_app.post("/logout")
    def logout() -> Response:
        """Имитирует выход с перенаправлением на страницу входа"""
        return redirect("/login")

    @preview_app.route("/profile", methods=["GET", "POST"])
    def profile() -> str:
        """Отдаёт экран профиля с пустыми значениями"""
        return render_template("auth/profile.html", form=None, profile={}, delete_action="/profile/delete")

    @preview_app.post("/profile/delete")
    def profile_delete() -> Response:
        """Имитирует удаление аккаунта с перенаправлением на вход"""
        return redirect("/login")

    @preview_app.get("/groups")
    def groups_index() -> str:
        """Отдаёт список групп в пустом состоянии"""
        return render_template("groups/index.html", groups=[])

    @preview_app.route("/groups/new", methods=["GET", "POST"])
    def groups_new() -> str:
        """Отдаёт форму создания новой группы"""
        return render_template("groups/new.html", form=None)

    @preview_app.get("/groups/empty")
    def groups_detail() -> str:
        """Отдаёт обзор группы в пустом состоянии"""
        return render_template(
            "groups/detail.html",
            group={},
            my_role="organizer",
            members=[],
            progress=None,
            invite_url="",
            invite_expires_at="",
        )

    @preview_app.post("/groups/empty/invite")
    def groups_invite_preview() -> tuple[str, int]:
        """Возвращает HTMX-фрагмент приглашения с проверкой тестового CSRF"""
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

    @preview_app.route("/join/empty", methods=["GET", "POST"])
    def groups_join() -> str:
        """Отдаёт страницу вступления в группу"""
        return render_template("groups/join.html", group={})

    @preview_app.route("/wishlist", methods=["GET", "POST"])
    @preview_app.route("/groups/empty/wishlist", methods=["GET", "POST"])
    def wishlist_index() -> str:
        """Отдаёт пустой вишлист участника"""
        return render_template(
            "wishlist/index.html",
            group={},
            wishlist_items=[],
            preferences="",
            unwanted_gifts="",
        )

    @preview_app.get("/recipient")
    @preview_app.get("/groups/empty/recipient")
    def recipient_index() -> str:
        """Отдаёт экран получателя до проведения жеребьёвки"""
        return render_template(
            "draw/recipient.html",
            group={},
            recipient=None,
            wishlist={},
            budget=None,
            assignment=None,
            can_reveal=False,
        )

    @preview_app.get("/chat")
    @preview_app.get("/groups/empty/chats")
    def chat_preview() -> str:
        """Отдаёт каркас анонимного чата в пустом состоянии"""
        return render_template(
            "chat/index.html",
            group={},
            channel="recipient",
            assigned=True,
            recipient_name="не назначен",
            can_send=False,
            messages=[],
            post_url="/groups/empty/chats",
        )

    @preview_app.get("/progress")
    @preview_app.get("/groups/empty/progress")
    def progress_index() -> str:
        """Отдаёт экран общего прогресса с нулевыми счётчиками"""
        return render_template(
            "progress/index.html",
            group={},
            progress={},
            has_assignment=False,
            my_purchased=False,
            my_received=False,
        )

    @preview_app.get("/notifications")
    def notifications_index() -> str:
        """Отдаёт пустую ленту уведомлений с фильтром"""
        active_filter = request.args.get("filter", "all")
        if active_filter not in ("all", "unread"):
            active_filter = "all"
        return render_template(
            "notifications/index.html",
            notifications=[],
            current_filter=active_filter,
        )

    @preview_app.post("/preview/htmx-check")
    def htmx_check() -> Response:
        """Эмулирует HTMX-ответы 401, 409 и 422 для проверки контракта K5"""
        mode = request.form.get("mode", "422")
        header_token = request.headers.get("X-CSRFToken", "")

        if mode == "401":
            resp = make_response("", 401)
            resp.headers["HX-Redirect"] = "/login"
            return resp

        if header_token != PREVIEW_CSRF_TOKEN:
            return _alert_response("Ошибка CSRF:", "заголовок X-CSRFToken не передан.", 422)
        if mode == "409":
            return _alert_response("409 Conflict:", "заголовок X-CSRFToken принят.", 409, "warning", "status")
        return _alert_response("422 Unprocessable Entity:", "заголовок X-CSRFToken принят.", 422)

    return preview_app


def _alert_response(
        title: str,
        text: str,
        status: int,
        variant: str = "error",
        role: str = "alert",
) -> Response:
    """Формирует HTML-фрагмент уведомления с заданным HTTP-статусом"""
    html = f'<div class="n-alert n-alert-{variant}" role="{role}"><div><strong>{title}</strong> {text}</div></div>'
    return make_response(html, status)


app = create_preview_app()

if __name__ == "__main__":
    app.run(debug=False)
