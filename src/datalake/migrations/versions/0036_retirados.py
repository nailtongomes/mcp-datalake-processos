"""Processos retirados da base a pedido, que não entram de novo (D-276)."""

import sqlalchemy as sa
from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "retirados",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("motivo", sa.Text, nullable=False),
        sa.Column("quem", sa.String(200), nullable=False),
        sa.Column("quando", sa.Float, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("retirados")
