"""Processo de controle por fonte (D-172) e índice das capturas cortadas (D-171)."""

from alembic import op
from sqlalchemy import JSON, Column, Float, String, text

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "controles",
        Column("fonte", String(80), primary_key=True),
        Column("entidade", String(200), nullable=False, unique=True),
        Column("esperado", JSON, nullable=False),
        Column("visto", JSON, nullable=False),
        Column("autor", String(40), nullable=False),
        Column("definido_em", Float, nullable=False),
    )
    op.create_index(
        "ix_entidades_incompletas",
        "entidades",
        ["entidade"],
        sqlite_where=text("json_type(resumo, '$.conferencia.incompletas[0]') IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_entidades_incompletas", "entidades")
    op.drop_table("controles")
