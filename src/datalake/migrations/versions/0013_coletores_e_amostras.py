"""Coletores (D-121) e links do dia para baixar amostras (D-120)."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "coletores",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("nome", sa.String(80), nullable=False),
        sa.Column("versao", sa.Integer, nullable=False),
        sa.Column("descricao", sa.Text, nullable=False),
        sa.Column("fonte", sa.String(80)),
        sa.Column("acesso", sa.String(8), nullable=False),
        sa.Column("arquivo", sa.String(100), nullable=False),
        sa.Column("uso", sa.Text),
        sa.Column("variaveis", sa.JSON, nullable=False),
        sa.Column("codigo", sa.Text, nullable=False),
        sa.Column("sha", sa.String(64), nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("aprovado_em", sa.Float),
        sa.Column("aprovado_por", sa.String(40)),
        sa.Column("arquivado", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("nome", "versao", name="uq_coletores_nome_versao"),
    )
    op.create_table(
        "links_amostras",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("expira", sa.Float, nullable=False),
        sa.Column("revogado", sa.Integer, nullable=False, server_default="0"),
        sa.Column("usos", sa.Integer, nullable=False, server_default="0"),
        sa.Column("ultimo_uso", sa.Float),
    )


def downgrade() -> None:
    op.drop_table("links_amostras")
    op.drop_table("coletores")
