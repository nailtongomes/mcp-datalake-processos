"""O acesso de cliente que também manda dados (D-232)."""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("compartilhamentos", sa.Column("contribuir", sa.Integer, nullable=True))


def downgrade() -> None:
    op.drop_column("compartilhamentos", "contribuir")
