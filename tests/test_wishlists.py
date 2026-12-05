import pytest

from app.services.wishlists import (
    ITEM_LIMITS,
    PREFERENCE_LIMITS,
    WishlistValidationError,
    clean_item,
    clean_preferences,
    is_web_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://example.com/path?q=1&r=%20#part",
        "HTTPS://Example.COM/Item",
        "http://localhost:8000/x",
        "http://127.0.0.1/x",
        "http://[::1]:8080/x",
        "https://пример.рф/товар",
        "https://shop.example.kz/search?q=чай",
        "https://255.255.255.255/",
        "http://127.0.0.1./x",
        "http://user:secret@192.168.0.1:8080/x",
        "https://[::ffff:1.2.3.4]/",
        "https://[2001:db8::1]:443/x",
        "https://1.example/",
        "https://shop24.kz/",
        "https://example.com./",
        "https://my_shop.example.com/",
        "https://xn--e1afmkfd.xn--p1ai/",
        "https://ПРИМЕР.РФ/",
        "https://straße.de/",
        "https://\u05d0\u05d1.example/",
        "https://example\u3002com/",
    ],
)
def test_web_url_is_accepted(url):
    assert is_web_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JavaScript:alert(1)",
        "javascript://example.com/%0Aalert(1)",
        "java\tscript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "ftp://example.com/file",
        "mailto:user@example.com",
        "example.com",
        "//example.com",
        "/local/path",
        "http:example.com",
        "http://",
        "http:///path",
        "http://:80",
        "http://user@",
        "http://exa mple.com",
        "http://example.com/a b",
        "http://example.com/a\nb",
        "http://example.com/a b",
        "http://example.com/‮txt",
        "http://example.com\\@other.example",
        "http://<script>",
        'http://"quoted"',
        "http://[broken",
        "http://example.com:abc",
        "http://example.com:70000",
        "http://example.com:0",
        "\x01http://example.com",
        "https://999.999.999.999/",
        "https://256.1.1.1/",
        "https://1.2.3.4.5/",
        "https://09.1.1.1/",
        "https://2130706433/",
        "https://127.1/",
        "https://0x7f.0.0.1/",
        "https://example.123/",
        "https://foo.0x1f/",
        "https://９９９.９９９.９９９.９９９/",
        "https://[v1.abc]/",
        "https://[1.2.3.4]/",
        "https://[::g]/",
        "https://a[::1]/",
        "https://[::1]a/",
        "https://xn--/",
        "https://xn--a.com/",
        "https://./",
        "https://\u3164/",
        "https://\u05d0a.example/",
        "https://\u00ad/",
        "https://xn--abc-.com/",
        "https://a\u200db.com/",
        "https://\u2460.\u2461/",
        "https://☃.net/",
    ],
)
def test_unsafe_or_broken_url_is_rejected(url):
    assert not is_web_url(url)


def item_errors(**values) -> dict:
    with pytest.raises(WishlistValidationError) as error:
        clean_item(**({"title": "Книга", "description": "", "product_url": ""} | values))
    return error.value.errors


def test_item_values_are_normalized():
    values = clean_item("  Книга \r\n", "\r\n первая\r\nвторая  ", " https://example.com/book \r\n")
    assert values == {"title": "Книга", "description": "первая\nвторая", "product_url": "https://example.com/book"}


def test_empty_optional_values_become_none():
    assert clean_item("Книга", "  \r\n ", "") == {"title": "Книга", "description": None, "product_url": None}
    assert clean_preferences("", " \t ") == {"preferences": None, "unwanted_gifts": None}


@pytest.mark.parametrize("title", ["", "   ", "\r\n\t"])
def test_title_is_required(title):
    assert set(item_errors(title=title)) == {"title"}


def url_of_length(length: int) -> str:
    prefix = "https://example.com/"
    return prefix + "a" * (length - len(prefix))


@pytest.mark.parametrize("name", list(ITEM_LIMITS))
def test_item_length_limits(name):
    make = url_of_length if name == "product_url" else "я".__mul__
    values = {"title": "Книга", "description": "", "product_url": ""}

    assert clean_item(**(values | {name: make(ITEM_LIMITS[name])}))[name] == make(ITEM_LIMITS[name])
    assert set(item_errors(**{name: make(ITEM_LIMITS[name] + 1)})) == {name}


@pytest.mark.parametrize("name", list(PREFERENCE_LIMITS))
def test_preference_length_limits(name):
    values = {"preferences": "", "unwanted_gifts": ""}
    limit = PREFERENCE_LIMITS[name]

    assert clean_preferences(**(values | {name: "я" * limit}))[name] == "я" * limit
    with pytest.raises(WishlistValidationError) as error:
        clean_preferences(**(values | {name: "я" * (limit + 1)}))
    assert set(error.value.errors) == {name}


def test_crlf_counts_as_one_character_and_outer_spaces_are_not_counted():
    text = "я\r\n" * 199 + "яя"
    assert len(clean_item("Книга", f"  {text}  ", "")["description"]) == 400


def test_length_is_counted_in_code_points():
    assert clean_item("🎁" * 120, "", "")["title"] == "🎁" * 120
    assert set(item_errors(title="🎁" * 121)) == {"title"}


@pytest.mark.parametrize("name", ["title", "description", "product_url"])
def test_nul_character_is_rejected(name):
    assert set(item_errors(**{name: "https://example.com/\x00x"})) == {name}


def test_all_item_errors_are_reported_together():
    errors = item_errors(title="", description="я" * 401, product_url="javascript:alert(1)")
    assert set(errors) == {"title", "description", "product_url"}
    assert all(isinstance(messages, list) and messages for messages in errors.values())
