"""O assento de fiscal: o que ele conferiu e o caderno dele (D-324, D-325).

Só acrescenta duas tabelas vazias.
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conferencias",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("assento", sa.String(80), nullable=False),
        sa.Column("entidade", sa.String(200), nullable=False),
        sa.Column("por", sa.String(12), nullable=False),
        sa.Column("resultado", sa.String(12), nullable=False),
        sa.Column("nota", sa.Text, nullable=False),
        sa.Column("quando", sa.Float, nullable=False),
    )
    op.create_index("ix_conferencias_entidade", "conferencias", ["entidade", "quando"])
    op.create_index("ix_conferencias_quando", "conferencias", ["quando"])
    op.create_table(
        "cadernos",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("assento", sa.String(80), nullable=False),
        sa.Column("texto", sa.Text, nullable=False),
        sa.Column("quem", sa.String(80), nullable=False),
        sa.Column("quando", sa.Float, nullable=False),
    )
    op.create_index("ix_cadernos_assento", "cadernos", ["assento", "id"])


def downgrade() -> None:
    op.drop_table("cadernos")
    op.drop_table("conferencias")
