"""Estados de um bruto e de um grupo de pendências (D-05).

::

    recebido ─> classificando ─> limpo        (publicou uma versão limpa nova)
                      │          sem_mudanca  (limpo igual ao último publicado: D-04)
                      │          superado     (limpo, mas uma captura mais nova já foi publicada)
                      └─> sem_script | falhou ─> (script novo ou classificação externa) ─> ...
    descartado: o curador decidiu que o item não tem informação (página de erro, captcha).
"""

from __future__ import annotations

RECEBIDO = "recebido"
CLASSIFICANDO = "classificando"
LIMPO = "limpo"
SEM_MUDANCA = "sem_mudanca"
SUPERADO = "superado"
SEM_SCRIPT = "sem_script"
FALHOU = "falhou"
DESCARTADO = "descartado"

PENDENTES = (SEM_SCRIPT, FALHOU)
TRATADOS = (LIMPO, SEM_MUDANCA, SUPERADO)
# Estados em que o corpo do bruto já não é necessário (retenção, D-05).
INCORPORADOS = (*TRATADOS, DESCARTADO)

GRUPO_ABERTO = "aberto"
GRUPO_RESOLVIDO = "resolvido"

# Motivos de pendência (coluna ``grupos.motivo`` e prefixo de ``brutos.erro``).
MOTIVOS = (
    "sem_script",
    "sem_schema",
    "ambiguo",
    "excecao",
    "timeout",
    "schema_invalido",
    "entidade_divergente",
    "implausivel",  # passou no schema, mas não faz sentido: quarentena (D-38)
    "cnj_invalido",  # dígito verificador não confere: não vira ficha (D-52)
)
