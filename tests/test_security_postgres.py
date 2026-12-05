import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from flask_migrate import downgrade, upgrade
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import create_app
from app.extensions import db
from tests.conftest import MIGRATIONS, make_test_config

pytestmark = pytest.mark.integration

PREVIOUS = "eb909a8b5cdf"
PROTECTION = ScriptDirectory(MIGRATIONS).get_revision("6415816e0823")
WISHLIST = "565ecd547379"
MESSAGES = "92ad4577e441"
# Таблица следующей ревизии: предыдущая ревизия, своя ревизия и метка отказа
NEW_TABLES = {"wishlist_items": (PROTECTION.revision, WISHLIST, "S3-M"), "messages": (WISHLIST, MESSAGES, "S3-A")}
# Таблицы самой ревизии; таблицы следующих миграций она не закрывает
PROTECTED_TABLES = set(PROTECTION.module.TABLES)
TABLE_LIST = PROTECTION.module.TABLE_LIST
APP_TABLES = set(db.metadata.tables) | {"alembic_version"}
API_ROLES = ("anon", "authenticated", "service_role")
API_LIST = ", ".join(API_ROLES)
HELPERS = ("reader", "mid", "gateway", "owner")


def execute(connection, *statements: str) -> None:
    for statement in statements:
        connection.execute(text(statement))


def role_exists(connection, role: str) -> bool:
    return connection.scalar(text("SELECT count(*) FROM pg_roles WHERE rolname = :role"), {"role": role}) == 1


def current_role_has(connection, attribute: str) -> bool:
    return connection.scalar(text(f"SELECT {attribute} FROM pg_roles WHERE rolname = current_user"))


def require_createrole(connection) -> None:
    if not current_role_has(connection, "rolcreaterole"):
        pytest.skip("для имитации ролей Supabase тестовой роли PostgreSQL нужен CREATEROLE")


def create_api_roles(connection, created: list[str]) -> None:
    for role in API_ROLES:
        if role_exists(connection, role):
            continue
        bypass = role == "service_role" and current_role_has(connection, "rolbypassrls")
        execute(connection, f"CREATE ROLE {role} NOLOGIN" + (" BYPASSRLS" if bypass else ""))
        created.append(role)


def open_like_supabase(connection) -> None:
    """Права Supabase до SEC-01"""
    execute(
        connection,
        *(f"ALTER TABLE public.{name} DISABLE ROW LEVEL SECURITY" for name in PROTECTED_TABLES),
        f"GRANT ALL ON TABLE {TABLE_LIST} TO {API_LIST}",
        "GRANT SELECT ON public.users TO PUBLIC",
        "GRANT SELECT (email) ON public.users TO anon",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {API_LIST}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO {API_LIST}",
    )


def rls_flags(connection) -> dict[str, tuple[bool, bool]]:
    query = (
        "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class "
        "WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p')"
    )
    return {name: (enabled, forced) for name, enabled, forced in connection.execute(text(query))}


def exposed_tables(connection, role: str) -> set[str]:
    privileges = "SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER"
    if connection.dialect.server_version_info >= (17,):
        privileges += ", MAINTAIN"
    query = (
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p') "
        f"AND (has_table_privilege(:role, oid, '{privileges}') "
        "OR has_any_column_privilege(:role, oid, 'SELECT, INSERT, UPDATE, REFERENCES'))"
    )
    return set(connection.scalars(text(query), {"role": role}))


def assert_protected(connection) -> None:
    flags = rls_flags(connection)
    assert PROTECTED_TABLES <= set(flags)
    # Любая новая таблица без RLS в следующих миграциях роняет эту проверку
    assert {name for name, state in flags.items() if state != (True, False)} == set()
    for role in ("public", *API_ROLES):
        if role == "public" or role_exists(connection, role):
            assert exposed_tables(connection, role) == set(), role


def test_head_protects_every_table(connection):
    assert APP_TABLES <= set(rls_flags(connection))
    assert_protected(connection)


def test_downgrade_keeps_protection(test_database_url):
    app = create_app(make_test_config(test_database_url))
    with app.app_context():
        upgrade(directory=MIGRATIONS)
        downgrade(directory=MIGRATIONS, revision=PREVIOUS)
        with db.engine.connect() as connection:
            assert_protected(connection)

        upgrade(directory=MIGRATIONS)
        with db.engine.connect() as connection:
            assert_protected(connection)


def apply_protection(connection) -> None:
    with Operations.context(MigrationContext.configure(connection)):
        PROTECTION.module.upgrade()


@pytest.fixture
def supabase(connection):
    """Роли и выдачи живут только в откатываемой транзакции"""
    require_createrole(connection)
    create_api_roles(connection, [])
    for role in API_ROLES:
        if not connection.scalar(text("SELECT pg_has_role(:role, 'SET')"), {"role": role}):
            execute(connection, f"GRANT {role} TO CURRENT_USER WITH SET TRUE")
    open_like_supabase(connection)
    return connection


def assert_denied(connection, role: str, table: str) -> None:
    with connection.begin_nested() as savepoint:
        # SET ROLE вне проверки: его собственный отказ тоже имел бы код 42501
        execute(connection, f"SET LOCAL ROLE {role}")
        with pytest.raises(DBAPIError) as error:
            execute(connection, f"SELECT * FROM public.{table}")
        savepoint.rollback()
    assert error.value.orig.sqlstate == "42501"


@pytest.mark.parametrize("role", API_ROLES)
def test_api_role_loses_access(supabase, role):
    assert exposed_tables(supabase, role) >= PROTECTED_TABLES

    apply_protection(supabase)

    assert_protected(supabase)
    for table in PROTECTED_TABLES:
        assert_denied(supabase, role, table)


def add_rls_probe(connection):
    execute(
        connection,
        "INSERT INTO users (id, email, password_hash, display_name, created_at) "
        "VALUES (gen_random_uuid(), 'rls@example.test', 'hash', 'RLS', now())",
    )
    return text("SELECT count(*) FROM public.users WHERE email = 'rls@example.test'")


def test_rls_hides_rows_after_accidental_grant(supabase):
    apply_protection(supabase)
    count = add_rls_probe(supabase)
    execute(supabase, "GRANT SELECT ON public.users TO anon")
    assert supabase.scalar(count) == 1

    execute(supabase, "SET LOCAL ROLE anon")
    assert supabase.scalar(count) == 0


def test_only_acl_stops_service_role_with_bypassrls(supabase):
    if not supabase.scalar(text("SELECT rolbypassrls FROM pg_roles WHERE rolname = 'service_role'")):
        pytest.skip("service_role без BYPASSRLS: тестовая роль не может создать ее с этим атрибутом")
    apply_protection(supabase)
    count = add_rls_probe(supabase)
    assert_denied(supabase, "service_role", "users")

    execute(supabase, "GRANT SELECT ON public.users TO service_role", "SET LOCAL ROLE service_role")
    assert supabase.scalar(count) == 1


def test_future_tables_and_sequences_get_no_access(supabase):
    apply_protection(supabase)
    execute(supabase, "CREATE TABLE public.sec01_probe (id serial PRIMARY KEY)")

    for role in ("public", *API_ROLES):
        assert "sec01_probe" not in exposed_tables(supabase, role)
    for role in API_ROLES:
        query = text("SELECT has_sequence_privilege(:role, 'public.sec01_probe_id_seq', 'USAGE, SELECT, UPDATE')")
        assert supabase.scalar(query, {"role": role}) is False


@pytest.mark.parametrize(
    "statements",
    [
        # Право через членство в другой роли REVOKE у самой anon не снимает
        (
            "CREATE ROLE {reader} NOLOGIN",
            "GRANT SELECT ON public.users TO {reader}",
            "GRANT {reader} TO anon",
        ),
        # Глобальные default privileges нельзя отозвать на уровне схемы
        ("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO anon",),
    ],
    ids=["inherited", "global-default"],
)
def test_migration_fails_when_access_remains(supabase, statements):
    execute(supabase, *fill(statements, {"reader": f"sec01_reader_{new_suffix()}"}))

    with pytest.raises(DBAPIError, match="SEC-01"), supabase.begin_nested():
        apply_protection(supabase)


def snapshot(connection) -> dict[str, list]:
    queries = {
        "revision": "SELECT version_num FROM alembic_version",
        "tables": "SELECT relname, relowner, relrowsecurity, relforcerowsecurity, relacl::text FROM pg_class "
        "WHERE relnamespace = 'public'::regnamespace ORDER BY relname",
        "columns": "SELECT attrelid, attnum, attacl::text FROM pg_attribute WHERE attacl IS NOT NULL ORDER BY 1, 2",
        "defaults": "SELECT defaclrole, defaclnamespace, defaclobjtype, defaclacl::text FROM pg_default_acl "
        "ORDER BY 1, 2, 3",
        "policies": "SELECT tablename, policyname FROM pg_policies ORDER BY 1, 2",
    }
    return {name: [tuple(row) for row in connection.execute(text(query))] for name, query in queries.items()}


def new_suffix() -> str:
    return uuid.uuid4().hex[:12]


def fill(statements, roles: dict[str, str]) -> list[str]:
    return [statement.format(**roles) for statement in statements]


@contextmanager
def isolated_scenario(database_url: str, suffix: str):
    """Своя база и свои роли; удаляется только то, что здесь успешно создано"""
    # Права, владельцы и default privileges уходят вместе с базой, членства — вместе с ролями
    server = create_engine(database_url, isolation_level="AUTOCOMMIT")
    database = f"sec01_{suffix}_test"
    roles = {key: f"sec01_{key}_{suffix}" for key in HELPERS}
    created_roles: list[str] = []
    database_created = False
    try:
        with server.connect() as connection:
            require_createrole(connection)
            if not current_role_has(connection, "rolcreatedb"):
                pytest.skip("для изолированного сценария тестовой роли PostgreSQL нужен CREATEDB")
            create_api_roles(connection, created_roles)
            for role in roles.values():
                execute(connection, f"CREATE ROLE {role} NOLOGIN")
                created_roles.append(role)
            execute(connection, f"CREATE DATABASE {database}")
            database_created = True

        url = make_url(database_url).set(database=database).render_as_string(hide_password=False)
        with create_app(make_test_config(url)).app_context():
            try:
                upgrade(directory=MIGRATIONS)
                downgrade(directory=MIGRATIONS, revision=PREVIOUS)
                yield SimpleNamespace(engine=db.engine, roles=roles)
            finally:
                db.engine.dispose()
    finally:
        with server.connect() as connection:
            if database_created:
                execute(connection, f"DROP DATABASE {database}")
            for role in reversed(created_roles):
                execute(connection, f"DROP ROLE {role}")
        server.dispose()


@pytest.fixture
def previous_revision(test_database_url):
    """Настоящему Alembic нужно зафиксированное состояние на ревизии перед SEC-01"""
    with isolated_scenario(test_database_url, new_suffix()) as scenario:
        yield scenario


SET_ONLY = "WITH INHERIT FALSE, SET TRUE"
INHERIT_ONLY = "WITH INHERIT TRUE, SET FALSE"
NO_ACCESS = "WITH INHERIT FALSE, SET FALSE"


def path(first: str, second: str | None = None) -> list[str]:
    """anon -> reader напрямую или через mid с заданными опциями членства"""
    if second is None:
        return [f"GRANT {{reader}} TO anon {first}"]
    return [f"GRANT {{mid}} TO anon {first}", f"GRANT {{reader}} TO {{mid}} {second}"]


SELECT_USERS = "GRANT SELECT ON public.users TO {reader}"
MAINTAIN_USERS = "GRANT MAINTAIN ON public.users TO {reader}"
TABLE_ACCESS = {
    "set-only": [*path(SET_ONLY), SELECT_USERS],
    "set-chain": [*path(SET_ONLY, SET_ONLY), SELECT_USERS],
    "set-then-inherit": [*path(SET_ONLY, INHERIT_ONLY), SELECT_USERS],
    "inherit-chain": [*path(INHERIT_ONLY, INHERIT_ONLY), SELECT_USERS],
    "set-column": [*path(SET_ONLY), "GRANT SELECT (email) ON public.users TO {reader}"],
    "maintain-inherited": [*path(INHERIT_ONLY), MAINTAIN_USERS],
    "maintain-set-then-inherit": [*path(SET_ONLY, INHERIT_ONLY), MAINTAIN_USERS],
    "set-owner-without-acl": [
        "GRANT {owner} TO CURRENT_USER WITH INHERIT TRUE, SET TRUE",
        "GRANT CREATE ON SCHEMA public TO {owner}",
        "ALTER TABLE public.users OWNER TO {owner}",
        "REVOKE ALL ON public.users FROM {owner}",
        f"GRANT {{owner}} TO anon {SET_ONLY}",
    ],
}


def require_privilege_support(connection, statements: list[str]) -> None:
    if MAINTAIN_USERS in statements and connection.dialect.server_version_info < (17,):
        pytest.skip("MAINTAIN появилось в PostgreSQL 17")


def assert_upgrade_rejected(engine, message: str, source: str = PREVIOUS, target: str = PROTECTION.revision) -> None:
    with engine.connect() as connection:
        before = snapshot(connection)
    assert before["revision"] == [(source,)]

    with pytest.raises(DBAPIError, match=message):
        upgrade(directory=MIGRATIONS, revision=target)

    with engine.connect() as connection:
        assert snapshot(connection) == before


@pytest.mark.parametrize("statements", TABLE_ACCESS.values(), ids=TABLE_ACCESS)
def test_upgrade_rejects_remaining_table_access(previous_revision, statements):
    with previous_revision.engine.begin() as connection:
        require_privilege_support(connection, statements)
        open_like_supabase(connection)
        execute(connection, *fill(statements, previous_revision.roles))

    assert_upgrade_rejected(previous_revision.engine, "остался доступ к прикладным таблицам")


FUTURE_ACCESS = {
    "schema-tables-inherited": [
        *path(INHERIT_ONLY),
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {reader}",
    ],
    "schema-sequences-set": [
        *path(SET_ONLY),
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE ON SEQUENCES TO {reader}",
    ],
    "global-tables-set-then-inherit": [
        *path(SET_ONLY, INHERIT_ONLY),
        "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {reader}",
    ],
    "global-sequences-set-chain": [
        *path(SET_ONLY, SET_ONLY),
        "ALTER DEFAULT PRIVILEGES GRANT SELECT ON SEQUENCES TO {reader}",
    ],
    "global-tables-direct": ["ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO anon"],
    "schema-tables-public": ["ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC"],
}


@pytest.mark.parametrize("statements", FUTURE_ACCESS.values(), ids=FUTURE_ACCESS)
def test_upgrade_rejects_unsafe_future_objects(previous_revision, statements):
    with previous_revision.engine.begin() as connection:
        assert_protected(connection)
        # Эту прямую выдачу миграция отзывает сама; после отказа она должна вернуться
        direct = "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon"
        execute(connection, direct, *fill(statements, previous_revision.roles))

    assert_upgrade_rejected(previous_revision.engine, "права по умолчанию")


@pytest.mark.parametrize(
    "statement",
    [
        "CREATE POLICY sec01_policy ON public.users FOR SELECT USING (true)",
        "ALTER TABLE public.users FORCE ROW LEVEL SECURITY",
    ],
    ids=["policy", "force"],
)
def test_upgrade_rejects_unexpected_rls_settings(previous_revision, statement):
    with previous_revision.engine.begin() as connection:
        open_like_supabase(connection)
        execute(connection, statement)

    assert_upgrade_rejected(previous_revision.engine, "политики RLS или FORCE")


@pytest.mark.parametrize("role", API_ROLES)
@pytest.mark.parametrize("table", NEW_TABLES)
def test_api_role_cannot_read_new_table(supabase, role, table):
    assert_denied(supabase, role, table)


@pytest.fixture(params=NEW_TABLES)
def before_table(request, previous_revision):
    source, target, label = NEW_TABLES[request.param]
    upgrade(directory=MIGRATIONS, revision=source)
    return SimpleNamespace(
        engine=previous_revision.engine,
        roles=previous_revision.roles,
        name=request.param,
        source=source,
        target=target,
        label=label,
    )


def test_table_revision_revokes_direct_default_grants(before_table):
    engine = before_table.engine
    with engine.begin() as connection:
        execute(
            connection,
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {API_LIST}",
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO PUBLIC",
            "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO anon",
        )

    upgrade(directory=MIGRATIONS, revision=before_table.target)

    with engine.connect() as connection:
        assert before_table.name in rls_flags(connection)
        assert_protected(connection)


NEW_TABLE_ACCESS = {
    "inherited": [*path(INHERIT_ONLY), "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {reader}"],
    "set-only": [*path(SET_ONLY), "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {reader}"],
    "set-then-inherit": [*path(SET_ONLY, INHERIT_ONLY), "ALTER DEFAULT PRIVILEGES GRANT INSERT ON TABLES TO {reader}"],
    "maintain-inherited": [
        *path(INHERIT_ONLY),
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT MAINTAIN ON TABLES TO {reader}",
    ],
}


@pytest.mark.parametrize("name", NEW_TABLE_ACCESS)
def test_table_revision_rejects_remaining_access(before_table, name):
    engine = before_table.engine
    with engine.begin() as connection:
        if name.startswith("maintain") and connection.dialect.server_version_info < (17,):
            pytest.skip("MAINTAIN появилось в PostgreSQL 17")
        execute(connection, *fill(NEW_TABLE_ACCESS[name], before_table.roles))

    assert_upgrade_rejected(engine, before_table.label, source=before_table.source, target=before_table.target)


def test_table_revision_ignores_unreachable_role(before_table):
    engine = before_table.engine
    statements = [*path(NO_ACCESS), "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {reader}"]
    with engine.begin() as connection:
        execute(connection, *fill(statements, before_table.roles))

    upgrade(directory=MIGRATIONS, revision=before_table.target)

    with engine.connect() as connection:
        assert snapshot(connection)["revision"] == [(before_table.target,)]
        assert_protected(connection)


def grants_to(role: str) -> list[str]:
    return [
        f"GRANT SELECT ON public.users TO {role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {role}",
        f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON SEQUENCES TO {role}",
    ]


UNREACHABLE = {
    # Как authenticator: роль входит в API-роль, но не наоборот
    "reverse-membership": [
        "GRANT anon TO {gateway} WITH INHERIT TRUE, SET TRUE",
        *grants_to("{gateway}"),
    ],
    "no-inherit-no-set": [*path(NO_ACCESS), *grants_to("{reader}")],
    "inherit-then-set": [*path(INHERIT_ONLY, SET_ONLY), *grants_to("{reader}")],
}


@pytest.mark.parametrize("statements", UNREACHABLE.values(), ids=UNREACHABLE)
def test_upgrade_ignores_unreachable_roles(previous_revision, statements):
    with previous_revision.engine.begin() as connection:
        open_like_supabase(connection)
        execute(connection, *fill(statements, previous_revision.roles))

    upgrade(directory=MIGRATIONS, revision=PROTECTION.revision)

    with previous_revision.engine.connect() as connection:
        assert snapshot(connection)["revision"] == [(PROTECTION.revision,)]
        assert_protected(connection)


def cluster_state(connection) -> dict[str, list]:
    queries = {
        "roles": "SELECT rolname, rolinherit, rolbypassrls FROM pg_roles ORDER BY 1",
        "memberships": "SELECT roleid, member, grantor, admin_option, inherit_option, set_option "
        "FROM pg_auth_members ORDER BY 1, 2, 3",
        "databases": "SELECT datname FROM pg_database ORDER BY 1",
        "tables": "SELECT relname, relacl::text FROM pg_class WHERE relnamespace = 'public'::regnamespace ORDER BY 1",
        "defaults": "SELECT defaclrole, defaclnamespace, defaclobjtype, defaclacl::text FROM pg_default_acl "
        "ORDER BY 1, 2, 3",
    }
    return {name: [tuple(row) for row in connection.execute(text(query))] for name, query in queries.items()}


@pytest.fixture
def foreign(test_database_url):
    """Посторонние роль с именем из сценария, ее членства и выдачи; создает и убирает их сама"""
    suffix = new_suffix()
    namesake, member, parent = f"sec01_gateway_{suffix}", f"sec01_member_{suffix}", f"sec01_parent_{suffix}"
    table = f"public.sec01_foreign_{suffix}"
    engine = create_engine(test_database_url)
    try:
        with engine.begin() as connection:
            require_createrole(connection)
            execute(
                connection,
                *(f"CREATE ROLE {role} NOLOGIN" for role in (namesake, member, parent)),
                f"GRANT {namesake} TO {member}",
                f"GRANT {parent} TO {namesake}",
                f"CREATE TABLE {table} (id int)",
                f"GRANT SELECT ON {table} TO {namesake}, PUBLIC",
                f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {namesake}",
            )
        try:
            with engine.connect() as connection:
                before = cluster_state(connection)
            yield SimpleNamespace(engine=engine, suffix=suffix, before=before)
        finally:
            with engine.begin() as connection:
                execute(
                    connection,
                    f"ALTER DEFAULT PRIVILEGES REVOKE SELECT ON TABLES FROM {namesake}",
                    f"DROP TABLE {table}",
                    *(f"DROP ROLE {role}" for role in (namesake, member, parent)),
                )
    finally:
        engine.dispose()


def assert_unchanged(foreign) -> None:
    with foreign.engine.connect() as connection:
        assert cluster_state(connection) == foreign.before


def test_failed_role_setup_keeps_existing_namesake(test_database_url, foreign):
    # reader и mid уже созданы, когда CREATE ROLE для gateway натыкается на чужую роль
    with pytest.raises(DBAPIError) as error, isolated_scenario(test_database_url, foreign.suffix):
        pass

    assert error.value.orig.sqlstate == "42710"
    assert_unchanged(foreign)


def test_failed_preparation_removes_only_scenario_resources(test_database_url, foreign):
    with pytest.raises(DBAPIError) as error, isolated_scenario(test_database_url, new_suffix()) as scenario:
        with scenario.engine.begin() as connection:
            open_like_supabase(connection)
            execute(connection, *fill(path("WITH SET TRUE"), scenario.roles))
        with scenario.engine.begin() as connection:
            execute(connection, "SELECT * FROM public.sec01_missing")

    assert error.value.orig.sqlstate == "42P01"
    assert_unchanged(foreign)


def test_scenario_can_be_repeated(test_database_url, foreign):
    suffix = new_suffix()
    for _ in range(2):
        with isolated_scenario(test_database_url, suffix) as scenario, scenario.engine.begin() as connection:
            open_like_supabase(connection)
            execute(connection, *fill(TABLE_ACCESS["set-owner-without-acl"], scenario.roles))

    assert_unchanged(foreign)
