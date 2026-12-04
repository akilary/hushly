import pytest
from flask_migrate import upgrade

from app import create_app
from app.config import ENV_FILE
from tests.conftest import make_test_config


@pytest.mark.integration
def test_upgrade_on_postgresql(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=str(ENV_FILE.parent / "migrations"))
