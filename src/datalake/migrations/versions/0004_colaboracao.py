"""Etiquetas aguardam validação e anotações identificam o autor."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brutos", sa.Column("rotulos_pendentes", sa.JSON()))
    op.add_column("anotacoes", sa.Column("autor_nome", sa.String(80)))
    op.add_column("anotacoes", sa.Column("autor_papel", sa.String(20)))


def downgrade() -> None:
    op.drop_column("anotacoes", "autor_papel")
    op.drop_column("anotacoes", "autor_nome")
    op.drop_column("brutos", "rotulos_pendentes")
