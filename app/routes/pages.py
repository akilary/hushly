from flask import Blueprint, render_template

bp = Blueprint("pages", __name__)


@bp.app_context_processor
def home_link() -> dict:
    return {"home_url": "/"}


@bp.get("/")
def landing() -> str:
    return render_template("landing.html")
