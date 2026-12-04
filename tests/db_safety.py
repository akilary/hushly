"""Решает, можно ли интеграционным тестам подключаться к указанной БД."""

import re
from collections.abc import Mapping

from app.config import ConfigError, check_postgres_url, parse_database_url

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# libpq берет их из окружения и может увести соединение в другое место
OVERRIDING_VARIABLES = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")


def find_test_database_problem(test_url: str, working_url: str, environ: Mapping) -> str | None:
    """Возвращает причину запрета или None, если изоляция подтверждена.

    Разрешена только локальная PostgreSQL с базой *_test: так рабочая Supabase
    не пройдет проверку ни по какому адресу, pooler или роли.
    """
    if not test_url:
        return "TEST_DATABASE_URL не задан"
    try:
        url = check_postgres_url(test_url, "TEST_DATABASE_URL")
        working = parse_database_url(working_url, "DATABASE_URL") if working_url else None
    except ConfigError as error:
        return str(error)

    if url.host not in LOCAL_HOSTS or url.port is None:
        return "TEST_DATABASE_URL: разрешена только локальная PostgreSQL с явным портом"
    # Только простое имя: libpq умеет читать из имени базы целую строку подключения
    if not re.fullmatch(r"\w+_test", url.database, re.ASCII):
        return "TEST_DATABASE_URL: имя базы — латиница, цифры, _ и окончание _test"
    if any(name in environ for name in OVERRIDING_VARIABLES):
        return f"Уберите переменные окружения: {', '.join(OVERRIDING_VARIABLES)}"
    if working and url.database == working.query.get("dbname", working.database):
        return "TEST_DATABASE_URL и DATABASE_URL используют одно имя базы"
    return None
