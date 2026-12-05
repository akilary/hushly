from flask import Flask

from app.routes import auth, health


def register_blueprints(app: Flask) -> None:
    """Единственное место регистрации Blueprint."""
    app.register_blueprint(health.bp)
    auth.register_auth(app)
