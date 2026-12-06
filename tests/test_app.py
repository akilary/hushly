import traceback

import pytest
from flask import render_template_string

from app import config as app_config
from app import create_app
from app.config import ConfigError
from tests.conftest import make_test_config

STRONG_KEY = "k3J9-vQz7LmN2pXr8TfW5bYcD1gHs6Ae"
LOCAL_URL = "postgresql+psycopg://u:p@localhost/db"
POOLER_URL = "postgresql+psycopg://u:p@aws-0-eu.pooler.supabase.com:5432/postgres?sslmode=require"


@pytest.fixture
def environment(monkeypatch):
    monkeypatch.setattr(app_config, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("SECRET_KEY", STRONG_KEY)
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    return monkeypatch


def test_extensions_and_health_blueprint_are_registered(app):
    assert {"sqlalchemy", "migrate", "csrf"} <= set(app.extensions)
    assert app.login_manager is not None
    assert "health.index" in app.view_functions
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"


def test_auth_blueprint_is_registered(app):
    assert {"auth.register", "auth.login", "auth.logout", "auth.profile"} <= set(app.view_functions)
    assert app.login_manager.login_view == "auth.login"


def test_templates_see_anonymous_user_and_csrf_token(app):
    with app.test_request_context():
        page = render_template_string("{{ current_user.is_authenticated }}|{{ csrf_token() }}")
    authenticated, token = page.split("|")
    assert authenticated == "False"
    assert token


def test_post_without_csrf_token_is_rejected(app):
    app.add_url_rule("/probe", "probe", lambda: "ok", methods=["POST"])
    assert app.test_client().post("/probe").status_code == 400


@pytest.mark.parametrize("missing", ["SECRET_KEY", "DATABASE_URL"])
def test_missing_environment_variable_is_named(environment, missing):
    environment.delenv(missing)
    with pytest.raises(ConfigError, match=missing):
        create_app()


def test_configuration_is_read_from_environment(environment):
    app = create_app()
    assert app.config["SQLALCHEMY_DATABASE_URI"] == LOCAL_URL
    assert app.config["SQLALCHEMY_ENGINE_OPTIONS"]["pool_pre_ping"] is True


def test_wrong_driver_is_rejected_without_leaking_url(environment):
    environment.setenv("DATABASE_URL", "postgresql://u:hidden-password@localhost/db")
    with pytest.raises(ConfigError) as error:
        create_app()
    assert "hidden-password" not in str(error.value)


def test_test_config_never_falls_back_to_database_url(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        create_app({"SECRET_KEY": "x"})
    assert create_app(make_test_config("sqlite://")).config["SQLALCHEMY_DATABASE_URI"] == "sqlite://"


@pytest.mark.parametrize(
    "key",
    ["", "   ", "short", "replace-with-random-string", "a" * 64, "abcdefghij" * 4, "please-change-me-0123456789abcdef"],
)
def test_weak_secret_key_is_rejected(environment, key):
    environment.setenv("SECRET_KEY", key)
    with pytest.raises(ConfigError, match="SECRET_KEY"):
        create_app()


@pytest.mark.parametrize(
    "url",
    [
        "hidden-password",
        "postgresql+psycopg://u:hidden-password@localhost:abc/db",
        "postgresql+psycopg://u:hidden-password@localhost:99999/db",
        "postgresql+psycopg://u:hidden-password@localhost",
        "postgresql+psycopg://u:pa@hidden-password@@localhost/db",
        LOCAL_URL.replace(":p@", ":hidden-password@") + "?hostaddr=203.0.113.5",
        POOLER_URL.replace(":p@", ":hidden-password@").replace("5432", "6543"),
        POOLER_URL.replace("?sslmode=require", ""),
        "postgresql+psycopg://u:hidden-password@db.ref.supabase.co:5432/postgres?sslmode=require",
    ],
)
def test_bad_database_url_is_named_without_leaking_it(environment, url):
    environment.setenv("DATABASE_URL", url)
    with pytest.raises(ConfigError, match="DATABASE_URL") as error:
        create_app()
    assert "hidden-password" not in "".join(traceback.format_exception(error.value))


def test_session_pooler_url_is_accepted(environment):
    environment.setenv("DATABASE_URL", POOLER_URL)
    assert create_app().config["SQLALCHEMY_DATABASE_URI"] == POOLER_URL


@pytest.mark.parametrize("value, expected", [(None, False), ("", False), ("false", False), ("true", True), ("1", True)])
def test_secure_cookie_setting(environment, value, expected):
    if value is not None:
        environment.setenv("SESSION_COOKIE_SECURE", value)
    app = create_app()
    assert app.config["SESSION_COOKIE_SECURE"] is expected
    assert app.config["REMEMBER_COOKIE_SECURE"] is expected


def test_unknown_secure_cookie_value_is_rejected(environment):
    environment.setenv("SESSION_COOKIE_SECURE", "yes please")
    with pytest.raises(ConfigError, match="SESSION_COOKIE_SECURE"):
        create_app()


@pytest.mark.parametrize("value, expected", [(None, 30), ("", 30), ("7", 7), ("3650", 3650)])
def test_message_retention_setting(environment, value, expected):
    environment.delenv("MESSAGE_RETENTION_DAYS", raising=False)
    if value is not None:
        environment.setenv("MESSAGE_RETENTION_DAYS", value)
    assert create_app().config["MESSAGE_RETENTION_DAYS"] == expected


@pytest.mark.parametrize("value", ["0", "-1", "3651", "30 дней", "1.5", "٣٠"])
def test_bad_message_retention_is_rejected(environment, value):
    environment.setenv("MESSAGE_RETENTION_DAYS", value)
    with pytest.raises(ConfigError, match="MESSAGE_RETENTION_DAYS"):
        create_app()
