import argparse
import logging
import sys
from datetime import UTC, datetime

from apscheduler.schedulers.blocking import BlockingScheduler
from flask import Flask
from sqlalchemy.engine import make_url

from app import create_app
from app.models import utc_now
from app.services.lifecycle import run_tick

INTERVAL_SECONDS = 60

log = logging.getLogger("worker")


def tick(app: Flask) -> bool:
    try:
        with app.app_context():
            return run_tick(utc_now()) == 0
    except Exception as error:
        # Без traceback: в тексте ошибки БД могут быть параметры запроса
        log.error("проход не выполнен: %s", type(error).__name__)
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Фоновые задачи Hushly")
    parser.add_argument("--once", action="store_true", help="выполнить один проход и выйти (для внешнего cron)")
    once = parser.parse_args(argv).once

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    app = create_app()
    url = make_url(app.config["SQLALCHEMY_DATABASE_URI"])
    # Переходы необратимы: цель видна до первого прохода, учетные данные не выводятся
    log.info("база данных: %s:%s/%s", url.host, url.port, url.database)

    if once:
        return 0 if tick(app) else 1
    scheduler = BlockingScheduler(timezone=UTC)
    scheduler.add_job(
        tick,
        "interval",
        args=[app],
        seconds=INTERVAL_SECONDS,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(UTC),
    )
    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("остановлен")
    return 0


if __name__ == "__main__":
    sys.exit(main())
