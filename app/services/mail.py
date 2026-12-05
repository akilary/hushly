import smtplib
import ssl
import uuid
from collections.abc import Callable, Mapping
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit

from app.config import ConfigError

SECURITY_MODES = ("starttls", "ssl", "none")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
TIMEOUT_SECONDS = 10

Sender = Callable[[EmailMessage], None]


def file_sender(directory: str) -> Sender:
    outbox = Path(directory)
    outbox.mkdir(parents=True, exist_ok=True)

    def send(message: EmailMessage) -> None:
        (outbox / f"{uuid.uuid4().hex}.eml").write_bytes(bytes(message))

    return send


def smtp_sender(config: Mapping) -> Sender:
    host = config.get("SMTP_HOST", "")
    security = config.get("SMTP_SECURITY") or "starttls"
    username, password = config.get("SMTP_USERNAME", ""), config.get("SMTP_PASSWORD", "")
    if not host:
        raise ConfigError("Не задана обязательная настройка: SMTP_HOST")
    if security not in SECURITY_MODES:
        raise ConfigError(f"SMTP_SECURITY: допустимы {', '.join(SECURITY_MODES)}")
    # Без шифрования письма и пароль допустимы только до локального тестового сервера
    if security == "none" and (username or host not in LOCAL_HOSTS):
        raise ConfigError("SMTP_SECURITY=none разрешен только для локального сервера без пароля")
    default_port = {"starttls": 587, "ssl": 465, "none": 25}[security]
    try:
        port = int(config.get("SMTP_PORT") or default_port)
    except ValueError:
        raise ConfigError("SMTP_PORT: нужно число") from None

    def send(message: EmailMessage) -> None:
        if security == "ssl":
            client = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context())
        else:
            client = smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS)
        with client:
            if security == "starttls":
                client.starttls(context=ssl.create_default_context())
            if username:
                client.login(username, password)
            client.send_message(message)

    return send


def build_sender(config: Mapping) -> Sender | None:
    """Возвращает функцию отправки или None, если почта не настроена"""
    transport = config.get("MAIL_TRANSPORT", "")
    if not transport:
        return None
    base_url = config.get("APP_BASE_URL", "")
    if base_url and urlsplit(base_url).scheme not in ("http", "https"):
        raise ConfigError("APP_BASE_URL должен начинаться с http:// или https://")
    if not config.get("MAIL_FROM"):
        raise ConfigError("Не задана обязательная настройка: MAIL_FROM")
    if transport == "file":
        if not config.get("MAIL_OUTBOX_DIR"):
            raise ConfigError("Не задана обязательная настройка: MAIL_OUTBOX_DIR")
        return file_sender(config["MAIL_OUTBOX_DIR"])
    if transport == "smtp":
        return smtp_sender(config)
    raise ConfigError("MAIL_TRANSPORT: допустимы file, smtp или пустое значение")
