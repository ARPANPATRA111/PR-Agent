"""Add user feedback sent with /feedback.

Revision ID: r4d5e6f7a8b9
Revises: q3c4d5e6f7a8
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "r4d5e6f7a8b9"
down_revision: Union[str, None] = "q3c4d5e6f7a8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_feedback",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(message) <= 2000", name=op.f("ck_user_feedback_message_length")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["app_users.id"],
            name=op.f("fk_user_feedback_owner_id_app_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_feedback")),
    )
    op.create_index(
        "ix_user_feedback_created_at", "user_feedback", ["created_at"], unique=False
    )
    if op.get_bind().dialect.name == "postgresql":
        # New tables need the same deny-by-default posture as the rest.
        op.execute(sa.text("ALTER TABLE user_feedback ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    op.drop_index("ix_user_feedback_created_at", table_name="user_feedback")
    op.drop_table("user_feedback")
