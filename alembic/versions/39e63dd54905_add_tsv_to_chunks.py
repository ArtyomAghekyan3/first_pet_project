"""add tsv to chunks

Revision ID: 39e63dd54905
Revises: f5904ad5950f
Create Date: 2026-11-27 17:12:13.334291

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '39e63dd54905'
down_revision: Union[str, Sequence[str], None] = 'f5904ad5950f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE chunks
        ADD COLUMN tsv tsvector
        GENERATED ALWAYS AS (to_tsvector('russian', content)) STORED
    """)
    op.execute("CREATE INDEX chunks_tsv_idx ON chunks USING GIN (tsv)")


def downgrade() -> None:
    op.execute("DROP INDEX chunks_tsv_idx")
    op.execute("ALTER TABLE chunks DROP COLUMN tsv")
