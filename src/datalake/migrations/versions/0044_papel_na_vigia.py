"""A vigia diz se o CPF ou o nome é da parte ou do representante (D-345).

Só acrescenta uma coluna, vazia: as vigias que existem continuam buscando a parte.
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vigias", sa.Column("papel", sa.String(16)))


def downgrade() -> None:
    op.drop_column("vigias", "papel")
