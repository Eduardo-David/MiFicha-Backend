"""add_consultorio_to_user

Revision ID: 69154b9a3866
Down_revision: bf61f6d81d68
Revises: bf61f6d81d68
Create Date: 2026-12-10 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '69154b9a3866'
down_revision = 'bf61f6d81d68'
depends_on = None


def upgrade():
    op.add_column('user', sa.Column('consultorio', sa.String(64), nullable=True))


def downgrade():
    op.drop_column('user', 'consultorio')