"""Índices do que o número do processo diz (D-319) e do que só tem o número (D-320).

Os dados não mudam. O texto é uma cópia do ``schema.py`` de hoje, que um teste confere: mudou uma sigla
ou um estado, é migration nova.
"""

import sqlalchemy as sa
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None

TRIBUNAL_DA_CAPA = "upper(json_extract(resumo, '$.campos.tribunal'))"
TRIBUNAL = (
    "coalesce(upper(json_extract(resumo, '$.campos.tribunal')), CASE WHEN entidade GLOB "
    "'[0-9][0-9][0-9][0-9][0-9][0-9][0-9]-*' AND length(entidade) = 25 THEN CASE "
    "substr(entidade, 17, 4) WHEN '1.00' THEN 'STF' WHEN '2.00' THEN 'CNJ' WHEN '3.00' THEN "
    "'STJ' WHEN '5.00' THEN 'TST' WHEN '6.00' THEN 'TSE' WHEN '7.00' THEN 'STM' WHEN '4.90' "
    "THEN 'CJF' WHEN '5.90' THEN 'CSJT' WHEN '4.01' THEN 'TRF1' WHEN '4.02' THEN 'TRF2' WHEN "
    "'4.03' THEN 'TRF3' WHEN '4.04' THEN 'TRF4' WHEN '4.05' THEN 'TRF5' WHEN '4.06' THEN "
    "'TRF6' WHEN '5.01' THEN 'TRT1' WHEN '5.02' THEN 'TRT2' WHEN '5.03' THEN 'TRT3' WHEN "
    "'5.04' THEN 'TRT4' WHEN '5.05' THEN 'TRT5' WHEN '5.06' THEN 'TRT6' WHEN '5.07' THEN "
    "'TRT7' WHEN '5.08' THEN 'TRT8' WHEN '5.09' THEN 'TRT9' WHEN '5.10' THEN 'TRT10' WHEN "
    "'5.11' THEN 'TRT11' WHEN '5.12' THEN 'TRT12' WHEN '5.13' THEN 'TRT13' WHEN '5.14' THEN "
    "'TRT14' WHEN '5.15' THEN 'TRT15' WHEN '5.16' THEN 'TRT16' WHEN '5.17' THEN 'TRT17' WHEN "
    "'5.18' THEN 'TRT18' WHEN '5.19' THEN 'TRT19' WHEN '5.20' THEN 'TRT20' WHEN '5.21' THEN "
    "'TRT21' WHEN '5.22' THEN 'TRT22' WHEN '5.23' THEN 'TRT23' WHEN '5.24' THEN 'TRT24' WHEN "
    "'6.01' THEN 'TRE-AC' WHEN '8.01' THEN 'TJAC' WHEN '6.02' THEN 'TRE-AL' WHEN '8.02' THEN "
    "'TJAL' WHEN '6.03' THEN 'TRE-AP' WHEN '8.03' THEN 'TJAP' WHEN '6.04' THEN 'TRE-AM' WHEN "
    "'8.04' THEN 'TJAM' WHEN '6.05' THEN 'TRE-BA' WHEN '8.05' THEN 'TJBA' WHEN '6.06' THEN "
    "'TRE-CE' WHEN '8.06' THEN 'TJCE' WHEN '6.07' THEN 'TRE-DF' WHEN '8.07' THEN 'TJDFT' WHEN"
    " '6.08' THEN 'TRE-ES' WHEN '8.08' THEN 'TJES' WHEN '6.09' THEN 'TRE-GO' WHEN '8.09' THEN"
    " 'TJGO' WHEN '6.10' THEN 'TRE-MA' WHEN '8.10' THEN 'TJMA' WHEN '6.11' THEN 'TRE-MT' WHEN"
    " '8.11' THEN 'TJMT' WHEN '6.12' THEN 'TRE-MS' WHEN '8.12' THEN 'TJMS' WHEN '6.13' THEN "
    "'TRE-MG' WHEN '8.13' THEN 'TJMG' WHEN '6.14' THEN 'TRE-PA' WHEN '8.14' THEN 'TJPA' WHEN "
    "'6.15' THEN 'TRE-PB' WHEN '8.15' THEN 'TJPB' WHEN '6.16' THEN 'TRE-PR' WHEN '8.16' THEN "
    "'TJPR' WHEN '6.17' THEN 'TRE-PE' WHEN '8.17' THEN 'TJPE' WHEN '6.18' THEN 'TRE-PI' WHEN "
    "'8.18' THEN 'TJPI' WHEN '6.19' THEN 'TRE-RJ' WHEN '8.19' THEN 'TJRJ' WHEN '6.20' THEN "
    "'TRE-RN' WHEN '8.20' THEN 'TJRN' WHEN '6.21' THEN 'TRE-RS' WHEN '8.21' THEN 'TJRS' WHEN "
    "'6.22' THEN 'TRE-RO' WHEN '8.22' THEN 'TJRO' WHEN '6.23' THEN 'TRE-RR' WHEN '8.23' THEN "
    "'TJRR' WHEN '6.24' THEN 'TRE-SC' WHEN '8.24' THEN 'TJSC' WHEN '6.25' THEN 'TRE-SE' WHEN "
    "'8.25' THEN 'TJSE' WHEN '6.26' THEN 'TRE-SP' WHEN '8.26' THEN 'TJSP' WHEN '6.27' THEN "
    "'TRE-TO' WHEN '8.27' THEN 'TJTO' WHEN '9.13' THEN 'TJMMG' WHEN '9.21' THEN 'TJMRS' WHEN "
    "'9.26' THEN 'TJMSP' END END)"
)
UF = (
    "CASE WHEN entidade GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9]-*' AND length(entidade) = "
    "25 THEN CASE WHEN substr(entidade, 17, 4) GLOB '4.0[1-5]' THEN CASE substr(entidade, 22,"
    " 2) WHEN '30' THEN 'AC' WHEN '31' THEN 'AP' WHEN '32' THEN 'AM' WHEN '33' THEN 'BA' WHEN"
    " '34' THEN 'DF' WHEN '35' THEN 'GO' WHEN '36' THEN 'MT' WHEN '37' THEN 'MA' WHEN '38' "
    "THEN 'MG' WHEN '39' THEN 'PA' WHEN '40' THEN 'PI' WHEN '41' THEN 'RO' WHEN '42' THEN "
    "'RR' WHEN '43' THEN 'TO' WHEN '50' THEN 'ES' WHEN '51' THEN 'RJ' WHEN '60' THEN 'MS' "
    "WHEN '61' THEN 'SP' WHEN '62' THEN 'MS' WHEN '63' THEN 'SP' WHEN '70' THEN 'PR' WHEN "
    "'71' THEN 'RS' WHEN '72' THEN 'SC' WHEN '80' THEN 'AL' WHEN '81' THEN 'CE' WHEN '82' "
    "THEN 'PB' WHEN '83' THEN 'PE' WHEN '84' THEN 'RN' WHEN '85' THEN 'SE' END ELSE CASE "
    "substr(entidade, 17, 4) WHEN '4.06' THEN 'MG' WHEN '5.01' THEN 'RJ' WHEN '5.02' THEN "
    "'SP' WHEN '5.03' THEN 'MG' WHEN '5.04' THEN 'RS' WHEN '5.05' THEN 'BA' WHEN '5.06' THEN "
    "'PE' WHEN '5.07' THEN 'CE' WHEN '5.08' THEN 'PA ou AP' WHEN '5.09' THEN 'PR' WHEN '5.10'"
    " THEN 'DF ou TO' WHEN '5.11' THEN 'AM ou RR' WHEN '5.12' THEN 'SC' WHEN '5.13' THEN 'PB'"
    " WHEN '5.14' THEN 'RO ou AC' WHEN '5.15' THEN 'SP' WHEN '5.16' THEN 'MA' WHEN '5.17' "
    "THEN 'ES' WHEN '5.18' THEN 'GO' WHEN '5.19' THEN 'AL' WHEN '5.20' THEN 'SE' WHEN '5.21' "
    "THEN 'RN' WHEN '5.22' THEN 'PI' WHEN '5.23' THEN 'MT' WHEN '5.24' THEN 'MS' WHEN '6.01' "
    "THEN 'AC' WHEN '8.01' THEN 'AC' WHEN '9.01' THEN 'AC' WHEN '6.02' THEN 'AL' WHEN '8.02' "
    "THEN 'AL' WHEN '9.02' THEN 'AL' WHEN '6.03' THEN 'AP' WHEN '8.03' THEN 'AP' WHEN '9.03' "
    "THEN 'AP' WHEN '6.04' THEN 'AM' WHEN '8.04' THEN 'AM' WHEN '9.04' THEN 'AM' WHEN '6.05' "
    "THEN 'BA' WHEN '8.05' THEN 'BA' WHEN '9.05' THEN 'BA' WHEN '6.06' THEN 'CE' WHEN '8.06' "
    "THEN 'CE' WHEN '9.06' THEN 'CE' WHEN '6.07' THEN 'DF' WHEN '8.07' THEN 'DF' WHEN '9.07' "
    "THEN 'DF' WHEN '6.08' THEN 'ES' WHEN '8.08' THEN 'ES' WHEN '9.08' THEN 'ES' WHEN '6.09' "
    "THEN 'GO' WHEN '8.09' THEN 'GO' WHEN '9.09' THEN 'GO' WHEN '6.10' THEN 'MA' WHEN '8.10' "
    "THEN 'MA' WHEN '9.10' THEN 'MA' WHEN '6.11' THEN 'MT' WHEN '8.11' THEN 'MT' WHEN '9.11' "
    "THEN 'MT' WHEN '6.12' THEN 'MS' WHEN '8.12' THEN 'MS' WHEN '9.12' THEN 'MS' WHEN '6.13' "
    "THEN 'MG' WHEN '8.13' THEN 'MG' WHEN '9.13' THEN 'MG' WHEN '6.14' THEN 'PA' WHEN '8.14' "
    "THEN 'PA' WHEN '9.14' THEN 'PA' WHEN '6.15' THEN 'PB' WHEN '8.15' THEN 'PB' WHEN '9.15' "
    "THEN 'PB' WHEN '6.16' THEN 'PR' WHEN '8.16' THEN 'PR' WHEN '9.16' THEN 'PR' WHEN '6.17' "
    "THEN 'PE' WHEN '8.17' THEN 'PE' WHEN '9.17' THEN 'PE' WHEN '6.18' THEN 'PI' WHEN '8.18' "
    "THEN 'PI' WHEN '9.18' THEN 'PI' WHEN '6.19' THEN 'RJ' WHEN '8.19' THEN 'RJ' WHEN '9.19' "
    "THEN 'RJ' WHEN '6.20' THEN 'RN' WHEN '8.20' THEN 'RN' WHEN '9.20' THEN 'RN' WHEN '6.21' "
    "THEN 'RS' WHEN '8.21' THEN 'RS' WHEN '9.21' THEN 'RS' WHEN '6.22' THEN 'RO' WHEN '8.22' "
    "THEN 'RO' WHEN '9.22' THEN 'RO' WHEN '6.23' THEN 'RR' WHEN '8.23' THEN 'RR' WHEN '9.23' "
    "THEN 'RR' WHEN '6.24' THEN 'SC' WHEN '8.24' THEN 'SC' WHEN '9.24' THEN 'SC' WHEN '6.25' "
    "THEN 'SE' WHEN '8.25' THEN 'SE' WHEN '9.25' THEN 'SE' WHEN '6.26' THEN 'SP' WHEN '8.26' "
    "THEN 'SP' WHEN '9.26' THEN 'SP' WHEN '6.27' THEN 'TO' WHEN '8.27' THEN 'TO' WHEN '9.27' "
    "THEN 'TO' END END END"
)
SO_NUMERO = (
    "(json_remove(json_extract(resumo, '$.campos'), '$.numero', '$.tribunal') = '{}' AND "
    "json_array_length(resumo, '$.partes') = 0 AND ultimo_evento IS NULL)"
)


def upgrade() -> None:
    op.drop_index("ix_entidades_tribunal", "entidades")
    op.create_index("ix_entidades_tribunal", "entidades", [sa.text(TRIBUNAL), "entidade"])
    op.create_index("ix_entidades_uf", "entidades", [sa.text(UF), "entidade"])
    op.create_index(
        "ix_entidades_so_numero", "entidades", ["entidade"], sqlite_where=sa.text(SO_NUMERO)
    )


def downgrade() -> None:
    op.drop_index("ix_entidades_so_numero", "entidades")
    op.drop_index("ix_entidades_uf", "entidades")
    op.drop_index("ix_entidades_tribunal", "entidades")
    op.create_index("ix_entidades_tribunal", "entidades", [sa.text(TRIBUNAL_DA_CAPA), "entidade"])
