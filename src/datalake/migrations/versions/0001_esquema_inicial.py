"""esquema inicial

Revision ID: 0001
Revises:
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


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
        "conteudos",
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.Column("compressao", sa.String(length=8), nullable=False),
        sa.Column("tamanho", sa.Integer(), nullable=False),
        sa.Column("corpo", sa.LargeBinary(), nullable=False),
        sa.Column("criado_em", sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint("hash"),
    )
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


def downgrade() -> None:
    with op.batch_alter_table("limpos", schema=None) as batch_op:
        batch_op.drop_index("ix_limpos_tipo")
        batch_op.drop_index("ix_limpos_entidade")

    op.drop_table("limpos")
    with op.batch_alter_table("brutos", schema=None) as batch_op:
        batch_op.drop_index("ix_brutos_hash")
        batch_op.drop_index("ix_brutos_grupo")
        batch_op.drop_index("ix_brutos_estado")
        batch_op.drop_index("ix_brutos_entidade")
        batch_op.drop_index("ix_brutos_chave")

    op.drop_table("brutos")
    op.drop_table("scripts")
    with op.batch_alter_table("grupos", schema=None) as batch_op:
        batch_op.drop_index("ix_grupos_estado")

    op.drop_table("grupos")
    op.drop_table("conteudos")
    op.drop_table("auditoria")
    with op.batch_alter_table("acessos", schema=None) as batch_op:
        batch_op.drop_index("ix_acessos_cliente")

    op.drop_table("acessos")
