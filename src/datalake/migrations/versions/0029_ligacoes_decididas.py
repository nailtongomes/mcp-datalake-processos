"""O que a equipe corrige nos processos ligados (D-226)."""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ligacoes_decididas",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("ligado", sa.String(200), primary_key=True),
        sa.Column("relacao", sa.String(20), nullable=False),
        sa.Column("motivo", sa.Text, nullable=True),
        sa.Column("autor", sa.String(40), nullable=False),
        sa.Column("decidido_em", sa.Float, nullable=False),
    )
    op.create_index("ix_ligacoes_decididas_ligado", "ligacoes_decididas", ["ligado"])


def downgrade() -> None:
    op.drop_index("ix_ligacoes_decididas_ligado", "ligacoes_decididas")
    op.drop_table("ligacoes_decididas")
