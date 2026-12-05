import smtplib
from email import message_from_bytes, policy

import pytest

from app.config import ConfigError
from app.services.mail import build_sender
from app.services.notifications import compose

ID = "33333333-3333-3333-3333-333333333333"
LETTER = {"to": "user@example.test", "subject": "Hushly: новое сообщение", "text": "Текст", "path": "/groups/1"}
SMTP = {"MAIL_TRANSPORT": "smtp", "MAIL_FROM": "hushly@example.test", "SMTP_HOST": "mail.example.test"}


def test_notification_routes_are_the_agreed_ones(app):
    rules = {
        (rule.rule, rule.endpoint, "".join(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("notifications.")
    }
    assert rules == {
        ("/notifications", "notifications.index", "GET"),
        ("/notifications/<uuid:notification_id>/read", "notifications.read", "POST"),
        ("/notifications/read-all", "notifications.read_all", "POST"),
    }


def test_guest_is_sent_to_login(client):
    assert client.get("/notifications").status_code == 302
    response = client.get("/notifications", headers={"HX-Request": "true"})
    assert response.status_code == 401


@pytest.mark.parametrize("path", [f"/notifications/{ID}/read", "/notifications/read-all"])
def test_changes_require_csrf_token(client, path):
    assert client.post(path).status_code == 400


def test_mail_is_disabled_by_default():
    assert build_sender({}) is None
    assert build_sender({"MAIL_TRANSPORT": ""}) is None


@pytest.mark.parametrize(
    "config",
    [
        {"MAIL_TRANSPORT": "carrier-pigeon", "MAIL_FROM": "a@example.test"},
        {"MAIL_TRANSPORT": "file", "MAIL_FROM": "a@example.test"},
        {"MAIL_TRANSPORT": "file", "MAIL_OUTBOX_DIR": "unused"},
        SMTP | {"SMTP_HOST": ""},
        SMTP | {"SMTP_PORT": "abc"},
        SMTP | {"SMTP_SECURITY": "plain"},
        SMTP | {"SMTP_SECURITY": "none"},
        SMTP | {"SMTP_HOST": "localhost", "SMTP_SECURITY": "none", "SMTP_USERNAME": "user"},
        SMTP | {"APP_BASE_URL": "javascript:alert(1)"},
    ],
)
def test_incomplete_or_unsafe_mail_settings_are_rejected(config):
    with pytest.raises(ConfigError):
        build_sender(config)


def test_file_transport_writes_a_readable_letter(tmp_path):
    send = build_sender({"MAIL_TRANSPORT": "file", "MAIL_FROM": "a@example.test", "MAIL_OUTBOX_DIR": str(tmp_path)})

    send(compose(LETTER, "a@example.test", "http://127.0.0.1:5000/"))

    [path] = tmp_path.glob("*.eml")
    saved = message_from_bytes(path.read_bytes(), policy=policy.default)
    assert saved["To"] == "user@example.test" and saved["Subject"] == LETTER["subject"]
    assert saved.get_content().split() == ["Текст", "http://127.0.0.1:5000/groups/1"]


def test_letter_without_base_url_has_no_link():
    assert compose(LETTER, "a@example.test", "").get_content().strip() == "Текст"


class FakeSMTP:
    calls: list = []

    def __init__(self, host, port, timeout):
        self.calls.append(("connect", host, port, timeout))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.calls.append(("quit",))

    def starttls(self, context):
        self.calls.append(("starttls", context.check_hostname))

    def login(self, username, password):
        self.calls.append(("login", username))

    def send_message(self, message):
        self.calls.append(("send", message["To"]))


def test_smtp_transport_encrypts_before_login(monkeypatch):
    FakeSMTP.calls = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    send = build_sender(SMTP | {"SMTP_USERNAME": "user", "SMTP_PASSWORD": "secret"})

    send(compose(LETTER, "a@example.test", ""))

    assert FakeSMTP.calls == [
        ("connect", "mail.example.test", 587, 10),
        ("starttls", True),
        ("login", "user"),
        ("send", "user@example.test"),
        ("quit",),
    ]
