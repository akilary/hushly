from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import urlsplit

from flask import Blueprint, Flask, Response, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from app.config import DEFAULT_MESSAGE_RETENTION_DAYS
from app.extensions import db, login_manager
from app.models import User
from app.routes.groups import writer_id
from app.services import account as account_service
from app.services.account import AccountBusyError, AccountPasswordError, AccountSuccessorError

bp = Blueprint("auth", __name__)

ALLOWED_AVATARS = frozenset({"pine", "gift", "snowflake", "star", "bell", "candy", "mug", "candle"})
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_EMAIL_LEN = 254
MAX_NAME_LEN = 80
MIN_PASSWORD_LEN = 8
MAX_PASSWORD_LEN = 256
LOGIN_ERROR_TEXT = "Неверная почта или пароль."
_DUMMY_PASSWORD_HASH = generate_password_hash("hushly-timing-dummy")


@dataclass
class _Field:
    """Поле формы с введённым значением и списком ошибок"""

    data: str = ""
    errors: list[str] = field(default_factory=list)


def _safe_next_url(raw: str | None) -> str | None:
    """Возвращает локальный относительный URL редиректа или None для внешних адресов"""
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate or "\\" in candidate or any(ord(ch) < 32 for ch in candidate):
        return None
    # Проверяем исходную строку до urlsplit: для "///evil.com" urlsplit съедает первые два слеша как пустой netloc
    if not candidate.startswith("/") or candidate.startswith("//"):
        return None
    parts = urlsplit(candidate)
    if parts.scheme or parts.netloc:
        return None
    return candidate


def _render_profile(profile: dict, **context) -> str:
    """Рендерит профиль с действием удаления аккаунта"""
    delete_action = url_for("auth.delete_account")
    retention_days = current_app.config.get("MESSAGE_RETENTION_DAYS", DEFAULT_MESSAGE_RETENTION_DAYS)
    return render_template(
        "auth/profile.html",
        profile=profile,
        delete_action=delete_action,
        succession=account_service.succession_choices(current_user.id),
        retention_days=retention_days,
        **context,
    )


def _chosen_successors() -> dict[uuid.UUID, uuid.UUID]:
    """Читает поля successor_<id группы> формы удаления; нечитаемые значения игнорируются, их проверка — в сервисе"""
    chosen = {}
    for name, value in request.form.items():
        if not name.startswith("successor_"):
            continue
        try:
            chosen[uuid.UUID(name.removeprefix("successor_"))] = uuid.UUID(value)
        except ValueError:
            continue
    return chosen


def _profile_view(user: User) -> dict[str, str | None]:
    """Собирает безопасный словарь полей профиля для передачи в шаблон"""
    return {
        "display_name": user.display_name,
        "email": user.email,
        "avatar_key": user.avatar_key,
    }


def _unauthorized() -> Response:
    """Обрабатывает запрос без сессии: 302 для браузера или 401 с HX-Redirect для HTMX"""
    next_path = _safe_next_url(request.full_path.rstrip("?")) if request.method == "GET" else None
    login_url = url_for("auth.login", next=next_path) if next_path else url_for("auth.login")
    if request.headers.get("HX-Request") == "true":
        return Response("", status=401, headers={"HX-Redirect": login_url})
    return redirect(login_url)


def register_auth(app: Flask) -> None:
    """Регистрирует Blueprint авторизации и настраивает Flask-Login"""
    app.register_blueprint(bp)
    login_manager.login_view = "auth.login"
    login_manager.unauthorized_handler(_unauthorized)


@bp.route("/register", methods=["GET", "POST"])
def register() -> Response | tuple[str, int] | str:
    """Регистрирует нового пользователя и открывает сессию"""
    raw_next = request.form.get("next") if request.method == "POST" else request.args.get("next")
    safe_next = _safe_next_url(raw_next)

    if current_user.is_authenticated:
        return redirect(safe_next or url_for("auth.profile"))

    if request.method == "GET":
        return render_template("auth/register.html", form=None, next_url=safe_next)

    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""

    name_errors = []
    email_errors = []
    password_errors = []

    if not name:
        name_errors.append("Укажите отображаемое имя.")
    elif len(name) > MAX_NAME_LEN:
        name_errors.append(f"Имя не должно превышать {MAX_NAME_LEN} символов.")

    if not email:
        email_errors.append("Введите электронную почту.")
    elif len(email) > MAX_EMAIL_LEN or not EMAIL_RE.match(email):
        email_errors.append("Введите корректный адрес электронной почты.")

    if len(password) < MIN_PASSWORD_LEN:
        password_errors.append(f"Пароль должен содержать не менее {MIN_PASSWORD_LEN} символов.")
    elif len(password) > MAX_PASSWORD_LEN:
        password_errors.append(f"Пароль не должен превышать {MAX_PASSWORD_LEN} символов.")

    form = SimpleNamespace(
        name=_Field(name, name_errors),
        email=_Field(email, email_errors),
        password=_Field("", password_errors),
    )

    if name_errors or email_errors or password_errors:
        error = "Проверьте заполненные поля."
        return render_template("auth/register.html", form=form, form_error=error, next_url=safe_next), 422

    user = User(
        email=email,
        password_hash=generate_password_hash(password),
        display_name=name,
    )
    db.session.add(user)
    try:
        db.session.commit()
    except IntegrityError:
        # Занятый email ловим через ограничение БД с откатом, чтобы избежать гонки при параллельной регистрации
        db.session.rollback()
        form.email.errors.append("Эта почта уже зарегистрирована.")
        error = "Не удалось завершить регистрацию."
        return render_template("auth/register.html", form=form, form_error=error, next_url=safe_next), 422

    login_user(user)
    flash("Аккаунт создан.", "success")
    return redirect(safe_next or url_for("auth.profile"))


@bp.route("/login", methods=["GET", "POST"])
def login() -> Response | tuple[str, int] | str:
    """Аутентифицирует пользователя по почте и паролю"""
    raw_next = request.form.get("next") if request.method == "POST" else request.args.get("next")
    safe_next = _safe_next_url(raw_next)

    if current_user.is_authenticated:
        return redirect(safe_next or url_for("auth.profile"))

    if request.method == "GET":
        return render_template("auth/login.html", form=None, next_url=safe_next)

    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    form = SimpleNamespace(email=_Field(email), password=_Field())

    user = db.session.execute(db.select(User).where(User.email == email)).scalar_one_or_none() if email else None
    password_hash = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
    password_ok = bool(password) and check_password_hash(password_hash, password)
    if user is None or not password_ok:
        return (
            render_template(
                "auth/login.html",
                form=form,
                form_error=LOGIN_ERROR_TEXT,
                next_url=safe_next,
            ),
            422,
        )

    login_user(user)
    flash("Вы вошли в аккаунт.", "success")
    return redirect(safe_next or url_for("auth.profile"))


@bp.post("/logout")
@login_required
def logout() -> Response:
    """Завершает текущую пользовательскую сессию"""
    logout_user()
    flash("Вы вышли из аккаунта.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile() -> Response | tuple[str, int] | str:
    """Отображает и обновляет имя и аватар текущего пользователя"""
    if request.method == "GET":
        return _render_profile(_profile_view(current_user), form=None)

    name = (request.form.get("name") or "").strip()
    avatar_key = (request.form.get("avatar_key") or "").strip()

    name_errors = []
    avatar_errors = []

    if not name:
        name_errors.append("Укажите отображаемое имя.")
    elif len(name) > MAX_NAME_LEN:
        name_errors.append(f"Имя не должно превышать {MAX_NAME_LEN} символов.")

    if avatar_key and avatar_key not in ALLOWED_AVATARS:
        avatar_errors.append("Выберите аватар из доступного списка.")

    if name_errors or avatar_errors:
        form = SimpleNamespace(
            name=_Field(name, name_errors),
            avatar_key=_Field(avatar_key, avatar_errors),
        )
        return _render_profile(_profile_view(current_user), form=form, form_error="Проверьте данные профиля."), 422

    current_user.display_name = name
    current_user.avatar_key = avatar_key or None
    db.session.commit()
    flash("Профиль обновлён.", "success")
    return redirect(url_for("auth.profile"))


@bp.post("/profile/delete")
@login_required
def delete_account() -> Response | tuple[str, int]:
    """Удаляет аккаунт после подтверждения паролем и завершает сессию"""
    profile = _profile_view(current_user)
    try:
        account_service.delete_account(writer_id(), request.form.get("password", ""), _chosen_successors())
    except (AccountPasswordError, AccountSuccessorError) as error:
        return _render_profile(profile, form=None, delete_error=str(error)), 422
    except AccountBusyError as error:
        return _render_profile(profile, form=None, delete_error=str(error)), 409
    logout_user()
    flash("Аккаунт удалён.", "info")
    return redirect(url_for("auth.login"), 303)
