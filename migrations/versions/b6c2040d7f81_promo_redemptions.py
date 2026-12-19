"""Учёт активаций промокодов.

Revision ID: b6c2040d7f81
Revises: 57afba83e926
"""
from alembic import op
import sqlalchemy as sa

revision = "b6c2040d7f81"
down_revision = "57afba83e926"
branch_labels = None
depends_on = None


def upgrade():
    # create_all при запуске приложения может уже создать эту таблицу.
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("promo_redemptions"):
        op.create_table(
            "promo_redemptions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("code", sa.String(32), nullable=False),
            sa.Column("subscription_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("user_id", "code", name="uq_promo_redemption_user_code"),
        )
        op.create_index("ix_promo_redemptions_user_id", "promo_redemptions", ["user_id"])


def downgrade():
    op.drop_table("promo_redemptions")
