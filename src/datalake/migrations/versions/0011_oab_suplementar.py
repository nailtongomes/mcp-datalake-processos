"""OAB suplementar aponta para a principal: um advogado, um registro (D-109).

Coluna anulável, sem valor padrão: no SQLite não reescreve a tabela. As fichas gravadas ganham o
valor na reconsolidação que a troca de versão já dispara ao subir."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vinculos", sa.Column("principal", sa.String(140)))
    op.create_index(
        "ix_vinculos_principal",
        "vinculos",
        ["principal"],
        sqlite_where=sa.text("principal IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_vinculos_principal", "vinculos")
    op.drop_column("vinculos", "principal")
