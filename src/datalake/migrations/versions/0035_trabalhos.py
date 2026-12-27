"""Trabalhos, perguntas, respostas e entregas (D-264)."""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trabalhos",
        sa.Column("nome", sa.String(60), primary_key=True),
        sa.Column("cliente", sa.String(120), nullable=True),
        sa.Column("perguntas", sa.JSON, nullable=False),
        sa.Column("colunas", sa.JSON, nullable=False),
        sa.Column("titulos", sa.JSON, nullable=False),
        sa.Column("dias", sa.Integer, nullable=False),
        sa.Column("encerrado", sa.Boolean, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
    )
    op.create_table(
        "perguntas",
        sa.Column("nome", sa.String(60), primary_key=True),
        sa.Column("dados", sa.JSON, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("mudou_em", sa.Float, nullable=False),
    )
    op.create_table(
        "respostas",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("pergunta", sa.String(60), primary_key=True),
        sa.Column("marca", sa.String(16), nullable=False),
        sa.Column("confianca", sa.String(20), nullable=True),
        sa.Column("fonte", sa.String(80), nullable=False),
        sa.Column("trabalho", sa.String(60), nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("valor", sa.JSON, nullable=True),
        sa.Column("trecho", sa.Text, nullable=True),
    )
    op.create_table(
        "entregas",
        sa.Column("trabalho", sa.String(60), primary_key=True),
        sa.Column("numero", sa.Integer, primary_key=True),
        sa.Column("processos", sa.Integer, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("dados", sa.JSON, nullable=False),
    )


def downgrade() -> None:
    for tabela in ("entregas", "respostas", "perguntas", "trabalhos"):
        op.drop_table(tabela)
