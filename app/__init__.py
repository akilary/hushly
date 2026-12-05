from flask import Flask

# Импорт регистрирует таблицы для Flask-Migrate и user_loader
from app import models  # noqa: F401
from app.config import build_config
from app.extensions import csrf, db, login_manager, migrate
from app.routes import register_blueprints


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(build_config(test_config))

    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    csrf.init_app(app)
    register_blueprints(app)

    return app
