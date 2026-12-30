"""O que aconteceu no processo, sem ruído: cada fato uma vez, na ordem do tempo (D-335).

A mesma decisão chega três vezes: no andamento, no indicador e na publicação. Aqui ela é uma linha,
com a data em que foi publicada. Expediente, petição solta, prazo decorrido e audiência que foi
remarcada ficam de fora: quem precisar deles lê a ficha completa.
"""

from __future__ import annotations

import re
from typing import Any

from . import atos
from .acentos import so_palavras
from .trajeto import ESTADOS, RESULTADO, REVISTA, VENCEDOR, mais_dias

MAXIMO = 12
_JULGAMENTO, _DECISAO, _AUDIENCIA, _PARTE, _PASSO = (
    "julgamento",
    "decisao",
    "audiencia",
    "parte",
    "andamento",
)
TIPOS = (_JULGAMENTO, _DECISAO, _AUDIENCIA, _PARTE, _PASSO)
_PROVA = 80  # caracteres: dois fatos do dia com o mesmo começo de trecho são um só
_PUBLICA_ATE = 45  # dias entre a decisão e o diário
_HOMOLOGA_ATE = 90  # dias entre o projeto de sentença e a homologação dele

_DO_JULGAMENTO = {
    "mérito": "Sentença: {}",
    "sem mérito": "Processo extinto sem julgamento do mérito",
    "acordo": "Acordo homologado",
    "recurso": "Recurso {}",
    "embargos de declaração": "Embargos de declaração {}",
    "impugnação ao cumprimento": "Defesa do devedor {}",
    "extinção da execução": "Cobrança encerrada",
    "outro": "Sentença, e o andamento não diz o resultado",
}
_MARCO_DE_JULGAMENTO = {"sentença", "extinção", "acórdão", "acordo homologado"}
# O indicador e o marco que contam o mesmo fato: com o marco, o indicador sobra.
_MESMO_FATO = {
    "alvara": "alvará",
    "arquivamento": "arquivamento",
    "cumprimento_sentenca": "início do cumprimento",
    "recurso": "recurso",
    "suspensao": "suspensão",
    "transito_em_julgado": "trânsito em julgado",
}
_FORA = {
    *ESTADOS,
    *(RESULTADO, REVISTA, VENCEDOR),
    # contados pelos julgamentos e pelas audiências
    *("recurso_julgado", "embargos_declaracao", "impugnacao_cumprimento", "execucao_extinta"),
    "audiencia",
    # expediente
    *("peticao_de", "prazo_decorrido"),
    # estão em ``valores``
    *("valor_acordo", "valor_condenacao", "valor_execucao"),
}
_DE_PESO = {"sentenca": _JULGAMENTO, "acordao": _JULGAMENTO, "decisao": _DECISAO}
_VAZIO = re.compile(
    r"^(?:proferid[ao]s? )?(?:outras decisoes|outras decisoes nao especificadas|decisao"
    r"|decisao interlocutoria(?: de merito)?|decisao despacho|despacho decisao)$"
)
# Onde o juiz começa a decidir: antes disso o trecho traz cabeçalho e meio de frase.
_DISPOSITIVO = re.compile(
    r"\b(?:(?:ante|diante|em face|pelo|isto|isso|assim|do)\s+(?:d?o\s+)?(?:que\s+)?)?"
    r"(?:exposto|posto)\b|\b(?:in)?(?:defiro|concedo)\b|\bjulgo\b|\bhomologo\b",
    re.IGNORECASE,
)
_NUMERO = re.compile(r"\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}")


def _frase(texto: str) -> str:
    return texto[:1].upper() + texto[1:]


def _trecho(texto: Any, cortado: bool = False) -> str:
    """O que se lê sem estranhar. ``cortado``: veio de um texto maior, e começa no meio."""
    limpo = " ".join(str(texto or "").split())
    if not cortado or not limpo:
        return limpo
    if m := _DISPOSITIVO.search(limpo):
        return ("…" if m.start() else "") + limpo[m.start() :]
    return "…" + limpo.lstrip("…").partition(" ")[2]


def _dia(valor: Any) -> str:
    return str(valor or "")[:10]


def _dos_marcos(c: dict[str, Any], julgados: list[dict[str, Any]], tem_audiencias: bool) -> Any:
    recursos: dict[str, dict[str, Any]] = {}
    marcos = [m for m in c.get("marcos") or [] if m.get("data")]
    comecou = any(m["marco"] == "início do cumprimento" for m in marcos)
    for m in marcos:
        nome, dia, dito = str(m["marco"]), _dia(m["data"]), str(m.get("descricao") or "")
        if nome in _MARCO_DE_JULGAMENTO and any(
            mais_dias(j["data"], -5) <= dia <= mais_dias(j["data"], _HOMOLOGA_ATE) for j in julgados
        ):
            continue
        if (nome == "audiência" and tem_audiencias) or (
            nome == "cumprimento de sentença" and comecou
        ):
            continue
        if nome == "recurso" and (n := _NUMERO.search(dito)):
            # Cada passo do agravo vira um andamento aqui: vale a última notícia dele.
            numero = re.sub(r"\D", "", n[0])
            recursos[numero] = {"data": dia, "tipo": _PASSO, "o_que": "Recurso", "trecho": dito}
            continue
        tipo = (
            _JULGAMENTO
            if nome in _MARCO_DE_JULGAMENTO
            else {"decisão": _DECISAO, "audiência": _AUDIENCIA, "recurso": _PARTE}.get(nome, _PASSO)
        )
        yield {"data": dia, "tipo": tipo, "o_que": _frase(nome), "trecho": dito}
    yield from recursos.values()


def _dos_indicadores(c: dict[str, Any], reais: Any) -> Any:
    marcos = {m["marco"] for m in c.get("marcos") or []}
    for nome, i in (c.get("indicadores") or {}).items():
        if nome in _FORA or _MESMO_FATO.get(nome) in marcos or not i.get("data"):
            continue
        valor = i["valor"]
        if nome == "citacao" and valor == "deduzida":
            continue  # a contestação ou a sentença que a prova já está na lista
        o_que = "Aguardando sentença" if nome == "conclusos_julgamento" else nome.replace("_", " ")
        if valor is not True:
            o_que = o_que.replace("citacao", "citação") + f" {valor}"
        elif i.get("montante") is not None:
            o_que += f": {reais(i['montante'])}"
        yield {
            "data": _dia(i["data"]),
            "tipo": _DECISAO
            if nome in ("liminar", "gratuidade", "revelia_decretada", "bloqueio_judicial", "multa")
            else _PARTE
            if nome == "contestacao"
            else _PASSO,
            "o_que": _frase(o_que.replace("contestacao", "contestação")),
            "trecho": _trecho(i.get("evidencia"), i.get("lista") == "publicacoes"),
            "_nome": nome,
        }


def _das_audiencias(audiencias: list[dict[str, Any]], hoje: str) -> Any:
    ditos = {"realizada": "realizada", "nao_realizada": "não realizada"}
    for a in audiencias:
        if _dia(a["data"]) >= hoje:
            continue  # a marcada está em ``a_seguir``; a cancelada não aconteceu
        dito = ditos.get(a["situacao"])
        if a["situacao"] == "marcada":
            dito = "marcada, e nada diz se aconteceu"
        if dito:
            nome = f"Audiência de {a['tipo'].lower()}" if a.get("tipo") else "Audiência"
            yield {
                "data": _dia(a["data"]),
                "tipo": _AUDIENCIA,
                "o_que": f"{nome} {dito}",
                "trecho": a.get("trecho"),
            }


def _dos_julgamentos(julgados: list[dict[str, Any]]) -> Any:
    for j in julgados:
        dito = _DO_JULGAMENTO.get(j["especie"], _frase(j["especie"]) + ": {}")
        if j["resultado"] == "sentença anulada":
            dito = "Sentença anulada"
        yield {
            "data": j["data"],
            "tipo": _JULGAMENTO,
            "o_que": dito.format(j["resultado"]),
            "trecho": _trecho(j.get("evidencia"), j.get("lista") == "publicacoes"),
        }


def _sem_repetir(fatos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """O primeiro de cada fato fica: quem chama põe na frente quem diz mais."""
    saida: list[dict[str, Any]] = []
    for f in fatos:
        prova = so_palavras(str(f.get("trecho") or ""))[:_PROVA]
        no_dia = [s for s in saida if s["data"] == f["data"]]
        if any(s["o_que"] == f["o_que"] or (prova and s["_prova"] == prova) for s in no_dia):
            continue
        # "Decisão", sem dizer qual, perto de uma que diz: é a mesma.
        if f["o_que"] == "Decisão" and any(
            s["tipo"] in (_DECISAO, _JULGAMENTO)
            and s["o_que"] != "Decisão"
            and mais_dias(f["data"], -5) <= s["data"] <= mais_dias(f["data"], 5)
            for s in saida
        ):
            continue
        saida.append(f | {"_prova": prova})
    return saida


def _nada_diz(f: dict[str, Any]) -> bool:
    """“Decisão: outras decisões”: o trecho repete o nome, ou é o nome genérico da tabela."""
    dito = so_palavras(str(f.get("trecho") or ""))
    return not dito or dito == so_palavras(f["o_que"]) or bool(_VAZIO.match(dito))


def _publicar(fatos: list[dict[str, Any]], publicacoes: list[dict[str, Any]]) -> None:
    """A publicação completa a decisão que ela publica; sozinha, é um fato."""
    for p in sorted(publicacoes, key=lambda p: _dia(p.get("data_disponibilizacao"))):
        dia = _dia(p.get("data_disponibilizacao"))
        ato = atos.classificar(p)
        tipo = _DE_PESO.get(ato["tipo"])
        if not dia or (tipo is None and ato["tipo"] not in ("pauta", "edital")):
            continue
        trecho = _trecho(atos.o_que_decide(p) or ato["trecho"], cortado=True)
        dono = max(
            (
                f
                for f in fatos
                if tipo
                and f["tipo"] in (_DECISAO, _JULGAMENTO)
                and (tipo == _DECISAO or f["tipo"] == tipo)
                and "publicado_em" not in f
                and mais_dias(f["data"], -5) <= dia <= mais_dias(f["data"], _PUBLICA_ATE)
            ),
            key=lambda f: f["data"],
            default=None,
        )
        if dono is None:
            nome = _frase(atos.ATOS[ato["tipo"]])
            feito = "publicado" if ato["tipo"] in ("acordao", "edital") else "publicada"
            dono = {
                "data": dia,
                "tipo": tipo or _PASSO,
                "o_que": f"{nome} {feito}",
                "trecho": trecho,
            }
            fatos.append(dono)
        elif trecho and _nada_diz(dono):
            dono["trecho"] = trecho
        dono["publicado_em"] = dia


def montar(
    c: dict[str, Any], audiencias: list[dict[str, Any]], hoje: str, reais: Any
) -> list[dict[str, Any]]:
    """Do mais novo para o mais antigo: ``data``, ``tipo``, ``o_que``, ``trecho`` e, quando saiu no
    diário, ``publicado_em``. ``audiencias``: as da nota, com a situação de cada uma."""
    julgados = c.get("julgamentos") or []
    fatos = _sem_repetir(
        [
            *_dos_julgamentos(julgados),
            *_dos_indicadores(c, reais),
            *_das_audiencias(audiencias, hoje),
            *_dos_marcos(c, julgados, bool(audiencias)),
        ]
    )
    _publicar(fatos, (c.get("listas") or {}).get("publicacoes") or [])
    fatos.sort(key=lambda f: f["data"], reverse=True)
    # Quem já foi julgado não espera sentença, e a decisão antiga que não diz nada não ajuda.
    decisivo = next((f["data"] for f in fatos if f["tipo"] == _JULGAMENTO), "")
    saida: list[dict[str, Any]] = []
    for f in fatos:
        if f.get("_nome") == "conclusos_julgamento" and f["data"] <= decisivo:
            continue
        if f["o_que"] == "Distribuição":  # “distribuído por sorteio” não acrescenta
            f.pop("trecho", None)
        if vazio := _nada_diz(f):
            f.pop("trecho", None)
        if vazio and saida and f["o_que"] == "Decisão":
            continue
        saida.append({k: v for k, v in f.items() if not k.startswith("_") and v})
    return saida[:MAXIMO]
