"""Vigia de OAB, CPF, CNPJ e nome, e as buscas que cada coletor sabe fazer."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vigias",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("alvo", sa.String(140), nullable=False, unique=True),
        sa.Column("por", sa.String(8), nullable=False),
        sa.Column("valor", sa.String(130), nullable=False),
        sa.Column("etiqueta", sa.String(80), nullable=False),
        sa.Column("dias", sa.Integer, nullable=False),
        sa.Column("desde", sa.String(10), nullable=False),
        sa.Column("buscas", sa.JSON, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
    )
    op.add_column("coletores", sa.Column("buscas", sa.JSON))


def downgrade() -> None:
    op.drop_column("coletores", "buscas")
    op.drop_table("vigias")
