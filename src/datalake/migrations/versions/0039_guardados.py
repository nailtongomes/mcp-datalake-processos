"""Processos que estão na base auxiliar (D-303).

A volta traz todos de novo para o banco: a versão anterior não sabe procurar lá."""

import sqlalchemy as sa
from alembic import context, op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "guardados",
        sa.Column("entidade", sa.String(200), primary_key=True),
        sa.Column("desde", sa.Float, nullable=False),
        sqlite_with_rowid=False,
    )
    op.create_index("ix_limpos_bruto", "limpos", ["bruto_id"])


def downgrade() -> None:
    from datalake.guardados import trazer_todos

    trazer_todos(op.get_bind(), context.config.attributes["settings"])
    op.drop_table("guardados")
    op.drop_index("ix_limpos_bruto", "limpos")
