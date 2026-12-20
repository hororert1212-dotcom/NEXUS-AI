"""Подтверждение аккаунта и модель группы."""
from alembic import op
import sqlalchemy as sa

revision = "f96ae27cb632"
down_revision = "e9f07253c844"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("group_account_links"):
        op.create_table("group_account_links",
            sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id", ondelete="CASCADE"), primary_key=True),
            sa.Column("created_at", sa.DateTime(), nullable=False))
    if not inspector.has_table("group_model_settings"):
        op.create_table("group_model_settings",
            sa.Column("chat_id", sa.BigInteger(), primary_key=True),
            sa.Column("model_id", sa.Integer(), sa.ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True))


def downgrade():
    op.drop_table("group_model_settings")
    op.drop_table("group_account_links")
