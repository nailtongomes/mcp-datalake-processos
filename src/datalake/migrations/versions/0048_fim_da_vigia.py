"""A vigia pode ter data de término e, no CNPJ, a razão social (D-357, D-359).

Só acrescenta três colunas vazias: as vigias que existem continuam sem data de término.
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vigias", sa.Column("ate", sa.String(10)))
    op.add_column("vigias", sa.Column("empresa", sa.String(130)))
    op.add_column("vigias", sa.Column("mantida", sa.Integer))


def downgrade() -> None:
    op.drop_column("vigias", "mantida")
    op.drop_column("vigias", "empresa")
    op.drop_column("vigias", "ate")
