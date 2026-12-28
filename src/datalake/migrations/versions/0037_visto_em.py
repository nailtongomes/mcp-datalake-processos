"""Quando o tribunal foi visto pela última vez em cada captura (D-279)."""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("brutos", sa.Column("visto_em", sa.Float, nullable=True))
    # Da captura repetida só se sabe quando chegou. Dentro de uma remessa, quem repetiu foi a mesma
    # pasta, com o mesmo arquivo: vale a data dele.
    op.execute(
        "UPDATE brutos SET visto_em = CASE "
        "WHEN capturado_em IS NULL THEN ultimo_recebimento "
        "WHEN repeticoes > 0 AND historico = 0 AND envio IS NULL THEN ultimo_recebimento "
        "ELSE capturado_em END"
    )


def downgrade() -> None:
    op.drop_column("brutos", "visto_em")
