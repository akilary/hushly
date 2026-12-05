from flask import Flask

from app.routes import auth, chat, draw, groups, health, notifications, pages, progress, wishlists


def register_blueprints(app: Flask) -> None:
    """Единственное место регистрации Blueprint."""
    app.register_blueprint(health.bp)
    app.register_blueprint(pages.bp)
    auth.register_auth(app)
    groups.register_groups(app)
    app.register_blueprint(draw.bp)
    app.register_blueprint(wishlists.bp)
    app.register_blueprint(chat.bp)
    app.register_blueprint(progress.bp)
    app.register_blueprint(notifications.bp)
