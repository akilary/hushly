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
from app.services.mail import build_sender
from app.services.notifications import deliver_emails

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


def mail_tick(app: Flask) -> bool:
    try:
        with app.app_context():
            # Транспорт собирается на каждом проходе: сбой его настройки не мешает переходам групп,
            # очередь остается pending, а после исправления доставка возобновляется сама
            send = build_sender(app.config)
            if send is None:
                return True
            return deliver_emails(send, app.config["MAIL_FROM"], app.config.get("APP_BASE_URL", ""), utc_now()) == 0
    except Exception as error:
        log.error("рассылка не выполнена: %s", type(error).__name__)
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
    transport = app.config.get("MAIL_TRANSPORT")
    # Значение не проверено: в лог попадают только известные названия
    shown = transport if transport in ("file", "smtp") else "неизвестный транспорт" if transport else "отключена"
    log.info("почта: %s", shown)
    jobs = [(tick, [app])] + ([(mail_tick, [app])] if transport else [])

    if once:
        results = [job(*args) for job, args in jobs]
        return 0 if all(results) else 1
    scheduler = BlockingScheduler(timezone=UTC)
    # Отдельные задачи: медленный почтовый сервер не задерживает переходы групп
    for job, args in jobs:
        scheduler.add_job(
            job,
            "interval",
            args=args,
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
