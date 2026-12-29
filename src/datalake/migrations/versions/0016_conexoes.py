"""Conexões de aplicativos por OAuth e o que o cliente pede acima do limite."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None
apaga = ()  # as vigias passam para a tabela nova


def upgrade() -> None:
    op.create_table(
        "conexoes",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("compartilhamento_id", sa.Integer, nullable=False),
        sa.Column("aplicativo", sa.String(80), nullable=False),
        sa.Column("destino", sa.String(200), nullable=False),
        sa.Column("client_id", sa.String(64), nullable=False),
        sa.Column("sal", sa.String(64), nullable=False),
        sa.Column("codigo", sa.String(64), unique=True),
        sa.Column("desafio", sa.String(128)),
        sa.Column("retorno", sa.String(500)),
        sa.Column("codigo_expira", sa.Float),
        sa.Column("acesso", sa.String(64), unique=True),
        sa.Column("acesso_expira", sa.Float),
        sa.Column("renovacao", sa.String(64), unique=True),
        sa.Column("renovacao_anterior", sa.String(64), unique=True),
        sa.Column("criada_em", sa.Float, nullable=False),
        sa.Column("renovada_em", sa.Float),
    )
    op.create_index("ix_conexoes_compartilhamento", "conexoes", ["compartilhamento_id"])
    op.add_column(
        "solicitacoes",
        sa.Column("excedente", sa.Integer, nullable=False, server_default="0"),
    )
    # A mesma OAB pode interessar à equipe e a mais de um cliente: a chave passa a ser o par.
    op.rename_table("vigias", "vigias_antigas")
    op.create_table(
        "vigias",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("alvo", sa.String(140), nullable=False),
        sa.Column("cliente", sa.String(80), nullable=False),
        sa.Column("por", sa.String(8), nullable=False),
        sa.Column("valor", sa.String(130), nullable=False),
        sa.Column("etiqueta", sa.String(80), nullable=False),
        sa.Column("dias", sa.Integer, nullable=False),
        sa.Column("desde", sa.String(10), nullable=False),
        sa.Column("buscas", sa.JSON, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("motivo", sa.String(200)),
        sa.Column("teto", sa.Integer),
        sa.Column("trazidos", sa.Integer, nullable=False),
        sa.Column("mudou_em", sa.Float, nullable=False),
        sa.UniqueConstraint("cliente", "alvo", name="uq_vigias_cliente_alvo"),
    )
    op.execute(
        "INSERT INTO vigias (id, alvo, cliente, por, valor, etiqueta, dias, desde, buscas, autor, "
        "criado_em, estado, trazidos, mudou_em) SELECT id, alvo, '', por, valor, etiqueta, dias, "
        "desde, buscas, autor, criado_em, 'ativa', 0, criado_em FROM vigias_antigas"
    )
    op.drop_table("vigias_antigas")


def downgrade() -> None:
    op.rename_table("vigias", "vigias_novas")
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
    # As dos clientes não existiam: ficam só as da equipe.
    op.execute(
        "INSERT INTO vigias SELECT id, alvo, por, valor, etiqueta, dias, desde, buscas, autor, "
        "criado_em FROM vigias_novas WHERE cliente = ''"
    )
    op.drop_table("vigias_novas")
    op.drop_column("solicitacoes", "excedente")
    op.drop_index("ix_conexoes_compartilhamento", "conexoes")
    op.drop_table("conexoes")
