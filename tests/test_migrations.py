import pytest
from flask_migrate import upgrade

from app import create_app
from tests.conftest import MIGRATIONS, make_test_config


@pytest.mark.integration
def test_upgrade_on_postgresql(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
