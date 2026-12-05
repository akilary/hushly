# Hushly
Веб-приложение для анонимного обмена подарками («Тайный Санта»): группы и приглашения, вишлисты, жеребьевка с исключениями, анонимный чат, статусы подарков и уведомления.

## Статус
Создан технический каркас: фабрика приложения, конфигурация, расширения, миграции и `GET /health`. Перечисленные функции пока запланированы.

Требования, архитектура, задачи и контракты — в [PROJECT_STATE.md](PROJECT_STATE.md).

## Запуск
Нужны Python 3.12 и PostgreSQL (проект использует Supabase, Session Pooler). Команды для PowerShell из корня репозитория:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }   # существующий .env не перезаписывается
```

Сгенерируйте ключ и вставьте его в `SECRET_KEY`:

```powershell
.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

Заполните `.env` своими значениями; файл не коммитится.

| Переменная | Назначение |
|---|---|
| `SECRET_KEY` | случайная строка от 32 символов; шаблонные и слабые значения отклоняются |
| `DATABASE_URL` | `postgresql+psycopg://…`; для Supabase — Session Pooler (порт 5432) с `sslmode=require` |
| `SESSION_COOKIE_SECURE` | `true` при развертывании по HTTPS, локально `false` |
| `TEST_DATABASE_URL` | только локальная тестовая PostgreSQL; если ее нет, пусто |

Спецсимволы в пароле внутри URL нужно кодировать (например, `@` → `%40`).

```powershell
.venv\Scripts\python.exe run.py   # http://127.0.0.1:5000/health
```

`/health` возвращает `200 {"status":"ok"}`, а если БД недоступна — `503 {"status":"unavailable"}`.

Первая ревизия создает таблицы пользователей, групп, членства и приглашений. Команда `flask db upgrade` изменяет базу из `DATABASE_URL`: к рабочей базе ее применяют только по решению разработчика A, для проверки не используют.

## Тесты
```powershell
.venv\Scripts\python.exe -m pytest
```
Быстрые тесты работают без внешней БД (SQLite в памяти) и не подтверждают работу на PostgreSQL. Тесты PostgreSQL при этом пропускаются. Рабочая БД из `DATABASE_URL` в тестах не используется.

### Тесты PostgreSQL и проверка миграций
Нужна отдельная локальная PostgreSQL. `TEST_DATABASE_URL` должен иметь вид:

```text
postgresql+psycopg://USER:PASSWORD@localhost:5432/hushly_test
```

Принимаются только `localhost`, `127.0.0.1` или `::1`, явный порт и имя базы на `_test`, отличное от имени рабочей. Иначе прогон завершается ошибкой до подключения. Не направляйте на локальный порт туннель к удаленной базе: проверка этого не увидит.

```powershell
.venv\Scripts\python.exe -m pytest --integration                  # все тесты
.venv\Scripts\python.exe -m pytest --integration -m integration   # только PostgreSQL
```
С флагом `--integration` отсутствие или отклонение `TEST_DATABASE_URL` — ошибка. Прогон выполняет `SELECT 1`, `upgrade` миграций на тестовой базе (таблицы остаются) и проверки схемы и ограничений; тестовые данные откатываются.

## Стек
Python 3.12, Flask (модульный монолит), Jinja2 + HTMX, Tailwind CSS + daisyUI, Supabase PostgreSQL, Flask-SQLAlchemy, Flask-Migrate, Flask-Login, Flask-WTF, APScheduler (отдельный процесс), Pytest. Жеребьевка — рандомизированный алгоритм Куна. Статические ресурсы хранятся локально.

В разработке используются ИИ-инструменты.
