"""O sal do código que fica no lugar do CPF do advogado (D-315)."""

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sais",
        sa.Column("nome", sa.String(20), primary_key=True),
        sa.Column("valor", sa.String(64), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("sais")
