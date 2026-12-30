"""O que um software de gestão precisa ler, e só: o que a publicação é e como está o processo.

``ler_publicacao`` classifica uma publicação sozinha (D-308). ``ficha_objetiva`` é a ficha resumida,
que cabe numa tela (D-309, D-335): onde o processo está, quem ganhou, o que pede ação, o que já
aconteceu e o que falta. O texto das publicações não volta, só o trecho em que se decide.
"""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import atos, audiencias, historico, prazos, trajeto
from .biblioteca import Biblioteca
from .consolidacao import CANCELADAS, indicadores_da_publicacao
from .ficha import ROTULOS
from .numero import tribunal as tribunal_do_numero

TRECHO = 240
PARTES = 10
ADVOGADOS = 3
VALORES = 8
PASSOS = 8
JULGAMENTOS = 6
_DO_JULGAMENTO = ("data", "especie", "resultado", "fase", "instancia")
PRAZOS_RECENTES = 60  # dias: o vencimento não é calculado (D-157), só se deixa de mostrar o velho
LIGADOS = 5


def _curto(texto: Any, limite: int = TRECHO) -> str | None:
    limpo = " ".join(str(texto or "").split())
    if len(limpo) <= limite:
        return limpo or None
    return limpo[:limite].rsplit(" ", 1)[0] + "…"


def _sem_vazio(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def reais(valor: Any) -> str:
    inteiro, centavos = f"{float(valor):,.2f}".split(".")
    return f"R$ {inteiro.replace(',', '.')},{centavos}"


def _audiencia(a: dict[str, Any]) -> dict[str, Any]:
    campos = ("data", "hora", "situacao", "tipo", "modo", "local", "link", "era", "para")
    return _sem_vazio({**{k: a.get(k) for k in campos}, "trecho": _curto(a.get("trecho"))})


def ler_publicacao(publicacao: dict[str, Any], bib: Biblioteca, numero: str) -> dict[str, Any]:
    """Ato, prazo e para quem, audiência e resultado, cada um com o trecho de onde saiu.

    A cancelada só diz o ato: prazo e resultado dela não valem."""
    ato = atos.classificar(publicacao)
    lida: dict[str, Any] = {"ato": {**ato, "trecho": _curto(ato["trecho"])}}
    if publicacao.get("cancelada"):
        return {**lida, "prazos": [], "audiencias": [], "indicadores": {}}
    achados = indicadores_da_publicacao(publicacao, bib, numero)
    return {
        **lida,
        "prazos": [
            {k: _curto(p[k]) if k == "trecho" else p[k] for k in ("prazo", "para", "trecho")}
            for p in prazos.achar(publicacao.get("texto"))[:4]
        ],
        "audiencias": [_audiencia(a) for a in audiencias.montar([], [publicacao], guardar=4)],
        "indicadores": {
            nome: _sem_vazio(
                {
                    "valor": i["valor"],
                    "montante": i.get("montante"),
                    "trecho": _curto(i.get("evidencia")),
                }
            )
            for nome, i in achados.items()
        },
    }


def _prazos(intimacoes: list[dict[str, Any]], hoje: date) -> list[dict[str, Any]]:
    """Os que ainda podem estar correndo, cada um uma vez: a mesma decisão intima os dois lados.

    O vencimento é conta de quem advoga (D-157). Aqui só sai o que passou com folga: o dobro dos
    dias escritos, que cobre dias úteis e feriado."""
    saida: dict[tuple[Any, ...], dict[str, Any]] = {}
    for i in intimacoes:
        dia = str(i["data"] or "")[:10]
        for p in i["prazos"]:
            em_dias = p.get("unidade") == "dias" and p.get("quantidade")
            limite = min(PRAZOS_RECENTES, 2 * p["quantidade"] + 7) if em_dias else PRAZOS_RECENTES
            if dia >= (hoje - timedelta(days=limite)).isoformat():
                saida.setdefault(
                    (dia, p["prazo"], p["para"], p["trecho"]),
                    {
                        "publicado_em": i["data"],
                        **{k: p[k] for k in ("prazo", "para")},
                        "trecho": _curto(p["trecho"]),
                    },
                )
    return list(saida.values())[:5]


def _valores(c: dict[str, Any]) -> list[dict[str, Any]]:
    """Cada quantia uma vez, com o nome que se usa no dia a dia."""
    saida: dict[tuple[str, float], dict[str, Any]] = {}
    for f in c.get("financeiro") or []:
        nome = ROTULOS.get(f["item"], str(f["item"]).replace("_", " ").capitalize())
        saida.setdefault(
            (nome, f["valor"]),
            _sem_vazio({"o_que": nome, "valor": f["valor"], "data": str(f.get("data") or "")[:10]}),
        )
    return list(saida.values())[:VALORES]


def _caminho(c: dict[str, Any]) -> list[dict[str, Any]]:
    """As etapas por que passou, com a data: a primeira e as mais novas."""
    passos = [
        _sem_vazio(
            {
                "etapa": trajeto.fase_em_palavras(p.get("fase"), p.get("situacao")),
                "desde": p.get("desde") and str(p["desde"])[:10],
            }
        )
        for p in c.get("caminho") or []
    ]
    return passos if len(passos) <= PASSOS else [passos[0], *passos[1 - PASSOS :]]


def _parte(p: dict[str, Any]) -> dict[str, Any]:
    return _sem_vazio(
        {
            "nome": _curto(p.get("nome"), 120),
            "polo": p.get("polo"),
            "papel": p.get("papel"),
            "advogados": [
                _sem_vazio({"nome": a.get("nome"), "oab": a.get("oab")})
                for a in (p.get("advogados") or [])[:ADVOGADOS]
            ],
        }
    )


def ficha_objetiva(
    nota: dict[str, Any], agora: float | None = None, em_nome_de: dict[str, Any] | None = None
) -> dict[str, Any]:
    """A nota de ``consultas.nota_entidade`` em poucos KB. Não usa o que a nota não traz: serve
    também à ficha prevista, que não passou pela base. ``em_nome_de``: o resultado visto do lado de
    quem perguntou (``carteira.na_ficha``)."""
    hoje = datetime.fromtimestamp(time.time() if agora is None else agora, UTC).date()
    # Um dia de folga: em UTC, a noite daqui já é amanhã.
    ontem = (hoje - timedelta(days=1)).isoformat()
    c = nota["consolidado"]
    listas = c.get("listas", {})
    indicadores = c.get("indicadores", {})

    def campo(nome: str) -> Any:
        valor = (c["campos"].get(nome) or {}).get("valor")
        return _curto(valor) if isinstance(valor, str) else valor

    def indicador(nome: str) -> Any:
        return (indicadores.get(nome) or {}).get("valor")

    onde = c.get("tramitacao") or {}
    movimentos, publicacoes = listas.get("movimentos", []), listas.get("publicacoes", [])
    ultimo = max(
        [("andamento", str(m.get("data_hora") or ""), m.get("descricao")) for m in movimentos[-1:]]
        + [
            ("publicacao", str(p.get("data_disponibilizacao") or ""), None)
            for p in publicacoes[-1:]
        ],
        key=lambda x: x[1][:10],
        default=None,
    )
    if ultimo and ultimo[0] == "publicacao":
        nome_do_ato = atos.ATOS[atos.classificar(publicacoes[-1])["tipo"]]
        ultimo = (*ultimo[:2], f"publicação de {nome_do_ato}" if nome_do_ato != "outro" else None)
    partes = sorted(
        listas.get("partes", []),
        key=lambda p: {"ativo": 0, "passivo": 1}.get(str(p.get("polo")), 2),
    )
    confianca = nota.get("confianca") or {}
    ganhou = trajeto.quem_ganhou(c)
    return {
        "numero": nota["entidade"],
        **_sem_vazio(
            {
                "tribunal": campo("tribunal") or tribunal_do_numero(nota["entidade"]),
                "classe": campo("classe"),
                "classe_original": ((c.get("classes") or {}).get("original") or {}).get("nome"),
                "classe_desatualizada": (c.get("classes") or {}).get("desatualizada"),
                "orgao_julgador": campo("orgao_julgador"),
                "comarca": campo("comarca"),
                "magistrado": campo("magistrado"),
                "valor_causa": campo("valor_causa"),
                "distribuido_em": campo("data_distribuicao"),
            }
        ),
        "situacao": _sem_vazio(
            {
                "fase": indicador("fase"),
                "situacao": indicador("situacao"),
                "resultado": trajeto.em_palavras(c),
                "desfecho": indicador("desfecho"),
                "sentenca_revista": indicador("sentenca_revista"),
                "sistema": onde.get("nome"),
                "instancia": onde.get("instancia"),
                "certeza": onde.get("certeza"),
                "ultimo": _sem_vazio(
                    {"data": ultimo[1][:10], "tipo": ultimo[0], "o_que": _curto(ultimo[2])}
                )
                if ultimo
                else None,
            }
        ),
        "ganhou": ganhou and ganhou | {"trecho": _curto(ganhou["trecho"])},
        **({"em_nome_de": em_nome_de} if em_nome_de else {}),
        "a_seguir": {
            # O que está escrito e quando saiu; o vencimento é conta de quem advoga (D-157).
            "prazos": _prazos(nota.get("intimacoes", []), hoje),
            "audiencias": [
                _audiencia(a)
                for a in reversed(nota.get("audiencias", []))
                if a["data"] >= ontem and a["situacao"] == "marcada"
            ][:3],
        },
        "esperar": nota.get("esperar"),
        "julgamentos": [
            {k: v for k, v in j.items() if k in _DO_JULGAMENTO}
            for j in reversed((c.get("julgamentos") or [])[-JULGAMENTOS:])
        ],
        "caminho": _caminho(c),
        "historico": [
            f | ({"trecho": _curto(f["trecho"])} if "trecho" in f else {})
            for f in historico.montar(c, nota.get("audiencias", []), hoje.isoformat(), reais)
        ],
        "valores": _valores(c),
        "indicadores": {
            nome: _sem_vazio({k: i.get(k) for k in ("valor", "montante", "data")})
            for nome, i in indicadores.items()
        },
        "partes": [_parte(p) for p in partes[:PARTES]],
        "ligados": [
            _sem_vazio({k: x.get(k) for k in ("numero", "relacao", "certeza")})
            for x in nota.get("ligados", [])[:LIGADOS]
        ],
        "totais": {
            "andamentos": len(movimentos),
            "publicacoes": len(publicacoes),
            "publicacoes_canceladas": len(listas.get(CANCELADAS, [])),
            "documentos": len(listas.get("documentos", [])),
            "partes": len(partes),
        },
        "falta": [f["codigo"] for f in nota.get("falta", [])],
        "discordam": [x["campo"] for x in c.get("conflitos", [])],
        "confianca": {k: confianca[k] for k in ("situacao", "motivos") if k in confianca} or None,
    }
