"""create messages

Revision ID: 92ad4577e441
Revises: 565ecd547379
Create Date: 2026-12-06 01:04:34.866785

"""
from alembic import op
import sqlalchemy as sa


revision = '92ad4577e441'
down_revision = '565ecd547379'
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
        EXECUTE 'REVOKE ALL ON TABLE public.messages FROM ' || api_roles;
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
    IF has_table_privilege('public', 'public.messages', table_privileges)
       OR has_any_column_privilege('public', 'public.messages', column_privileges)
       OR EXISTS (
           SELECT 1
           FROM pg_roles AS api, pg_roles AS r
           WHERE api.rolname IN ({API_ROLES}) AND pg_has_role(api.oid, r.oid, 'SET')
             AND (has_table_privilege(r.oid, 'public.messages', table_privileges)
                  OR has_any_column_privilege(r.oid, 'public.messages', column_privileges))
       ) THEN
        RAISE EXCEPTION 'S3-A: у API-ролей или PUBLIC остался доступ к messages';
    END IF;
END $$
"""


def upgrade():
    # Внешний ключ блокирует assignments: лучше отказ миграции, чем очередь запросов приложения
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        'messages',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('assignment_id', sa.Uuid(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('sender_role', sa.String(length=16), nullable=False),
        sa.Column('body', sa.String(length=1000), nullable=False),
        sa.Column('client_token', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('seq >= 1', name='ck_messages_seq'),
        sa.CheckConstraint("sender_role IN ('giver', 'receiver')", name='ck_messages_sender_role'),
        sa.ForeignKeyConstraint(['assignment_id'], ['assignments.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('assignment_id', 'seq', name='uq_messages_assignment_seq'),
        sa.UniqueConstraint('assignment_id', 'sender_role', 'client_token', name='uq_messages_assignment_token'),
    )
    # Как в SEC-01: без политик и FORCE, строки видит владелец, под которым работает приложение
    op.execute("ALTER TABLE public.messages ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON TABLE public.messages FROM PUBLIC")
    op.execute(REVOKE_API_ROLES)
    op.execute(VERIFY)


def downgrade():
    op.drop_table('messages')
