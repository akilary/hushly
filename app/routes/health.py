from flask import Blueprint, current_app, jsonify
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db

bp = Blueprint("health", __name__)


@bp.get("/health")
def index():
    try:
        db.session.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        # Только тип ошибки: текст может содержать адрес и имя пользователя БД
        current_app.logger.warning("health: database unavailable (%s)", type(error).__name__)
        return jsonify(status="unavailable"), 503
    return jsonify(status="ok")
