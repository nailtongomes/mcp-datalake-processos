"""Índices do que as telas filtram dentro do resumo (D-222). Os dados não mudam."""

import sqlalchemy as sa
from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

AUDIENCIA = "json_extract(resumo, '$.audiencias[0].data')"
TRIBUNAL = "upper(json_extract(resumo, '$.campos.tribunal'))"


def upgrade() -> None:
    # Só os que têm conflito, já na ordem da página: o antigo guardava a base inteira.
    op.drop_index("ix_entidades_conflitos", "entidades")
    op.create_index(
        "ix_entidades_com_conflito",
        "entidades",
        ["entidade"],
        sqlite_where=sa.text("conflitos > 0"),
    )
    op.create_index(
        "ix_entidades_audiencia",
        "entidades",
        [sa.text(AUDIENCIA), "entidade"],
        sqlite_where=sa.text(f"{AUDIENCIA} IS NOT NULL"),
    )
    op.create_index("ix_entidades_tribunal", "entidades", [sa.text(TRIBUNAL), "entidade"])
    op.create_index("ix_entidades_novidade", "entidades", ["entidade", "ultimo_evento"])


def downgrade() -> None:
    op.drop_index("ix_entidades_novidade", "entidades")
    op.drop_index("ix_entidades_tribunal", "entidades")
    op.drop_index("ix_entidades_audiencia", "entidades")
    op.drop_index("ix_entidades_com_conflito", "entidades")
    op.create_index("ix_entidades_conflitos", "entidades", ["conflitos"])
