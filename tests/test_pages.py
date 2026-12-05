import re

import pytest
from werkzeug.exceptions import MethodNotAllowed, NotFound


def test_landing_is_public_and_needs_no_database(client):
    response = client.get("/")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Как проходит обмен" in page
    assert 'href="/register"' in page and 'href="/login"' in page


def test_every_landing_link_leads_to_an_existing_page(app, client):
    page = client.get("/").get_data(as_text=True)
    links = set(re.findall(r'(?:href|src)="([^"]+)"', page))
    adapter = app.url_map.bind("localhost")
    anchors = {link[1:] for link in links if link.startswith("#")}

    assert anchors <= set(re.findall(r'id="([^"]+)"', page))
    for link in links - {f"#{anchor}" for anchor in anchors}:
        try:
            adapter.match(link.split("?")[0])
        except (NotFound, MethodNotAllowed):
            pytest.fail(f"ссылка ведет в никуда: {link}")


def test_other_pages_link_back_to_the_landing(client):
    assert 'href="/"' in client.get("/login").get_data(as_text=True)
