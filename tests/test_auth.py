import re

import pytest
from sqlalchemy import event

from app.extensions import db, login_manager
from app.models import User
from app.routes.auth import LOGIN_ERROR_TEXT, register_auth

CSRF_META_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


@pytest.fixture
def auth_app(app, monkeypatch):
    # Восстанавливаем глобальное состояние login_manager, чтобы не ломать порядок тестов S0-A
    monkeypatch.setattr(login_manager, "login_view", None)
    monkeypatch.setattr(login_manager, "unauthorized_callback", None)
    register_auth(app)
    with app.app_context():
        event.listen(db.engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        db.create_all()
    yield app


@pytest.fixture
def auth_client(auth_app):
    return auth_app.test_client()


def _csrf_token(client, path: str = "/login") -> str:
    resp = client.get(path)
    assert resp.status_code == 200
    match = CSRF_META_RE.search(resp.get_data(as_text=True))
    assert match is not None
    return match.group(1)


def _register(client, *, name: str, email: str, password: str):
    token = _csrf_token(client, "/register")
    return client.post(
        "/register",
        data={"csrf_token": token, "name": name, "email": email, "password": password},
    )


def _login(client, *, email: str, password: str, next_url: str | None = None):
    token = _csrf_token(client, "/login")
    data = {"csrf_token": token, "email": email, "password": password}
    if next_url is not None:
        data["next"] = next_url
    return client.post("/login", data=data)


def test_register_hashes_password_normalizes_email_and_logs_in(auth_app, auth_client):
    resp = _register(
        auth_client,
        name="  Алиса  ",
        email="  Alice@Example.TEST ",
        password="StrongPassword1!",
    )
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/profile")

    with auth_app.app_context():
        user = db.session.execute(db.select(User).where(User.email == "alice@example.test")).scalar_one()
        assert user.display_name == "Алиса"
        assert user.password_hash != "StrongPassword1!"
        assert "StrongPassword1!" not in user.password_hash

    profile_page = auth_client.get("/profile")
    assert profile_page.status_code == 200
    html = profile_page.get_data(as_text=True)
    assert "Алиса" in html
    assert "alice@example.test" in html


def test_two_independent_accounts_and_duplicate_email_422(auth_app):
    client_a = auth_app.test_client()
    client_b = auth_app.test_client()

    assert _register(client_a, name="Анна", email="anna@example.test", password="Password123!").status_code == 302
    assert _register(client_b, name="Борис", email="boris@example.test", password="Password456!").status_code == 302

    assert "Анна" in client_a.get("/profile").get_data(as_text=True)
    assert "Борис" in client_b.get("/profile").get_data(as_text=True)

    # Повторная регистрация тем же email в другом регистре даёт 422 и чистый rollback
    client_c = auth_app.test_client()
    dup = _register(client_c, name="Дубль", email="ANNA@example.test", password="Password789!")
    assert dup.status_code == 422
    assert "уже зарегистрирована" in dup.get_data(as_text=True)

    with auth_app.app_context():
        assert db.session.execute(db.select(User)).scalars().all().__len__() == 2


@pytest.mark.parametrize(
    "name, email, password",
    [
        ("", "valid@example.test", "Password123!"),
        ("А" * 81, "valid@example.test", "Password123!"),
        ("Алиса", "", "Password123!"),
        ("Алиса", "not-an-email", "Password123!"),
        ("Алиса", "valid@example.test", "short7"),
    ],
)
def test_register_validation_returns_422(auth_client, name, email, password):
    resp = _register(auth_client, name=name, email=email, password=password)
    assert resp.status_code == 422


def test_login_success_and_uniform_422_on_wrong_credentials(auth_app, auth_client):
    assert _register(auth_client, name="Алиса", email="alice@example.test", password="Password123!").status_code == 302
    logout_token = _csrf_token(auth_client, "/profile")
    assert auth_client.post("/logout", data={"csrf_token": logout_token}).status_code == 302

    wrong_pass = _login(auth_client, email="alice@example.test", password="WrongPassword!")
    missing_user = _login(auth_client, email="nobody@example.test", password="WrongPassword!")
    assert wrong_pass.status_code == 422
    assert missing_user.status_code == 422
    assert LOGIN_ERROR_TEXT in wrong_pass.get_data(as_text=True)
    assert LOGIN_ERROR_TEXT in missing_user.get_data(as_text=True)

    ok = _login(auth_client, email="  ALICE@example.test ", password="Password123!")
    assert ok.status_code == 302
    assert ok.headers["Location"].endswith("/profile")


@pytest.mark.parametrize(
    "bad_next",
    [
        "https://evil.example/phish",
        "http://evil.example",
        "//evil.example/path",
        "///evil.example",
        "/\\evil.example",
        "javascript:alert(1)",
        "/profile\r\nSet-Cookie: x=1",
    ],
)
def test_login_rejects_external_next_url(auth_app, bad_next):
    client = auth_app.test_client()
    assert _register(client, name="Алиса", email="alice@example.test", password="Password123!").status_code == 302
    token = _csrf_token(client, "/profile")
    client.post("/logout", data={"csrf_token": token})

    login_get = client.get("/login", query_string={"next": bad_next})
    assert login_get.status_code == 200
    assert 'name="next"' not in login_get.get_data(as_text=True)

    resp = _login(client, email="alice@example.test", password="Password123!", next_url=bad_next)
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/profile")


def test_login_accepts_safe_local_next_url(auth_app):
    client = auth_app.test_client()
    assert _register(client, name="Алиса", email="alice@example.test", password="Password123!").status_code == 302
    token = _csrf_token(client, "/profile")
    client.post("/logout", data={"csrf_token": token})

    resp = _login(client, email="alice@example.test", password="Password123!", next_url="/profile?saved=1")
    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/profile?saved=1")


def test_profile_updates_name_and_avatar_and_rejects_invalid_values(auth_app, auth_client):
    assert _register(auth_client, name="Алиса", email="alice@example.test", password="Password123!").status_code == 302

    token = _csrf_token(auth_client, "/profile")
    bad_avatar = auth_client.post(
        "/profile",
        data={"csrf_token": token, "name": "Алиса", "avatar_key": "unknown-key"},
    )
    assert bad_avatar.status_code == 422
    assert "Выберите аватар" in bad_avatar.get_data(as_text=True)

    bad_name = auth_client.post(
        "/profile",
        data={"csrf_token": token, "name": "   ", "avatar_key": "pine"},
    )
    assert bad_name.status_code == 422

    updated = auth_client.post(
        "/profile",
        data={"csrf_token": token, "name": "Алиса К.", "avatar_key": "snowflake"},
    )
    assert updated.status_code == 302

    with auth_app.app_context():
        user = db.session.execute(db.select(User).where(User.email == "alice@example.test")).scalar_one()
        assert user.display_name == "Алиса К."
        assert user.avatar_key == "snowflake"


def test_csrf_is_enforced_on_auth_post_routes(auth_client):
    assert auth_client.post("/register", data={"name": "A", "email": "a@b.test", "password": "Password123!"}).status_code == 400
    assert auth_client.post("/login", data={"email": "a@b.test", "password": "Password123!"}).status_code == 400
    assert auth_client.post("/logout").status_code == 400
    assert auth_client.post("/profile", data={"name": "A"}).status_code == 400
    assert auth_client.get("/logout").status_code == 405


def test_unauthenticated_access_browser_and_htmx(auth_client):
    browser_resp = auth_client.get("/profile")
    assert browser_resp.status_code == 302
    assert "/login" in browser_resp.headers["Location"]

    htmx_resp = auth_client.get("/profile", headers={"HX-Request": "true"})
    assert htmx_resp.status_code == 401
    assert "/login" in htmx_resp.headers["HX-Redirect"]


def test_logout_clears_session(auth_client):
    assert _register(auth_client, name="Алиса", email="alice@example.test", password="Password123!").status_code == 302
    assert auth_client.get("/profile").status_code == 200

    token = _csrf_token(auth_client, "/profile")
    out = auth_client.post("/logout", data={"csrf_token": token})
    assert out.status_code == 302
    assert out.headers["Location"].endswith("/login")

    assert auth_client.get("/profile").status_code == 302
