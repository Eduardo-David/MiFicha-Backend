"""Record dated schedule closures and rescheduled tokens."""

from alembic import op
import sqlalchemy as sa

revision = "862b6c54dbaf"
down_revision = "954818c3386b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schedule_date_override",
        sa.Column("schedule_id", sa.String(64), sa.ForeignKey("horario_atencion.id"), primary_key=True),
        sa.Column("target_date", sa.Date(), primary_key=True),
        sa.Column("is_blocked", sa.Boolean(), nullable=False),
        sa.Column("extra_capacity", sa.Integer(), nullable=False),
        sa.CheckConstraint("extra_capacity >= 0", name="ck_schedule_extra_capacity"),
    )
    op.add_column("ficha_medica", sa.Column("schedule_id", sa.String(64)))
    op.add_column("ficha_medica", sa.Column("turno", sa.String(8)))
    op.add_column("ficha_medica", sa.Column("reagendado", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("ficha_medica", sa.Column("rescheduled_at", sa.DateTime()))
    op.create_index("ix_ficha_medica_schedule_id", "ficha_medica", ["schedule_id"])


def downgrade() -> None:
    op.drop_index("ix_ficha_medica_schedule_id", table_name="ficha_medica")
    for column in ("rescheduled_at", "reagendado", "turno", "schedule_id"):
        op.drop_column("ficha_medica", column)
    op.drop_table("schedule_date_override")
