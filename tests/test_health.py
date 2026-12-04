import pytest
from sqlalchemy import text

from app import create_app
from app.extensions import db
from tests.conftest import make_test_config


def test_health_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_health_unavailable_hides_connection_details(caplog):
    # Порт 1 на локальной машине никто не слушает
    url = "postgresql+psycopg://probe_user:hidden-password@127.0.0.1:1/probe_db"
    response = create_app(make_test_config(url)).test_client().get("/health")
    assert response.status_code == 503
    assert response.get_json() == {"status": "unavailable"}
    for secret in ("hidden-password", "probe_user", "probe_db"):
        assert secret not in caplog.text


def test_health_does_not_accept_post(client):
    assert client.post("/health").status_code in (400, 405)


@pytest.mark.integration
def test_health_with_postgresql(test_database_url):
    app = create_app(make_test_config(test_database_url))
    assert app.test_client().get("/health").status_code == 200
    with app.app_context():
        assert db.engine.dialect.name == "postgresql"
        assert db.session.execute(text("SELECT 1")).scalar_one() == 1
