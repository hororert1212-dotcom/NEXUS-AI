"""Счётчики запросов провайдеров и пользователей."""
from alembic import op
import sqlalchemy as sa
revision = "c42a8c2e1120"
down_revision = "b6c2040d7f81"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("request_quotas"):
        op.create_table("request_quotas", sa.Column("key", sa.String(64), primary_key=True),
                        sa.Column("period_end", sa.DateTime(), nullable=False),
                        sa.Column("used", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("request_quotas")
