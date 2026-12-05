from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, Response, flash, make_response, render_template, render_template_string
from flask.testing import FlaskClient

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
    """Создаёт тестовый объект поля формы с данными и ошибками"""
    return SimpleNamespace(data=data, errors=errors or [])


def test_base_html_in_create_app(app: Flask, client: FlaskClient) -> None:
    """Проверяет рендер base.html, flash, CSRF и статики внутри create_app"""

    @app.get("/_test/k5-base")
    def k5_base() -> str:
        """Рендерит тестовую страницу на базе base.html"""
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

    assert "<title>Проверка K5 — Hushly</title>" in html
    assert "<h1>Интеграция K5</h1>" in html
    assert "data-k5-extra-script" in html
    assert "Проверка flash-сообщения" in html

    match = CSRF_META_RE.search(html)
    assert match is not None and len(match.group(1)) > 20
    assert 'href="/login"' in html
    assert 'href="/register"' in html

    assert "/static/css/app.css" in html
    assert "/static/vendor/htmx.min.js" in html
    assert "/static/vendor/flatpickr/flatpickr.min.js" in html
    assert "/static/js/app.js" in html
    for forbidden in ("https://cdn", "http://cdn", "unpkg.com", "jsdelivr.net", "fonts.googleapis.com"):
        assert forbidden not in html


@pytest.mark.parametrize("template_name", ALL_TEMPLATES)
def test_templates_render_in_create_app(app: Flask, template_name: str) -> None:
    """Проверяет рендер каждого шаблона MVP внутри create_app"""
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
def test_static_assets_served(client: FlaskClient, asset_path: str) -> None:
    """Проверяет раздачу локальных статических ресурсов приложением"""
    with client.get(asset_path) as resp:
        assert resp.status_code == 200
        assert len(resp.data) > 100


def test_csrf_header_from_base_meta(app: Flask, client: FlaskClient) -> None:
    """Проверяет валидацию токена из мета-тега base.html через X-CSRFToken"""

    @app.get("/_test/csrf-form")
    def csrf_form() -> str:
        """Отдаёт форму с мета-тегом CSRF"""
        return render_template("auth/login.html")

    @app.post("/_test/csrf-submit")
    def csrf_submit() -> tuple[str, int]:
        """Принимает защищённый CSRF POST-запрос"""
        return "accepted", 200

    page_resp = client.get("/_test/csrf-form")
    assert page_resp.status_code == 200
    token = CSRF_META_RE.search(page_resp.get_data(as_text=True)).group(1)

    assert client.post("/_test/csrf-submit").status_code == 400

    accepted = client.post("/_test/csrf-submit", headers={"X-CSRFToken": token})
    assert accepted.status_code == 200
    assert accepted.get_data(as_text=True) == "accepted"


def test_htmx_error_statuses_with_csrf(app: Flask, client: FlaskClient) -> None:
    """Проверяет HTMX-статусы 401, 409 и 422 при валидном CSRF"""

    @app.get("/_test/htmx-page")
    def htmx_page() -> str:
        """Отдаёт страницу для получения CSRF-токена"""
        return render_template("groups/detail.html")

    @app.post("/_test/htmx-status/<int:code>")
    def htmx_status(code: int) -> Response | tuple[str, int]:
        """Возвращает запрошенный код ошибки в формате HTMX"""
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
    assert client.post("/_test/htmx-status/409", headers=headers).status_code == 409
    assert client.post("/_test/htmx-status/422", headers=headers).status_code == 422

    js_src = (ROOT_DIR / "app" / "static" / "js" / "app.js").read_text(encoding="utf-8")
    assert 'headers["X-CSRFToken"]' in js_src
    assert "status === 409 || status === 422" in js_src
    assert 'redirectUrl.startsWith("/") && !redirectUrl.startsWith("//")' in js_src


def test_auth_templates_k8_errors(app: Flask) -> None:
    """Проверяет отображение полей и ошибок 422 в шаблонах авторизации K8"""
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


def test_invite_fragment_active_without_raw_url(app: Flask) -> None:
    """Проверяет рендер активного приглашения без сырого токена из БД"""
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


def test_exclusions_fragment_k13_contract(app: Flask) -> None:
    """Проверяет рендер фрагмента исключений _exclusions.html по контракту K13"""
    gid = "11111111-1111-1111-1111-111111111111"
    ex_id = "22222222-2222-2222-2222-222222222222"
    members = [
        {"id": "aaaa", "display_name": "Алиса"},
        {"id": "bbbb", "display_name": "Борис"},
    ]
    exclusions = [{"id": ex_id, "member_a_name": "Алиса", "member_b_name": "Борис"}]

    with app.test_request_context(f"/groups/{gid}/exclusions"):
        editable_html = render_template(
            "groups/_exclusions.html",
            group={"id": gid},
            can_edit=True,
            members=members,
            exclusions=exclusions,
            error="Нельзя выбрать одного участника дважды.",
        )
    assert 'id="exclusions-fragment"' in editable_html
    assert f'action="/groups/{gid}/exclusions"' in editable_html
    assert f'hx-post="/groups/{gid}/exclusions"' in editable_html
    assert 'name="member_a"' in editable_html
    assert 'name="member_b"' in editable_html
    assert f'action="/groups/{gid}/exclusions/{ex_id}/delete"' in editable_html
    assert f'hx-post="/groups/{gid}/exclusions/{ex_id}/delete"' in editable_html
    assert 'name="csrf_token"' in editable_html
    assert "Алиса ↔ Борис" in editable_html
    assert "Нельзя выбрать одного участника дважды." in editable_html

    with app.test_request_context(f"/groups/{gid}/exclusions"):
        readonly_html = render_template(
            "groups/_exclusions.html",
            group={"id": gid},
            can_edit=False,
            members=members,
            exclusions=exclusions,
            error=None,
        )
    assert "Алиса ↔ Борис" in readonly_html
    assert 'name="member_a"' not in readonly_html
    assert "/delete" not in readonly_html


def test_recipient_template_k13_links_from_group_id(app: Flask) -> None:
    """Проверяет построение ссылок получателя из group.id и неактивность будущих разделов"""
    gid = "33333333-3333-3333-3333-333333333333"
    group = {"id": gid, "name": "Отдел", "budget": "5 000"}

    with app.test_request_context(f"/groups/{gid}/recipient"):
        assigned_html = render_template(
            "draw/recipient.html",
            group=group,
            recipient={"display_name": "Борис", "avatar_key": "pine"},
            wishlist={"preferences": "Кофе", "unwanted_gifts": "", "items": []},
            budget="5 000",
        )
    assert f'href="/groups/{gid}"' in assigned_html
    assert f'href="/groups/{gid}/recipient"' in assigned_html
    assert f'href="/groups/{gid}/chats"' not in assigned_html
    assert f'action="/groups/{gid}/gift/purchased"' not in assigned_html
    assert f'action="/groups/{gid}/reveal"' not in assigned_html
    assert "/groups/empty" not in assigned_html
    assert 'href="/chat"' not in assigned_html

    with app.test_request_context(f"/groups/{gid}/recipient"):
        empty_html = render_template(
            "draw/recipient.html",
            group=group,
            recipient=None,
            wishlist={},
            budget="5 000",
        )
    assert f'href="/groups/{gid}"' in empty_html
    assert f'href="/groups/{gid}/wishlist"' not in empty_html
    assert "/groups/empty" not in empty_html

    with app.test_request_context(f"/groups/{gid}/recipient"):
        enabled_html = render_template(
            "draw/recipient.html",
            group=group,
            recipient={"display_name": "Борис", "avatar_key": "pine"},
            wishlist={"preferences": "Кофе", "unwanted_gifts": "", "items": []},
            budget="5 000",
            chat_action=f"/groups/{gid}/chats",
            purchased_action=f"/groups/{gid}/gift/purchased",
            reveal_action=f"/groups/{gid}/reveal",
            can_reveal=True,
        )
    assert f'href="/groups/{gid}/chats"' in enabled_html
    assert f'action="/groups/{gid}/gift/purchased"' in enabled_html
    assert f'action="/groups/{gid}/reveal"' in enabled_html


def test_wishlist_template_crud_forms_422_and_completed_state(app: Flask) -> None:
    """Проверяет CRUD-формы, ошибки 422 и режим чтения в шаблоне вишлиста"""
    gid = "44444444-4444-4444-4444-444444444444"
    item1_id = "55555555-5555-5555-5555-555555555555"
    item2_id = "66666666-6666-6666-6666-666666666666"
    items = [
        {"id": item1_id, "title": "Термокружка", "description": "Чёрная", "product_url": "https://example.test/mug"},
        {"id": item2_id, "title": "Книга", "description": None, "product_url": None},
    ]

    with app.test_request_context(f"/groups/{gid}/wishlist"):
        err_html = render_template(
            "wishlist/index.html",
            group={"id": gid, "name": "Команда", "budget": "10 000", "status": "OPEN"},
            wishlist_items=items,
            preferences="Размер M",
            unwanted_gifts="Без орехов",
            preferences_form=SimpleNamespace(
                preferences=_field("А" * 501, ["Максимум 500 символов."]),
                unwanted_gifts=_field("Без орехов"),
            ),
            preferences_error="Проверьте ограничения.",
            item_form=SimpleNamespace(
                title=_field("", ["Введите название подарка."]),
                description=_field("Тест"),
                product_url=_field("ftp://bad", ["Допустимы только http:// и https://."]),
            ),
            item_error="Проверьте новую позицию.",
            editing_item_id=item1_id,
            edit_form=SimpleNamespace(
                title=_field("Кружка"),
                description=_field("Матовая"),
                product_url=_field("javascript:alert(1)", ["Недопустимый протокол ссылки."]),
            ),
            edit_error="Исправьте данные позиции.",
        )

    assert f'href="/groups/{gid}"' in err_html
    assert f'action="/groups/{gid}/wishlist/preferences"' in err_html
    assert f'action="/groups/{gid}/wishlist/items"' in err_html
    assert f'action="/groups/{gid}/wishlist/items/{item1_id}/edit"' in err_html
    assert f'action="/groups/{gid}/wishlist/items/{item1_id}/delete"' in err_html
    assert f'action="/groups/{gid}/wishlist/items/{item2_id}/edit"' in err_html
    assert "Проверьте ограничения." in err_html
    assert "Максимум 500 символов." in err_html
    assert "Проверьте новую позицию." in err_html
    assert "Допустимы только http:// и https://." in err_html
    assert "Исправьте данные позиции." in err_html
    assert "Недопустимый протокол ссылки." in err_html
    assert err_html.count("<details open>") == 1

    with app.test_request_context(f"/groups/{gid}/wishlist"):
        closed_html = render_template(
            "wishlist/index.html",
            group={"id": gid, "name": "Команда", "budget": "10 000", "status": "COMPLETED"},
            wishlist_items=items,
            preferences="Размер M",
            unwanted_gifts="",
        )
    assert "доступен только для чтения" in closed_html
    assert "Редактировать позицию" not in closed_html
    assert "/delete" not in closed_html
