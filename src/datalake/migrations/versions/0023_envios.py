"""Remessa com código: acompanhar e desfazer o que veio junto (D-187)."""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "envios",
        sa.Column("codigo", sa.String(16), primary_key=True),
        sa.Column("nome", sa.String(120), nullable=False),
        sa.Column("quem", sa.String(40), nullable=False),
        sa.Column("autor", sa.String(80), nullable=False),
        sa.Column("etiquetas", sa.JSON, nullable=False),
        sa.Column("criado_em", sa.Float, nullable=False),
        sa.Column("ultimo_em", sa.Float, nullable=False),
        sa.Column("desfeito_em", sa.Float),
        sa.Column("desfeito_por", sa.String(80)),
    )
    op.create_index("ix_envios_criado", "envios", ["criado_em"])
    op.add_column("brutos", sa.Column("envio", sa.String(16), nullable=True))
    op.create_index(
        "ix_brutos_envio", "brutos", ["envio", "id"], sqlite_where=sa.text("envio IS NOT NULL")
    )


def downgrade() -> None:
    op.drop_index("ix_brutos_envio", "brutos")
    op.drop_column("brutos", "envio")
    op.drop_index("ix_envios_criado", "envios")
    op.drop_table("envios")
