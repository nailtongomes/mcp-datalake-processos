"""A etiqueta que cada acesso põe no que manda ou pede (D-234)."""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("compartilhamentos", sa.Column("etiqueta", sa.String(80), nullable=True))
    op.add_column("solicitacoes", sa.Column("etiqueta", sa.String(80), nullable=True))


def downgrade() -> None:
    op.drop_column("solicitacoes", "etiqueta")
    op.drop_column("compartilhamentos", "etiqueta")
