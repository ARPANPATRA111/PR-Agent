"""Enable row level security on every application table (PostgreSQL only).

PR-Agent reaches Postgres only through its trusted backend, which connects as
the table owner and therefore bypasses RLS. Supabase additionally publishes the
``public`` schema through its Data API to the ``anon`` and ``authenticated``
roles. Enabling RLS with no policies makes every table deny-by-default for
those roles even if a grant is ever re-added, and the grants are revoked again
here for defence in depth. The migration is idempotent and re-runnable.

Revision ID: o1a2b3c4d5e6
Revises: n9d1f3h5j7k8
Create Date: 2026-12-02
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "o1a2b3c4d5e6"
down_revision: Union[str, None] = "n9d1f3h5j7k8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


ENABLE_RLS_SQL = """
DO $$
DECLARE
    table_record record;
BEGIN
    FOR table_record IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public' AND tableowner = current_user
    LOOP
        EXECUTE format(
            'ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',
            table_record.tablename
        );
    END LOOP;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated';
        EXECUTE 'REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated';
    END IF;
END
$$;
"""

DISABLE_RLS_SQL = """
DO $$
DECLARE
    table_record record;
BEGIN
    FOR table_record IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public' AND tableowner = current_user
    LOOP
        EXECUTE format(
            'ALTER TABLE public.%I DISABLE ROW LEVEL SECURITY',
            table_record.tablename
        );
    END LOOP;
END
$$;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.text(ENABLE_RLS_SQL))


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(sa.text(DISABLE_RLS_SQL))
