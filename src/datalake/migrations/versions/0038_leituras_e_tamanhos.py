"""O dia em que cada ficha foi aberta (D-301) e o tamanho da base a cada dia (D-302)."""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "leituras",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("dia", sa.String(10), nullable=False),
        sqlite_with_rowid=False,
    )
    op.create_table(
        "tamanhos",
        sa.Column("dia", sa.String(10), primary_key=True),
        sa.Column("banco", sa.Integer, nullable=False),
        sa.Column("processos", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("tamanhos")
    op.drop_table("leituras")
