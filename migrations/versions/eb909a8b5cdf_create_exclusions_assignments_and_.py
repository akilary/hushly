"""create exclusions, assignments and notifications

Revision ID: eb909a8b5cdf
Revises: d0b16095c546
Create Date: 2026-12-05 16:00:29.159522

"""
from alembic import op
import sqlalchemy as sa


revision = 'eb909a8b5cdf'
down_revision = 'd0b16095c546'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('notifications',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('group_id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('dedup_key', sa.String(length=200), nullable=False),
    sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('email_status', sa.String(length=16), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("email_status IN ('pending', 'sent', 'failed')", name='ck_notifications_email_status'),
    sa.CheckConstraint("kind IN ('draw_done', 'draw_impossible', 'message', 'exchange_soon')", name='ck_notifications_kind'),
    sa.CheckConstraint('attempts >= 0', name='ck_notifications_attempts'),
    sa.ForeignKeyConstraint(['group_id'], ['groups.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id', 'dedup_key', name='uq_notifications_user_dedup_key')
    )
    op.create_table('assignments',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('group_id', sa.Uuid(), nullable=False),
    sa.Column('giver_id', sa.Uuid(), nullable=False),
    sa.Column('receiver_id', sa.Uuid(), nullable=False),
    sa.Column('purchased_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('received_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revealed_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint('giver_id <> receiver_id', name='ck_assignments_not_self'),
    sa.ForeignKeyConstraint(['group_id', 'giver_id'], ['memberships.group_id', 'memberships.id'], name='fk_assignments_giver'),
    sa.ForeignKeyConstraint(['group_id', 'receiver_id'], ['memberships.group_id', 'memberships.id'], name='fk_assignments_receiver'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('group_id', 'giver_id', name='uq_assignments_group_giver'),
    sa.UniqueConstraint('group_id', 'receiver_id', name='uq_assignments_group_receiver')
    )
    op.create_table('exclusions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('group_id', sa.Uuid(), nullable=False),
    sa.Column('member_a_id', sa.Uuid(), nullable=False),
    sa.Column('member_b_id', sa.Uuid(), nullable=False),
    sa.CheckConstraint('member_a_id < member_b_id', name='ck_exclusions_ordered_pair'),
    sa.ForeignKeyConstraint(['group_id', 'member_a_id'], ['memberships.group_id', 'memberships.id'], name='fk_exclusions_member_a', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['group_id', 'member_b_id'], ['memberships.group_id', 'memberships.id'], name='fk_exclusions_member_b', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('group_id', 'member_a_id', 'member_b_id', name='uq_exclusions_pair')
    )
    with op.batch_alter_table('groups', schema=None) as batch_op:
        batch_op.add_column(sa.Column('failed_inputs_hash', sa.String(length=64), nullable=True))



def downgrade():
    with op.batch_alter_table('groups', schema=None) as batch_op:
        batch_op.drop_column('failed_inputs_hash')

    op.drop_table('exclusions')
    op.drop_table('assignments')
    op.drop_table('notifications')
