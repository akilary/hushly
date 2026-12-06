import os
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
DATABASE_DRIVER = "postgresql+psycopg"
# Остальные параметры libpq (host, hostaddr, port, dbname, service...) могут подменить цель
ALLOWED_URL_PARAMETERS = {"sslmode", "sslrootcert", "connect_timeout", "application_name"}
SECURE_SSL_MODES = {"require", "verify-ca", "verify-full"}
PLACEHOLDER_KEY_PARTS = ("replace", "change-me", "changeme", "your-secret", "example")
DEFAULT_MESSAGE_RETENTION_DAYS = 30
MAX_MESSAGE_RETENTION_DAYS = 3650
REQUIRED = {"SECRET_KEY": "SECRET_KEY", "SQLALCHEMY_DATABASE_URI": "DATABASE_URL"}
# Проверяются при запуске worker: ошибка настройки почты не должна останавливать веб-приложение
MAIL_VARIABLES = (
    "MAIL_TRANSPORT",
    "MAIL_FROM",
    "MAIL_OUTBOX_DIR",
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_SECURITY",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "APP_BASE_URL",
)


class ConfigError(RuntimeError):
    pass


def build_config(test_config: dict | None = None) -> dict:
    # Без слияния с окружением: тесты не должны получить рабочий DATABASE_URL
    config = {"SESSION_COOKIE_HTTPONLY": True, "SESSION_COOKIE_SAMESITE": "Lax"}
    config.update(_from_environment() if test_config is None else test_config)

    for key, variable in REQUIRED.items():
        if not config.get(key):
            raise ConfigError(f"Не задана обязательная настройка: {variable}")

    url = parse_database_url(config["SQLALCHEMY_DATABASE_URI"], "DATABASE_URL")
    if url.get_backend_name() == "postgresql":
        config.setdefault(
            "SQLALCHEMY_ENGINE_OPTIONS",
            {"pool_pre_ping": True, "connect_args": {"connect_timeout": 5}},
        )
    return config


def parse_database_url(value: str, variable: str) -> URL:
    # Исходная ошибка может содержать DSN с паролем
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise ConfigError(f"{variable}: не удалось разобрать URL базы данных") from None
    if url.port is not None and not 0 < url.port <= 65535:
        raise ConfigError(f"{variable}: недопустимый порт")
    return url


def check_postgres_url(value: str, variable: str) -> URL:
    url = parse_database_url(value, variable)
    if url.drivername != DATABASE_DRIVER:
        raise ConfigError(f"{variable} должен начинаться с {DATABASE_DRIVER}://")
    # "@" в адресе означает незакодированный спецсимвол в пароле
    if not url.host or not url.database or any(c in url.host for c in "@ ,"):
        raise ConfigError(f"{variable}: нужны один адрес сервера и имя базы данных")
    if set(url.query) - ALLOWED_URL_PARAMETERS:
        raise ConfigError(f"{variable}: в URL есть неподдерживаемые параметры")
    return url


def _check_working_database(value: str) -> None:
    url = check_postgres_url(value, "DATABASE_URL")
    host = url.host.lower().rstrip(".")
    if not host.endswith((".supabase.co", ".supabase.com")):
        return
    if not host.endswith(".pooler.supabase.com") or url.port != 5432:
        raise ConfigError("DATABASE_URL: для Supabase нужен Session Pooler, порт 5432")
    if url.query.get("sslmode") not in SECURE_SSL_MODES:
        raise ConfigError("DATABASE_URL: для Supabase нужен параметр sslmode=require")


def _check_secret_key(key: str) -> None:
    lowered = key.lower()
    weak = (
        len(key) < 32
        or len(set(key)) < 10
        or key in (key + key)[1:-1]  # один и тот же фрагмент, повторенный несколько раз
        or any(part in lowered for part in PLACEHOLDER_KEY_PARTS)
    )
    if weak:
        raise ConfigError("SECRET_KEY слишком слабый или шаблонный: сгенерируйте новый (см. README)")


def _read_flag(variable: str) -> bool:
    value = os.environ.get(variable, "").strip().lower()
    if value in ("", "0", "false"):
        return False
    if value in ("1", "true"):
        return True
    raise ConfigError(f"{variable}: допустимы true или false")


def _read_retention_days() -> int:
    value = os.environ.get("MESSAGE_RETENTION_DAYS", "").strip()
    if not value:
        return DEFAULT_MESSAGE_RETENTION_DAYS
    if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= MAX_MESSAGE_RETENTION_DAYS:
        raise ConfigError(f"MESSAGE_RETENTION_DAYS: целое число от 1 до {MAX_MESSAGE_RETENTION_DAYS}")
    return int(value)


def _from_environment() -> dict:
    load_dotenv(ENV_FILE)
    secret_key = os.environ.get("SECRET_KEY", "").strip()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    # Пустые значения отклоняет общая проверка обязательных настроек
    if secret_key:
        _check_secret_key(secret_key)
    if database_url:
        _check_working_database(database_url)
    # Включается при развертывании по HTTPS; локально по HTTP cookie иначе не отправится
    secure_cookies = _read_flag("SESSION_COOKIE_SECURE")
    retention_days = _read_retention_days()
    mail = {name: os.environ.get(name, "").strip() for name in MAIL_VARIABLES}
    return mail | {
        "MESSAGE_RETENTION_DAYS": retention_days,
        "SECRET_KEY": secret_key,
        "SQLALCHEMY_DATABASE_URI": database_url,
        "SESSION_COOKIE_SECURE": secure_cookies,
        "REMEMBER_COOKIE_SECURE": secure_cookies,
    }
