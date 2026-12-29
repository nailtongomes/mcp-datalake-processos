"""O que um software diz que a leitura de uma publicação tem de errado (D-311)."""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "correcoes",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("entidade", sa.String(200), nullable=False),
        sa.Column("campo", sa.String(80), nullable=False),
        sa.Column("dito", sa.JSON, nullable=True),
        sa.Column("certo", sa.JSON, nullable=False),
        sa.Column("trecho", sa.Text, nullable=True),
        sa.Column("cliente", sa.String(80), nullable=False),
        sa.Column("usuario", sa.String(80), nullable=True),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("estado", sa.String(10), nullable=False),
        sa.Column("decidido_em", sa.Float, nullable=True),
        sa.Column("decidido_por", sa.String(40), nullable=True),
    )
    op.create_index("ix_correcoes_estado", "correcoes", ["estado", "id"])
    op.create_index("uq_correcoes", "correcoes", ["entidade", "campo", "cliente"], unique=True)


def downgrade() -> None:
    op.drop_table("correcoes")
