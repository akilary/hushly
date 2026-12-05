"""create wishlist items

Revision ID: 565ecd547379
Revises: 6415816e0823
Create Date: 2026-12-05 21:54:33.903174

"""
from alembic import op
import sqlalchemy as sa


revision = '565ecd547379'
down_revision = '6415816e0823'
branch_labels = None
depends_on = None

API_ROLES = "'anon', 'authenticated', 'service_role'"

# Прямые выдачи новая таблица может получить из default privileges, измененных после SEC-01
REVOKE_API_ROLES = f"""
DO $$
DECLARE
    api_roles text;
BEGIN
    SELECT string_agg(quote_ident(rolname), ', ') INTO api_roles FROM pg_roles WHERE rolname IN ({API_ROLES});
    IF api_roles IS NOT NULL THEN
        EXECUTE 'REVOKE ALL ON TABLE public.wishlist_items FROM ' || api_roles;
    END IF;
END $$
"""

# REVOKE не снимает право, полученное через другую роль: проверяются все роли, доступные API-ролям по SET ROLE
VERIFY = f"""
DO $$
DECLARE
    table_privileges text DEFAULT 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER'
        || CASE WHEN current_setting('server_version_num')::int >= 170000 THEN ', MAINTAIN' ELSE '' END;
    column_privileges text DEFAULT 'SELECT, INSERT, UPDATE, REFERENCES';
BEGIN
    IF has_table_privilege('public', 'public.wishlist_items', table_privileges)
       OR has_any_column_privilege('public', 'public.wishlist_items', column_privileges)
       OR EXISTS (
           SELECT 1
           FROM pg_roles AS api, pg_roles AS r
           WHERE api.rolname IN ({API_ROLES}) AND pg_has_role(api.oid, r.oid, 'SET')
             AND (has_table_privilege(r.oid, 'public.wishlist_items', table_privileges)
                  OR has_any_column_privilege(r.oid, 'public.wishlist_items', column_privileges))
       ) THEN
        RAISE EXCEPTION 'S3-M: у API-ролей или PUBLIC остался доступ к wishlist_items';
    END IF;
END $$
"""


def upgrade():
    # Внешний ключ блокирует memberships: лучше отказ миграции, чем очередь запросов приложения
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        'wishlist_items',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('membership_id', sa.Uuid(), nullable=False),
        sa.Column('title', sa.String(length=120), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('product_url', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['membership_id'], ['memberships.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_wishlist_items_membership_id', 'wishlist_items', ['membership_id'])
    # Как в SEC-01: без политик и FORCE, строки видит владелец, под которым работает приложение
    op.execute("ALTER TABLE public.wishlist_items ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.wishlist_items FROM PUBLIC")
    op.execute(REVOKE_API_ROLES)
    op.execute(VERIFY)


def downgrade():
    op.drop_table('wishlist_items')
