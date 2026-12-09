"""Add monthly category budgets.

Revision ID: q3c4d5e6f7a8
Revises: p2b3c4d5e6f7
Create Date: 2026-12-02
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "q3c4d5e6f7a8"
down_revision: Union[str, None] = "p2b3c4d5e6f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("monthly_limit_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.CheckConstraint(
            "monthly_limit_minor > 0", name=op.f("ck_budgets_limit_positive")
        ),
        sa.CheckConstraint(
            "length(currency) = 3", name=op.f("ck_budgets_currency_code_length")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["app_users.id"],
            name=op.f("fk_budgets_owner_id_app_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_budgets")),
        sa.UniqueConstraint(
            "owner_id",
            "category",
            "currency",
            name="uq_budgets_owner_id_category_currency",
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        # New tables need the same deny-by-default posture as the rest.
        op.execute(sa.text("ALTER TABLE budgets ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    op.drop_table("budgets")
