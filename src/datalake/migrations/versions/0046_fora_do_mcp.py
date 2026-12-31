"""O dono tira do MCP a ferramenta que ninguém usa (D-351).

Só acrescenta uma tabela vazia: sem nada nela, o MCP oferece o mesmo de antes.
"""

import sqlalchemy as sa
from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fora_do_mcp",
        sa.Column("nome", sa.String(80), primary_key=True),
        sa.Column("desde", sa.Float, nullable=False),
        sa.Column("por", sa.String(100), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("fora_do_mcp")
