"""Add effective dates to recurring medical schedule blocks."""

import sqlalchemy as sa
from alembic import op

revision = "dc161e484537"
down_revision = "862b6c54dbaf"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("horario_atencion", sa.Column("effective_from", sa.Date()))
    op.add_column("horario_atencion", sa.Column("effective_until", sa.Date()))


def downgrade() -> None:
    op.drop_column("horario_atencion", "effective_until")
    op.drop_column("horario_atencion", "effective_from")
