"""protect application tables from Supabase API roles

Revision ID: 6415816e0823
Revises: eb909a8b5cdf
Create Date: 2026-12-05 19:49:20.543736

"""
from alembic import op


revision = '6415816e0823'
down_revision = 'eb909a8b5cdf'
branch_labels = None
depends_on = None

TABLES = (
    "users", "groups", "memberships", "invitations", "exclusions", "assignments", "notifications", "alembic_version",
)
TABLE_LIST = ", ".join(f"public.{name}" for name in TABLES)
API_ROLES = "'anon', 'authenticated', 'service_role'"

# Вне Supabase этих ролей может не быть. ALTER DEFAULT PRIVILEGES без FOR ROLE действует
# на объекты роли, выполняющей миграции, то есть создателя будущих таблиц
REVOKE_API_ROLES = f"""
DO $$
DECLARE
    api_roles text;
BEGIN
    SELECT string_agg(quote_ident(rolname), ', ') INTO api_roles FROM pg_roles WHERE rolname IN ({API_ROLES});
    IF api_roles IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE {TABLE_LIST} FROM ' || api_roles;
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM ' || api_roles;
        EXECUTE 'ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM ' || api_roles;
    END IF;
END $$
"""

# REVOKE снимает только прямые выдачи, поэтому доступ проверяется по итогу. reachable — API-роли и все,
# во что они переключаются цепочкой SET ROLE; наследование каждой учитывают сами функции проверки прав.
# Обратное членство (authenticator в API-ролях) пути не дает
VERIFY = f"""
DO $$
DECLARE
    app_tables regclass[] DEFAULT string_to_array('{TABLE_LIST}', ', ')::regclass[];
    table_privileges text DEFAULT 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'
        || CASE WHEN current_setting('server_version_num')::int >= 170000 THEN ', MAINTAIN' ELSE '' END;
    column_privileges text DEFAULT 'SELECT, INSERT, UPDATE, REFERENCES';
    reachable oid[];
BEGIN
    SELECT array_agg(r.oid) INTO reachable
    FROM pg_roles AS r
    WHERE EXISTS (
        SELECT 1 FROM pg_roles AS api WHERE api.rolname IN ({API_ROLES}) AND pg_has_role(api.oid, r.oid, 'SET')
    );

    IF EXISTS (
        SELECT 1
        FROM pg_class AS c, unnest(reachable) AS role_id
        WHERE c.oid = ANY (app_tables)
          AND (pg_has_role(role_id, c.relowner, 'USAGE')
               OR has_table_privilege(role_id, c.oid, table_privileges)
               OR has_any_column_privilege(role_id, c.oid, column_privileges))
    ) OR EXISTS (
        SELECT 1
        FROM unnest(app_tables) AS app_table
        WHERE has_table_privilege('public', app_table, table_privileges)
           OR has_any_column_privilege('public', app_table, column_privileges)
    ) THEN
        RAISE EXCEPTION 'SEC-01: у API-ролей или PUBLIC остался доступ к прикладным таблицам';
    END IF;

    IF EXISTS (
        SELECT 1
        FROM pg_default_acl AS d, aclexplode(d.defaclacl) AS a
        WHERE d.defaclrole = (SELECT oid FROM pg_roles WHERE rolname = current_user)
          AND d.defaclnamespace IN (0, 'public'::regnamespace)
          AND d.defaclobjtype IN ('r', 'S')
          -- grantee = 0 это PUBLIC; pg_has_role для него вызывать нельзя
          AND CASE WHEN a.grantee = 0 THEN true
              ELSE EXISTS (SELECT 1 FROM unnest(reachable) AS role_id WHERE pg_has_role(role_id, a.grantee, 'USAGE'))
              END
    ) THEN
        RAISE EXCEPTION 'SEC-01: права по умолчанию открывают новые объекты API-ролям или PUBLIC';
    END IF;

    -- ENABLE не удаляет прежние политики и не снимает FORCE
    IF EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = ANY (app_tables))
       OR EXISTS (SELECT 1 FROM pg_class WHERE oid = ANY (app_tables) AND relforcerowsecurity) THEN
        RAISE EXCEPTION 'SEC-01: на прикладных таблицах есть неожиданные политики RLS или FORCE';
    END IF;
END $$
"""


def upgrade():
    # Лучше отказ миграции, чем очередь запросов приложения за эксклюзивной блокировкой
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Политик нет: строки видят только владелец (под ним работает приложение, поэтому без FORCE)
    # и роли с BYPASSRLS; service_role закрывает только REVOKE
    for name in TABLES:
        op.execute(f"ALTER TABLE public.{name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON TABLE {TABLE_LIST} FROM PUBLIC")
    op.execute(REVOKE_API_ROLES)
    op.execute(VERIFY)


def downgrade():
    # Намеренно ничего: откат не должен снова открывать данные, а коду eb909a8b5cdf защита не мешает
    pass
