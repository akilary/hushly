"""Интеграционные тесты контракта K5 и готовности шаблонов S1-B с create_app()."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import flash, make_response, render_template, render_template_string

ROOT_DIR = Path(__file__).resolve().parents[2]
CSRF_META_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)">')

ALL_TEMPLATES = [
    "landing.html",
    "auth/login.html",
    "auth/register.html",
    "auth/profile.html",
    "groups/index.html",
    "groups/new.html",
    "groups/detail.html",
    "groups/join.html",
    "wishlist/index.html",
    "draw/recipient.html",
    "progress/index.html",
    "notifications/index.html",
    "partials/chat_shell.html",
]


def _field(data: str = "", errors: list[str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(data=data, errors=errors or [])


def test_base_html_renders_in_create_app_with_blocks_flash_user_and_csrf(app, client):
    @app.get("/_test/k5-base")
    def k5_base():
        flash("Проверка flash-сообщения", "success")
        return render_template_string(
            '{% extends "base.html" %}'
            "{% block title %}Проверка K5 — Hushly{% endblock %}"
            "{% block content %}<h1>Интеграция K5</h1>{% endblock %}"
            '{% block scripts %}<script data-k5-extra-script></script>{% endblock %}'
        )

    resp = client.get("/_test/k5-base")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    # Обязательные блоки base.html (title, content, scripts) и flash
    assert "<title>Проверка K5 — Hushly</title>" in html
    assert "<h1>Интеграция K5</h1>" in html
    assert "data-k5-extra-script" in html
    assert "Проверка flash-сообщения" in html

    # Реальный токен Flask-WTF CSRF и анонимный current_user из S0-A
    match = CSRF_META_RE.search(html)
    assert match is not None and len(match.group(1)) > 20
    assert 'href="/login"' in html
    assert 'href="/register"' in html

    # Локальная статика без CDN
    assert "/static/css/app.css" in html
    assert "/static/vendor/htmx.min.js" in html
    assert "/static/vendor/flatpickr/flatpickr.min.js" in html
    assert "/static/js/app.js" in html
    for forbidden in ("https://cdn", "http://cdn", "unpkg.com", "jsdelivr.net", "fonts.googleapis.com"):
        assert forbidden not in html


@pytest.mark.parametrize("template_name", ALL_TEMPLATES)
def test_all_templates_render_cleanly_in_create_app(app, template_name):
    with app.test_request_context("/"):
        html = render_template(template_name)

    assert len(re.findall(r"<h1\b", html)) == 1
    match = CSRF_META_RE.search(html)
    assert match is not None and len(match.group(1)) > 20
    assert "/static/css/app.css" in html
    assert "/static/vendor/htmx.min.js" in html


@pytest.mark.parametrize(
    "asset_path",
    [
        "/static/css/app.css",
        "/static/js/app.js",
        "/static/vendor/htmx.min.js",
        "/static/vendor/flatpickr/flatpickr.min.js",
        "/static/vendor/flatpickr/ru.js",
        "/static/images/hushly-mark.svg",
    ],
)
def test_local_static_assets_are_served_by_create_app(client, asset_path):
    with client.get(asset_path) as resp:
        assert resp.status_code == 200
        assert len(resp.data) > 100


def test_real_flask_wtf_csrf_validates_x_csrftoken_from_base_meta(app, client):
    @app.get("/_test/csrf-form")
    def csrf_form():
        return render_template("auth/login.html")

    @app.post("/_test/csrf-submit")
    def csrf_submit():
        return "accepted", 200

    page_resp = client.get("/_test/csrf-form")
    assert page_resp.status_code == 200
    match = CSRF_META_RE.search(page_resp.get_data(as_text=True))
    assert match is not None
    csrf_token = match.group(1)

    # Без токена реальный CSRFProtect отклоняет POST (400)
    rejected = client.post("/_test/csrf-submit")
    assert rejected.status_code == 400

    # С заголовком X-CSRFToken (как отправляет app.js для HTMX) запрос проходит
    accepted = client.post("/_test/csrf-submit", headers={"X-CSRFToken": csrf_token})
    assert accepted.status_code == 200
    assert accepted.get_data(as_text=True) == "accepted"


def test_htmx_401_409_422_responses_work_with_real_csrf(app, client):
    @app.get("/_test/htmx-page")
    def htmx_page():
        return render_template("groups/detail.html")

    @app.post("/_test/htmx-status/<int:code>")
    def htmx_status(code: int):
        if code == 401:
            resp = make_response("", 401)
            resp.headers["HX-Redirect"] = "/login"
            return resp
        return f'<div class="n-alert n-alert-error">status {code}</div>', code

    page = client.get("/_test/htmx-page").get_data(as_text=True)
    token = CSRF_META_RE.search(page).group(1)
    headers = {"X-CSRFToken": token, "HX-Request": "true"}

    r401 = client.post("/_test/htmx-status/401", headers=headers)
    assert r401.status_code == 401
    assert r401.headers.get("HX-Redirect") == "/login"

    r409 = client.post("/_test/htmx-status/409", headers=headers)
    assert r409.status_code == 409

    r422 = client.post("/_test/htmx-status/422", headers=headers)
    assert r422.status_code == 422

    # Клиентский скрипт app.js настроен на 401/409/422 и безопасный относительный редирект
    js_src = (ROOT_DIR / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'headers["X-CSRFToken"]' in js_src
    assert "status === 409 || status === 422" in js_src
    assert 'redirectUrl.startsWith("/") && !redirectUrl.startsWith("//")' in js_src


def test_s1_b_auth_templates_support_k8_fields_and_422_errors(app):
    with app.test_request_context("/register"):
        reg_html = render_template(
            "auth/register.html",
            form=SimpleNamespace(
                name=_field("Алиса"),
                email=_field("alice@example.com", ["Почта уже зарегистрирована."]),
                password=_field("", ["Минимум 8 символов."]),
            ),
            form_error="Исправьте отмеченные поля.",
        )
    assert 'name="csrf_token"' in reg_html
    assert 'name="name"' in reg_html
    assert 'name="email"' in reg_html
    assert 'name="password"' in reg_html
    assert "Почта уже зарегистрирована." in reg_html
    assert "Исправьте отмеченные поля." in reg_html

    with app.test_request_context("/login"):
        login_html = render_template(
            "auth/login.html",
            form=SimpleNamespace(email=_field("alice@example.com"), password=_field()),
            form_error="Неверная почта или пароль.",
            next_url="/groups",
        )
    assert 'name="csrf_token"' in login_html
    assert 'name="next" value="/groups"' in login_html
    assert "Неверная почта или пароль." in login_html

    with app.test_request_context("/profile"):
        profile_html = render_template(
            "auth/profile.html",
            profile={"display_name": "Алиса", "email": "alice@example.com", "avatar_key": "pine"},
            form=SimpleNamespace(
                name=_field("Алиса", ["Имя слишком длинное."]),
                avatar_key=_field("invalid", ["Недопустимый аватар."]),
            ),
            form_error="Проверьте данные профиля.",
        )
    assert 'name="csrf_token"' in profile_html
    assert 'name="name"' in profile_html
    assert 'name="avatar_key"' in profile_html
    assert "Имя слишком длинное." in profile_html
    assert "Недопустимый аватар." in profile_html
    assert "Проверьте данные профиля." in profile_html


def test_invite_fragment_supports_token_hash_only_active_state(app):
    with app.test_request_context("/groups/empty"):
        html = render_template(
            "groups/_invite.html",
            invite_active=True,
            invite_url="",
            invite_expires_at="20.12.2026, 18:00",
            group_status="OPEN",
        )
    assert "Активно" in html
    assert "Обновить ссылку" in html
    assert "Отозвать" in html
    assert "20.12.2026, 18:00" in html
