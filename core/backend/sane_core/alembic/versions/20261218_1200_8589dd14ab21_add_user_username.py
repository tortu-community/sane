"""every user has a username, unique ignoring case

Revision ID: 8589dd14ab21
Revises: 4d2a8f6c1e39
Create Date: 2026-12-18 12:00:00.000000+00:00

``sane.users`` gains ``username`` (``String(150)``, NOT NULL, unique ignoring
case through the index ``uq_users_username_lower`` on ``lower(username)``)
and ``username_provisional`` (boolean, default false).

Backfill: every existing user gets a provisional username, ``user-`` and 8
random hex digits (from ``gen_random_uuid()``, nothing taken from the
email), with ``username_provisional`` true. An Authentik account gets its
real name at its next sign-in there; anyone else is asked to choose one at
their next sign-in to the console. Plain SQL, so ``--sql`` (offline) works
too: a loop draws again for any name two rows happen to share, before the
unique index goes on.

The downgrade drops the index and both columns (the names are lost).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8589dd14ab21"
down_revision: str | Sequence[str] | None = "4d2a8f6c1e39"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 8 random hex digits: the first 8 of a v4 UUID are all random bits.
_DRAW = "'user-' || left(replace(gen_random_uuid()::text, '-', ''), 8)"

#: Draws again for every row but the first of each name two rows share
#: (ignoring case), until no two rows share one.
REDRAW_SHARED_NAMES = f"""
DO $$
BEGIN
    WHILE EXISTS (
        SELECT 1 FROM sane.users GROUP BY lower(username) HAVING count(*) > 1
    ) LOOP
        UPDATE sane.users SET username = {_DRAW}
        WHERE id IN (
            SELECT id FROM (
                SELECT id, row_number() OVER (PARTITION BY lower(username) ORDER BY id) AS n
                FROM sane.users
            ) AS drawn
            WHERE drawn.n > 1
        );
    END LOOP;
END $$
"""


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("username", sa.String(length=150), nullable=True), schema="sane"
    )
    op.add_column(
        "users",
        sa.Column(
            "username_provisional", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        schema="sane",
    )

    op.execute(f"UPDATE sane.users SET username = {_DRAW}, username_provisional = true")
    op.execute(REDRAW_SHARED_NAMES)

    op.alter_column(
        "users", "username", existing_type=sa.String(length=150), nullable=False, schema="sane"
    )
    op.create_index(
        "uq_users_username_lower",
        "users",
        [sa.literal_column("lower(username)")],
        unique=True,
        schema="sane",
    )


def downgrade() -> None:
    op.drop_index("uq_users_username_lower", table_name="users", schema="sane")
    op.drop_column("users", "username_provisional", schema="sane")
    op.drop_column("users", "username", schema="sane")
