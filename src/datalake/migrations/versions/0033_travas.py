"""Clientes travados por extração em lote ou insistência (D-247)."""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "travas",
        sa.Column("cliente", sa.String(80), primary_key=True),
        sa.Column("desligada", sa.Integer, nullable=False),
        sa.Column("desde", sa.Float),
        sa.Column("motivo", sa.String(20)),
        sa.Column("detalhes", sa.String(300)),
    )


def downgrade() -> None:
    op.drop_table("travas")
