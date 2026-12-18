"""esquema inicial: a base inteira numa migração só (D-63)

Junta as migrações 0001 a 0010 de antes da produção. Tabelas, índices e o índice de texto
(FTS5 sobre entidades.busca, mantido por triggers, D-47), que fica fora do metadata.

Revision ID: 0001
Revises:
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Conteúdo externo: o FTS guarda só o índice; o texto continua em entidades.busca.
# remove_diacritics 2: "joao" acha "João". Os triggers seguem o upsert da consolidação.
FTS = (
    "CREATE VIRTUAL TABLE entidades_fts USING fts5(busca, content='entidades', "
    "content_rowid='rowid', tokenize='unicode61 remove_diacritics 2')",
    "CREATE TRIGGER entidades_fts_ai AFTER INSERT ON entidades BEGIN "
    "INSERT INTO entidades_fts(rowid, busca) VALUES (new.rowid, new.busca); END",
    "CREATE TRIGGER entidades_fts_ad AFTER DELETE ON entidades BEGIN "
    "INSERT INTO entidades_fts(entidades_fts, rowid, busca) VALUES ('delete', old.rowid, old.busca); "
    "END",
    "CREATE TRIGGER entidades_fts_au AFTER UPDATE OF busca ON entidades BEGIN "
    "INSERT INTO entidades_fts(entidades_fts, rowid, busca) VALUES ('delete', old.rowid, old.busca); "
    "INSERT INTO entidades_fts(rowid, busca) VALUES (new.rowid, new.busca); END",
)


def upgrade() -> None:
    op.create_table(
        "acessos",
        sa.Column("chave", sa.String(length=300), nullable=False),
        sa.Column("cliente", sa.String(length=80), nullable=False),
        sa.Column("concedido_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("chave", "cliente"),
    )
    with op.batch_alter_table("acessos", schema=None) as batch_op:
        batch_op.create_index("ix_acessos_cliente", ["cliente", "chave"], unique=False)

    op.create_table(
        "anotacoes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("campo", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.JSON(), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("documento", sa.String(length=100), server_default="", nullable=False),
        sa.Column("categoria", sa.String(length=40), nullable=True),
        sa.Column("evidencia", sa.Text(), nullable=True),
        sa.Column("confianca", sa.String(length=20), nullable=True),
        sa.Column("gerado_em", sa.String(length=25), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("substituida_em", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("anotacoes", schema=None) as batch_op:
        batch_op.create_index(
            "ix_anotacoes_atual",
            ["entidade", "campo", "fonte", "documento", "substituida_em"],
            unique=False,
        )
        batch_op.create_index("ix_anotacoes_entidade", ["entidade", "substituida_em"], unique=False)

    op.create_table(
        "auditoria",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("quando", sa.Float(), nullable=False),
        sa.Column("quem", sa.String(length=40), nullable=False),
        sa.Column("acao", sa.String(length=40), nullable=False),
        sa.Column("alvo", sa.String(length=300), nullable=True),
        sa.Column("detalhes", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "contatos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chave", sa.String(length=140), nullable=False),
        sa.Column("tipo", sa.String(length=12), nullable=False),
        sa.Column("valor", sa.String(length=500), nullable=False),
        sa.Column("valor_norm", sa.String(length=500), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=True),
        sa.Column("evidencia", sa.Text(), nullable=True),
        sa.Column("confianca", sa.String(length=20), nullable=True),
        sa.Column("coletado_em", sa.String(length=25), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chave", "tipo", "valor_norm", "fonte", name="uq_contatos"),
    )
    op.create_table(
        "conteudos",
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("compressao", sa.String(length=8), nullable=False),
        sa.Column("tamanho", sa.Integer(), nullable=False),
        sa.Column("corpo", sa.LargeBinary(), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("hash"),
    )
    op.create_table(
        "enderecos",
        sa.Column("sistema", sa.String(length=60), nullable=False),
        sa.Column("id_interno", sa.String(length=200), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.PrimaryKeyConstraint("sistema", "id_interno"),
    )
    with op.batch_alter_table("enderecos", schema=None) as batch_op:
        batch_op.create_index("ix_enderecos_entidade", ["entidade"], unique=False)

    op.create_table(
        "entidades",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("consolidado", sa.JSON(), nullable=False),
        sa.Column("fontes", sa.JSON(), nullable=False),
        sa.Column("tipos", sa.JSON(), nullable=False),
        sa.Column("registros", sa.Integer(), nullable=False),
        sa.Column("conflitos", sa.Integer(), nullable=False),
        sa.Column("busca", sa.Text(), nullable=False),
        sa.Column("regras_sha", sa.String(length=16), nullable=False),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.Column("resumo", sa.JSON(), nullable=True),
        sa.Column("ultimo_evento", sa.String(length=19), nullable=True),
        sa.Column("consolidado_sha", sa.String(length=16), nullable=True),
        sa.Column("mudou_em", sa.Float(), nullable=True),
        sa.Column("minima_desde", sa.Float(), nullable=True),
        sa.Column("enriquecida_em", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("entidade"),
    )
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.create_index("ix_entidades_atualizado", ["atualizado_em"], unique=False)
        batch_op.create_index("ix_entidades_conflitos", ["conflitos"], unique=False)
        batch_op.create_index("ix_entidades_mudou_em", ["mudou_em"], unique=False)
        batch_op.create_index("ix_entidades_ultimo_evento", ["ultimo_evento"], unique=False)

    op.create_table(
        "etiquetas",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("etiqueta", sa.String(length=80), nullable=False),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("entidade", "etiqueta"),
    )
    with op.batch_alter_table("etiquetas", schema=None) as batch_op:
        batch_op.create_index("ix_etiquetas_etiqueta", ["etiqueta", "entidade"], unique=False)

    op.create_table(
        "grupos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chave_grupo", sa.String(length=64), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("motor", sa.String(length=80), nullable=True),
        sa.Column("formato", sa.String(length=8), nullable=False),
        sa.Column("assinatura", sa.String(length=64), nullable=False),
        sa.Column("motivo", sa.String(length=32), nullable=False),
        sa.Column("ultimo_erro", sa.Text(), nullable=True),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("primeiro_visto", sa.Float(), nullable=False),
        sa.Column("ultimo_visto", sa.Float(), nullable=False),
        sa.Column("resolvido_em", sa.Float(), nullable=True),
        sa.Column("reaberturas", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chave_grupo"),
    )
    with op.batch_alter_table("grupos", schema=None) as batch_op:
        batch_op.create_index("ix_grupos_estado", ["estado"], unique=False)

    op.create_table(
        "pedidos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("peca", sa.String(length=40), nullable=False),
        sa.Column("alvo", sa.String(length=160), server_default="", nullable=False),
        sa.Column("tribunal", sa.String(length=8), server_default="", nullable=False),
        sa.Column("sistema", sa.String(length=60), nullable=True),
        sa.Column("candidatos", sa.JSON(), nullable=False),
        sa.Column("descartados", sa.JSON(), nullable=False),
        sa.Column("rota", sa.String(length=16), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("prioridade", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lote", sa.String(length=80), nullable=True),
        sa.Column("solicitante", sa.String(length=40), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("validade_ate", sa.Float(), nullable=True),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reservado_por", sa.String(length=80), nullable=True),
        sa.Column("reservado_sistema", sa.String(length=60), nullable=True),
        sa.Column("reservado_ate", sa.Float(), nullable=True),
        sa.Column("resposta", sa.String(length=20), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("atendido_em", sa.Float(), nullable=True),
        sa.Column("atendido_por", sa.String(length=300), nullable=True),
        sa.Column("atualizado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("pedidos", schema=None) as batch_op:
        batch_op.create_index("ix_pedidos_entidade", ["entidade", "peca", "estado"], unique=False)
        batch_op.create_index("ix_pedidos_fila", ["estado", "sistema", "prioridade"], unique=False)
        batch_op.create_index("ix_pedidos_lote", ["lote"], unique=False)

    op.create_table(
        "propostas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("nome", sa.String(length=120), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(length=64), nullable=False),
        sa.Column("codigo", sa.Text(), nullable=False),
        sa.Column("grupo_id", sa.Integer(), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("avaliacao", sa.JSON(), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("decidido_em", sa.Float(), nullable=True),
        sa.Column("decidido_por", sa.String(length=40), nullable=True),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("propostas", schema=None) as batch_op:
        batch_op.create_index("ix_propostas_estado", ["estado", "id"], unique=False)

    op.create_table(
        "resolucoes",
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("campo", sa.String(length=80), nullable=False),
        sa.Column("valor", sa.JSON(), nullable=False),
        sa.Column("valores_vistos", sa.JSON(), nullable=False),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("motivo", sa.Text(), nullable=True),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("entidade", "campo"),
    )
    op.create_table(
        "scripts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("nome", sa.String(length=120), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(length=64), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("pacote", sa.String(length=80), nullable=False),
        sa.Column("codigo", sa.Text(), nullable=False),
        sa.Column("registrado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("nome", "versao", name="uq_scripts_nome_versao"),
    )
    op.create_table(
        "sinais",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("categoria", sa.String(length=20), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=True),
        sa.Column("chave", sa.String(length=300), nullable=True),
        sa.Column("contexto", sa.JSON(), nullable=True),
        sa.Column("autor", sa.String(length=40), nullable=False),
        sa.Column("papel", sa.String(length=16), nullable=False),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.Column("resolvido_em", sa.Float(), nullable=True),
        sa.Column("resolucao", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("sinais", schema=None) as batch_op:
        batch_op.create_index("ix_sinais_estado", ["estado", "id"], unique=False)

    op.create_table(
        "vinculos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("papel", sa.String(length=12), nullable=False),
        sa.Column("chave", sa.String(length=140), nullable=True),
        sa.Column("nome", sa.String(length=300), nullable=True),
        sa.Column("nome_norm", sa.String(length=300), nullable=True),
        sa.Column("polo", sa.String(length=10), nullable=True),
        sa.Column("documento", sa.String(length=20), nullable=True),
        sa.Column("representa", sa.String(length=300), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("vinculos", schema=None) as batch_op:
        batch_op.create_index("ix_vinculos_chave", ["chave", "entidade"], unique=False)
        batch_op.create_index("ix_vinculos_entidade", ["entidade"], unique=False)
        batch_op.create_index("ix_vinculos_nome", ["nome_norm"], unique=False)

    op.create_table(
        "visoes",
        sa.Column("cliente", sa.String(length=80), nullable=False),
        sa.Column("etiqueta", sa.String(length=80), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("cliente", "etiqueta"),
    )
    with op.batch_alter_table("visoes", schema=None) as batch_op:
        batch_op.create_index("ix_visoes_etiqueta", ["etiqueta"], unique=False)

    op.create_table(
        "brutos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chave", sa.String(length=300), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("origem", sa.Text(), nullable=True),
        sa.Column("motor", sa.String(length=80), nullable=True),
        sa.Column("formato", sa.String(length=8), nullable=False),
        sa.Column("hash_bruto", sa.String(length=64), nullable=False),
        sa.Column("assinatura", sa.String(length=64), nullable=False),
        sa.Column("trecho", sa.Text(), nullable=False),
        sa.Column("tamanho", sa.Integer(), nullable=False),
        sa.Column("metadados", sa.JSON(), nullable=True),
        sa.Column("estado", sa.String(length=16), nullable=False),
        sa.Column("erro", sa.Text(), nullable=True),
        sa.Column("grupo_id", sa.Integer(), nullable=True),
        sa.Column("limpo_id", sa.Integer(), nullable=True),
        sa.Column("script", sa.String(length=120), nullable=True),
        sa.Column("script_versao", sa.Integer(), nullable=True),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("primeira_passagem", sa.Integer(), nullable=True),
        sa.Column("repeticoes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("reservado_ate", sa.Float(), nullable=True),
        sa.Column("reservado_por", sa.String(length=40), nullable=True),
        sa.Column("capturado_em", sa.Float(), nullable=True),
        sa.Column("recebido_em", sa.Float(), nullable=False),
        sa.Column("ultimo_recebimento", sa.Float(), nullable=False),
        sa.Column("processado_em", sa.Float(), nullable=True),
        sa.Column("corpo_descartado_em", sa.Float(), nullable=True),
        sa.Column("robo", sa.String(length=40), nullable=True),
        sa.ForeignKeyConstraint(
            ["grupo_id"],
            ["grupos.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("brutos", schema=None) as batch_op:
        batch_op.create_index("ix_brutos_chave", ["chave", "id"], unique=False)
        batch_op.create_index("ix_brutos_entidade", ["entidade"], unique=False)
        batch_op.create_index("ix_brutos_estado", ["estado", "id"], unique=False)
        batch_op.create_index("ix_brutos_grupo", ["grupo_id", "estado"], unique=False)
        batch_op.create_index("ix_brutos_hash", ["hash_bruto"], unique=False)
        batch_op.create_index("ix_brutos_processado", ["processado_em"], unique=False)
        batch_op.create_index("ix_brutos_recebido", ["recebido_em"], unique=False)

    op.create_table(
        "limpos",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("chave", sa.String(length=300), nullable=False),
        sa.Column("fonte", sa.String(length=80), nullable=False),
        sa.Column("entidade", sa.String(length=200), nullable=False),
        sa.Column("tipo", sa.String(length=80), nullable=False),
        sa.Column("versao", sa.Integer(), nullable=False),
        sa.Column("schema_versao", sa.Integer(), nullable=False),
        sa.Column("dados", sa.JSON(), nullable=False),
        sa.Column("hash_limpo", sa.String(length=64), nullable=False),
        sa.Column("script", sa.String(length=120), nullable=False),
        sa.Column("script_versao", sa.Integer(), nullable=False),
        sa.Column("script_sha", sa.String(length=64), nullable=True),
        sa.Column("bruto_id", sa.Integer(), nullable=False),
        sa.Column("publicado_em", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(
            ["bruto_id"],
            ["brutos.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("chave", "versao", name="uq_limpos_chave_versao"),
    )
    with op.batch_alter_table("limpos", schema=None) as batch_op:
        batch_op.create_index("ix_limpos_entidade", ["entidade", "id"], unique=False)
        batch_op.create_index("ix_limpos_tipo", ["tipo", "id"], unique=False)

    if op.get_bind().dialect.name == "sqlite":
        for comando in FTS:
            op.execute(comando)


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        for gatilho in ("entidades_fts_ai", "entidades_fts_ad", "entidades_fts_au"):
            op.execute(f"DROP TRIGGER IF EXISTS {gatilho}")
        op.execute("DROP TABLE IF EXISTS entidades_fts")
    with op.batch_alter_table("limpos", schema=None) as batch_op:
        batch_op.drop_index("ix_limpos_tipo")
        batch_op.drop_index("ix_limpos_entidade")

    op.drop_table("limpos")
    with op.batch_alter_table("brutos", schema=None) as batch_op:
        batch_op.drop_index("ix_brutos_recebido")
        batch_op.drop_index("ix_brutos_processado")
        batch_op.drop_index("ix_brutos_hash")
        batch_op.drop_index("ix_brutos_grupo")
        batch_op.drop_index("ix_brutos_estado")
        batch_op.drop_index("ix_brutos_entidade")
        batch_op.drop_index("ix_brutos_chave")

    op.drop_table("brutos")
    with op.batch_alter_table("visoes", schema=None) as batch_op:
        batch_op.drop_index("ix_visoes_etiqueta")

    op.drop_table("visoes")
    with op.batch_alter_table("vinculos", schema=None) as batch_op:
        batch_op.drop_index("ix_vinculos_nome")
        batch_op.drop_index("ix_vinculos_entidade")
        batch_op.drop_index("ix_vinculos_chave")

    op.drop_table("vinculos")
    with op.batch_alter_table("sinais", schema=None) as batch_op:
        batch_op.drop_index("ix_sinais_estado")

    op.drop_table("sinais")
    op.drop_table("scripts")
    op.drop_table("resolucoes")
    with op.batch_alter_table("propostas", schema=None) as batch_op:
        batch_op.drop_index("ix_propostas_estado")

    op.drop_table("propostas")
    with op.batch_alter_table("pedidos", schema=None) as batch_op:
        batch_op.drop_index("ix_pedidos_lote")
        batch_op.drop_index("ix_pedidos_fila")
        batch_op.drop_index("ix_pedidos_entidade")

    op.drop_table("pedidos")
    with op.batch_alter_table("grupos", schema=None) as batch_op:
        batch_op.drop_index("ix_grupos_estado")

    op.drop_table("grupos")
    with op.batch_alter_table("etiquetas", schema=None) as batch_op:
        batch_op.drop_index("ix_etiquetas_etiqueta")

    op.drop_table("etiquetas")
    with op.batch_alter_table("entidades", schema=None) as batch_op:
        batch_op.drop_index("ix_entidades_ultimo_evento")
        batch_op.drop_index("ix_entidades_mudou_em")
        batch_op.drop_index("ix_entidades_conflitos")
        batch_op.drop_index("ix_entidades_atualizado")

    op.drop_table("entidades")
    with op.batch_alter_table("enderecos", schema=None) as batch_op:
        batch_op.drop_index("ix_enderecos_entidade")

    op.drop_table("enderecos")
    op.drop_table("conteudos")
    op.drop_table("contatos")
    op.drop_table("auditoria")
    with op.batch_alter_table("anotacoes", schema=None) as batch_op:
        batch_op.drop_index("ix_anotacoes_entidade")
        batch_op.drop_index("ix_anotacoes_atual")

    op.drop_table("anotacoes")
    with op.batch_alter_table("acessos", schema=None) as batch_op:
        batch_op.drop_index("ix_acessos_cliente")

    op.drop_table("acessos")
