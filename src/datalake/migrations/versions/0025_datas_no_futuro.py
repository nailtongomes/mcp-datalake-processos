"""Captura com data no futuro volta a valer pela data em que chegou (D-193).

A captura mais nova vence: a que dizia ser de 2099 vencia todas as seguintes. Aqui a data errada
sai, a versão que ela publicou passa a contar do recebimento, e as capturas que perderam para ela
voltam à fila. Só dados: o esquema não muda.
"""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None
apaga = ("brutos.capturado_em", "entidades.regras_sha")  # a data errada, e o que refaz a ficha

FOLGA = 600


def upgrade() -> None:
    conn = op.get_bind()
    futuras = (
        "SELECT chave FROM brutos WHERE capturado_em > recebido_em + :folga "
        "UNION SELECT chave FROM limpos WHERE referencia_em > publicado_em + :folga"
    )
    chaves = list(conn.execute(sa.text(futuras), {"folga": FOLGA}).scalars())
    comandos = [
        # Consolidado com a data errada: ao subir, a ficha é refeita (regras de outra versão).
        "UPDATE entidades SET regras_sha = '' WHERE entidade IN "
        "(SELECT entidade FROM brutos WHERE chave = :chave)",
        "UPDATE limpos SET referencia_em = (SELECT recebido_em FROM brutos "
        "WHERE brutos.id = limpos.bruto_id) "
        "WHERE chave = :chave AND referencia_em > publicado_em + :folga",
        "UPDATE brutos SET capturado_em = NULL "
        "WHERE chave = :chave AND capturado_em > recebido_em + :folga",
        "UPDATE brutos SET estado = 'recebido' "
        "WHERE chave = :chave AND estado = 'superado' AND corpo_descartado_em IS NULL",
    ]
    for chave in chaves:
        for sql in comandos:
            op.execute(sa.text(sql).bindparams(chave=chave, **_folga(sql)))


def _folga(sql: str) -> dict[str, int]:
    return {"folga": FOLGA} if ":folga" in sql else {}


def downgrade() -> None:
    """A data errada não volta."""
