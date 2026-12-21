"""Busca da captura anterior da chave por modo de ingestão."""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_brutos_modo", "brutos", ["chave", "historico", "id"])


def downgrade() -> None:
    op.drop_index("ix_brutos_modo", table_name="brutos")
