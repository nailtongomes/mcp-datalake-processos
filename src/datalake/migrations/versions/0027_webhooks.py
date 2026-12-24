"""Webhook por cliente (D-212) e evento que não vira aviso (D-214)."""

import sqlalchemy as sa
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhooks",
        sa.Column("cliente", sa.String(80), primary_key=True),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("segredo", sa.String(80), nullable=False),
        sa.Column("por_aviso", sa.Integer, nullable=False),
        sa.Column("cursor", sa.Integer, nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("pausado_em", sa.Float),
        sa.Column("ultimo_em", sa.Float),
        sa.Column("erro", sa.Text),
        sa.Column("tenta_em", sa.Float),
    )
    op.add_column("eventos", sa.Column("silencioso", sa.Integer, nullable=True))


def downgrade() -> None:
    op.drop_column("eventos", "silencioso")
    op.drop_table("webhooks")
