def test_account_deletion_is_a_post_route(app):
    rules = {
        (rule.rule, "".join(sorted(rule.methods - {"HEAD", "OPTIONS"})))
        for rule in app.url_map.iter_rules()
        if rule.endpoint == "auth.delete_account"
    }
    assert rules == {("/profile/delete", "POST")}


def test_deletion_requires_csrf_token(client):
    assert client.post("/profile/delete", data={"password": "x"}).status_code == 400
