"""add session provider groups

Revision ID: 4d2a8f6c1e39
Revises: 3c9d1e7a5b20
Create Date: 2026-12-18 09:00:00.000000+00:00

``sane.sessions`` keeps the groups a sign-in provider said the person is in
(``provider_groups``), which provider said so (``provider_groups_from``) and
when (``provider_groups_at``). All three are NULL for existing sessions and for
any session not opened through a provider that sends groups, so existing
installs change nothing. The downgrade drops the three columns.
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '4d2a8f6c1e39'
down_revision: str | Sequence[str] | None = '3c9d1e7a5b20'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        'sessions',
        sa.Column(
            'provider_groups',
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql'),
            nullable=True,
        ),
        schema='sane',
    )
    op.add_column(
        'sessions',
        sa.Column('provider_groups_from', sa.String(length=32), nullable=True),
        schema='sane',
    )
    op.add_column(
        'sessions',
        sa.Column('provider_groups_at', sa.DateTime(timezone=True), nullable=True),
        schema='sane',
    )


def downgrade() -> None:
    op.drop_column('sessions', 'provider_groups_at', schema='sane')
    op.drop_column('sessions', 'provider_groups_from', schema='sane')
    op.drop_column('sessions', 'provider_groups', schema='sane')
