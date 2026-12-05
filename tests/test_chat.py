import uuid

import pytest
from werkzeug.exceptions import BadRequest

from app.routes.chat import MAX_CURSOR, read_cursor
from app.services.chat import MessageValidationError, normalize_body, parse_token

GROUP = "33333333-3333-3333-3333-333333333333"


def test_chat_routes_are_the_agreed_ones(app):
    rules = {
        (rule.rule, rule.endpoint, "".join(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("chat.")
    }
    channel = "/groups/<uuid:group_id>/chats/<any(recipient, santa):channel>"
    assert rules == {
        ("/groups/<uuid:group_id>/chats", "chat.index", "GET"),
        (channel, "chat.index", "GET"),
        (f"{channel}/messages", "chat.messages", "GET"),
        (f"{channel}/messages", "chat.send", "POST"),
    }


@pytest.mark.parametrize("path", ["/chats", "/chats/santa", "/chats/recipient/messages?after=0"])
def test_guest_is_sent_to_login(client, path):
    assert client.get(f"/groups/{GROUP}{path}").status_code == 302
    response = client.get(f"/groups/{GROUP}{path}", headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["HX-Redirect"].startswith("/login")


@pytest.mark.parametrize("path", ["/chats/other", "/chats/other/messages?after=0", "/chats/giver"])
def test_unknown_channel_is_not_found(client, path):
    assert client.get(f"/groups/{GROUP}{path}").status_code == 404


@pytest.mark.parametrize(
    ("query", "cursor"),
    [("after=0", {"after": 0}), ("before=51", {"before": 51}), (f"after={MAX_CURSOR}", {"after": MAX_CURSOR})],
)
def test_cursor_is_read(app, query, cursor):
    with app.test_request_context(f"/?{query}"):
        assert read_cursor() == cursor


@pytest.mark.parametrize(
    "query",
    [
        "",
        "after=1&before=2",
        "after=",
        "after=-1",
        "after=1.5",
        "after=abc",
        "after=%D9%A1",  # арабская цифра: isdigit() ее принимает
        "after=%C2%B2",
        f"after={MAX_CURSOR + 1}",
        f"before={'9' * 40}",
    ],
)
def test_invalid_cursor_is_rejected(app, query):
    with app.test_request_context(f"/?{query}"), pytest.raises(BadRequest):
        read_cursor()


def test_body_is_normalized():
    assert normalize_body("  строка\r\nвторая  \r\n") == "строка\nвторая"


@pytest.mark.parametrize("value", ["", "token", "123"])
def test_invalid_token_is_rejected(value):
    with pytest.raises(MessageValidationError):
        parse_token(value)


def test_token_is_parsed():
    token = uuid.uuid4()
    assert parse_token(str(token)) == token
