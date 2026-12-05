import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import inspect

from app import create_app
from app.extensions import db
from tests.conftest import MIGRATIONS, make_test_config

S1_TABLES = {"alembic_version", "users", "groups", "memberships", "invitations"}
S2_TABLES = {"exclusions", "assignments", "notifications"}
S3_TABLES = {"wishlist_items", "messages"}


@pytest.mark.integration
def test_upgrade_on_postgresql(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)


@pytest.mark.integration
def test_second_revision_downgrades_and_upgrades_again(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        downgrade(directory=MIGRATIONS, revision="d0b16095c546")
        inspector = inspect(db.engine)
        assert set(inspector.get_table_names()) == S1_TABLES
        assert "failed_inputs_hash" not in {column["name"] for column in inspector.get_columns("groups")}

        upgrade(directory=MIGRATIONS)
        assert set(inspect(db.engine).get_table_names()) == S1_TABLES | S2_TABLES | S3_TABLES


@pytest.mark.integration
def test_wishlist_revision_downgrades_and_upgrades_again(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        downgrade(directory=MIGRATIONS, revision="6415816e0823")
        assert set(inspect(db.engine).get_table_names()) == S1_TABLES | S2_TABLES

        upgrade(directory=MIGRATIONS)
        inspector = inspect(db.engine)
        assert set(inspector.get_table_names()) == S1_TABLES | S2_TABLES | S3_TABLES
        [index] = inspector.get_indexes("wishlist_items")
        assert index["name"] == "ix_wishlist_items_membership_id"


@pytest.mark.integration
def test_messages_revision_downgrades_and_upgrades_again(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        downgrade(directory=MIGRATIONS, revision="565ecd547379")
        assert set(inspect(db.engine).get_table_names()) == S1_TABLES | S2_TABLES | {"wishlist_items"}

        upgrade(directory=MIGRATIONS)
        assert set(inspect(db.engine).get_table_names()) == S1_TABLES | S2_TABLES | S3_TABLES
