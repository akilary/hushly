import pytest

GROUP = "33333333-3333-3333-3333-333333333333"
POSTS = ["/gift/purchased", "/gift/received", "/reveal"]


def test_progress_routes_are_the_agreed_ones(app):
    rules = {
        (rule.rule, rule.endpoint, "".join(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("progress.")
    }
    group = "/groups/<uuid:group_id>"
    assert rules == {
        (f"{group}/progress", "progress.index", "GET"),
        (f"{group}/gift/purchased", "progress.purchased", "POST"),
        (f"{group}/gift/received", "progress.received", "POST"),
        (f"{group}/reveal", "progress.reveal", "POST"),
    }


def test_guest_is_sent_to_login(client):
    path = f"/groups/{GROUP}/progress"
    assert client.get(path).status_code == 302
    response = client.get(path, headers={"HX-Request": "true"})
    assert response.status_code == 401
    assert response.headers["HX-Redirect"].startswith("/login")


@pytest.mark.parametrize("path", POSTS)
def test_changes_require_csrf_token(client, path):
    assert client.post(f"/groups/{GROUP}{path}", data={"desired_state": "true"}).status_code == 400


@pytest.mark.parametrize("path", POSTS)
def test_get_does_not_change_state(client, path):
    assert client.get(f"/groups/{GROUP}{path}").status_code == 405
