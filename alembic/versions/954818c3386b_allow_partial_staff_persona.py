"""Allow staff to complete CI and phone without supplying a birth date."""

from alembic import op
import sqlalchemy as sa

revision = "954818c3386b"
down_revision = "69154b9a3866"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("persona", "birth_date", existing_type=sa.Date(), nullable=True)
    op.alter_column("persona", "identity_card", existing_type=sa.String(), nullable=True)


def downgrade() -> None:
    op.alter_column("persona", "identity_card", existing_type=sa.String(), nullable=False)
    op.alter_column("persona", "birth_date", existing_type=sa.Date(), nullable=False)
