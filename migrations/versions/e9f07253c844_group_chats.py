"""Настройки групп и изолированные групповые диалоги."""
from alembic import op
import sqlalchemy as sa

revision = "e9f07253c844"
down_revision = "c42a8c2e1120"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("group_settings"):
        op.create_table("group_settings",
                        sa.Column("chat_id", sa.BigInteger(), primary_key=True),
                        sa.Column("response_mode", sa.String(16), nullable=False),
                        sa.Column("payer_mode", sa.String(16), nullable=False))
    if not inspector.has_table("group_dialogs"):
        op.create_table("group_dialogs",
                        sa.Column("id", sa.Integer(), primary_key=True),
                        sa.Column("chat_id", sa.BigInteger(), nullable=False),
                        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id", ondelete="CASCADE"), nullable=False),
                        sa.Column("dialog_id", sa.Integer(), sa.ForeignKey("dialogs.id", ondelete="CASCADE"), nullable=False, unique=True),
                        sa.UniqueConstraint("chat_id", "user_id", name="uq_group_dialog_chat_user"))


def downgrade():
    op.drop_table("group_dialogs")
    op.drop_table("group_settings")
