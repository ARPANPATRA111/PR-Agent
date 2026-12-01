"""Hold in-flight Telegram updates for replay; drop empty legacy v1 tables.

- ``telegram_update_receipts.payload`` stores a raw update only while it is
  being processed, so an interrupted turn can be replayed after a restart.
- Legacy v1 tables are dropped only when they hold no rows. A non-empty legacy
  table is left in place; account deletion still purges its rows by owner.

Revision ID: p2b3c4d5e6f7
Revises: o1a2b3c4d5e6
Create Date: 2026-12-02
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "p2b3c4d5e6f7"
down_revision: Union[str, None] = "o1a2b3c4d5e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Children before parents so foreign keys never block a drop.
LEGACY_TABLES = (
    "report_feedback",
    "structured_entries",
    "searchable_entries",
    "searchable_posts",
    "linkedin_posts",
    "posted_reports",
    "weekly_summaries",
    "daily_summaries",
    "goals",
    "nudge_logs",
    "raw_entries",
    "users",
)


def upgrade() -> None:
    with op.batch_alter_table("telegram_update_receipts") as batch:
        batch.add_column(sa.Column("payload", sa.JSON(), nullable=True))
    op.create_index(
        "ix_telegram_update_receipts_status_received_at",
        "telegram_update_receipts",
        ["status", "received_at"],
    )

    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    preparer = bind.dialect.identifier_preparer
    for name in LEGACY_TABLES:
        if name not in existing:
            continue
        quoted = preparer.quote(name)
        has_rows = bind.execute(
            sa.text(f"SELECT 1 FROM {quoted} LIMIT 1")  # nosec B608 - fixed list
        ).first()
        if has_rows is None:
            op.drop_table(name)


def downgrade() -> None:
    # Dropped legacy tables were empty and are not recreated; the v1 code that
    # used them no longer exists.
    op.drop_index(
        "ix_telegram_update_receipts_status_received_at",
        table_name="telegram_update_receipts",
    )
    with op.batch_alter_table("telegram_update_receipts") as batch:
        batch.drop_column("payload")
