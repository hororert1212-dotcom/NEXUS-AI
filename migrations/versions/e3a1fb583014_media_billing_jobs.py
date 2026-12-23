"""Состояния резервов медиаопераций."""
from alembic import op
import sqlalchemy as sa

revision = 'e3a1fb583014'
down_revision = 'd72b6197c124'
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table('media_billing_jobs'):
        op.create_table(
            'media_billing_jobs',
            sa.Column('id', sa.String(32), primary_key=True),
            sa.Column('user_id', sa.BigInteger(), sa.ForeignKey('users.telegram_id', ondelete='CASCADE'), nullable=False),
            sa.Column('kind', sa.String(16), nullable=False),
            sa.Column('status', sa.String(24), nullable=False),
            sa.Column('reserved_nc', sa.Numeric(20, 3), nullable=False),
            sa.Column('actual_nc', sa.Numeric(20, 3), nullable=True),
            sa.Column('provider_id', sa.String(128), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('updated_at', sa.DateTime(), nullable=False),
        )
        op.create_index('ix_media_billing_jobs_user_created', 'media_billing_jobs', ['user_id', 'created_at'])


def downgrade():
    op.drop_table('media_billing_jobs')
