"""Roteiros, regras de indicador, versão em uso dos coletores e quem trouxe cada captura."""

import hashlib

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "roteiros",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("nome", sa.String(80), nullable=False),
        sa.Column("versao", sa.Integer, nullable=False),
        sa.Column("titulo", sa.String(200), nullable=False),
        sa.Column("coletores", sa.JSON, nullable=False),
        sa.Column("fonte", sa.String(80)),
        sa.Column("texto", sa.Text, nullable=False),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("aprovado_em", sa.Float),
        sa.Column("aprovado_por", sa.String(40)),
        sa.Column("arquivado", sa.Integer, nullable=False, server_default="0"),
        sa.Column("em_uso", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("nome", "versao", name="uq_roteiros_nome_versao"),
    )
    op.create_table(
        "regras_indicadores",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("indicador", sa.String(80), nullable=False),
        sa.Column("versao", sa.Integer, nullable=False),
        sa.Column("definicao", sa.JSON, nullable=False),
        sa.Column("estado", sa.String(12), nullable=False),
        sa.Column("motivo", sa.Text, nullable=False),
        sa.Column("avaliacao", sa.JSON),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("decidido_em", sa.Float),
        sa.Column("decidido_por", sa.String(40)),
        sa.UniqueConstraint("indicador", "versao", name="uq_regras_indicador_versao"),
    )
    op.add_column("brutos", sa.Column("coletor", sa.String(80)))
    op.add_column("brutos", sa.Column("coletor_versao", sa.Integer))
    op.create_index(
        "ix_brutos_coletor",
        "brutos",
        ["coletor", "ultimo_recebimento"],
        sqlite_where=sa.text("coletor IS NOT NULL"),
    )
    for coluna in (
        sa.Column("em_uso", sa.Integer, nullable=False, server_default="0"),
        sa.Column("digital", sa.String(12), nullable=False, server_default=""),
        sa.Column("pecas", sa.JSON),
        sa.Column("sistemas", sa.JSON),
        sa.Column("comando", sa.Text),
        sa.Column("teste", sa.JSON),
    ):
        op.add_column("coletores", coluna)
    # Até aqui valia a aprovada mais nova: é ela que continua em uso.
    op.execute(
        "UPDATE coletores SET em_uso = 1 WHERE arquivado = 0 AND versao = (SELECT max(c.versao) "
        "FROM coletores c WHERE c.nome = coletores.nome AND c.aprovado_em IS NOT NULL)"
    )
    conn = op.get_bind()
    for r in conn.execute(sa.text("SELECT id, codigo FROM coletores")).all():
        digital = hashlib.sha256(r.codigo.replace("\r\n", "\n").strip().encode()).hexdigest()[:12]
        conn.execute(
            sa.text("UPDATE coletores SET digital = :d WHERE id = :i"), {"d": digital, "i": r.id}
        )


def downgrade() -> None:
    for nome in ("teste", "comando", "sistemas", "pecas", "digital", "em_uso"):
        op.drop_column("coletores", nome)
    op.drop_index("ix_brutos_coletor", "brutos")
    op.drop_column("brutos", "coletor_versao")
    op.drop_column("brutos", "coletor")
    op.drop_table("regras_indicadores")
    op.drop_table("roteiros")
