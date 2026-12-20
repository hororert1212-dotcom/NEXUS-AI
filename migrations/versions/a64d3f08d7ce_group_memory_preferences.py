"""Личные настройки групп и ограниченная память диалогов моделей."""
from alembic import op
import sqlalchemy as sa

revision = "a64d3f08d7ce"
down_revision = "f96ae27cb632"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("group_preferences"):
        op.create_table("group_preferences",
            sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id", ondelete="CASCADE"), primary_key=True),
            sa.Column("model_id", sa.Integer(), sa.ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True),
            sa.Column("style", sa.String(16), nullable=False),
            sa.Column("length", sa.String(16), nullable=False),
            sa.Column("memory_enabled", sa.Boolean(), nullable=False))
    if not inspector.has_table("group_duel_memory"):
        op.create_table("group_duel_memory",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("chat_id", sa.BigInteger(), nullable=False),
            sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False),
            sa.Column("topic", sa.String(500), nullable=False),
            sa.Column("speaker", sa.String(120), nullable=False),
            sa.Column("content", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False))
        op.create_index("ix_group_duel_memory_owner", "group_duel_memory", ["chat_id", "user_id", "id"])


def downgrade():
    op.drop_index("ix_group_duel_memory_owner", table_name="group_duel_memory")
    op.drop_table("group_duel_memory")
    op.drop_table("group_preferences")
