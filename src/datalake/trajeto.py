"""O caminho do processo: o que foi julgado, em que fase está e se está parado (D-330 a D-332).

Tudo sai dos andamentos e das publicações, na ordem do tempo, por passos declarados no pacote: o
motor não conhece direito. Cada fato leva a data e o trecho de onde saiu.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta
from typing import Any, NamedTuple

from .acentos import so_palavras
from .biblioteca import NO_TRIBUNAL, Biblioteca, Classe, Estado, Julgamentos, Vencedor
from .tramitacao import CONFIRMADA, INSTANCIA, NIVEL, nivel_do_codigo

DIARIO = "publicacoes"  # chega depois do fato: completa os andamentos, e não reabre o processo
_IGUAIS = 90  # dias: projeto de sentença e homologação dizem o mesmo resultado
_FOLGA = 5  # dias: o diário pode sair um pouco antes do andamento
RESULTADO = "desfecho"
REVISTA = "sentenca_revista"
VENCEDOR = "vencedor"
A_CONFERIR = "a conferir"
ARQUIVADO, RECURSAL, SENTENCIADO = "Arquivado", "Recursal", "Sentenciado"
DE_VOLTA = "De volta do recurso"
MUDARAM = ("reformada", "reformada em parte", "anulada")
_NOME = 5  # letras: nome curto demais aparece dentro de qualquer frase
_DEPOIS = "indicador:"


class Evento(NamedTuple):
    data: str
    nome: str
    evidencia: str
    lista: str

    @property
    def nomes(self) -> set[str]:
        """Com o valor (``indicador:recurso_julgado=sentença anulada``) e sem ele."""
        base, _, resto = self.nome.partition("=")
        return {self.nome, base + (NO_TRIBUNAL if resto.endswith(NO_TRIBUNAL) else "")}


def nivel(item: dict[str, Any]) -> int | None:
    """1, 2 ou 3 (tribunal superior): do andamento ou, sem isso, do nome da fonte."""
    if grau := NIVEL.get(str(item.get("grau") or "")):
        return grau
    return next((n for f in item.get("fontes") or [] if (n := nivel_do_codigo(f))), None)


# --- Julgamentos ------------------------------------------------------------------------------


def mais_dias(texto: str, dias: int) -> str:
    try:
        return (date.fromisoformat(texto[:10]) + timedelta(days=dias)).isoformat()
    except ValueError:
        return texto[:10]


def julgamentos(
    achados: dict[str, list[dict[str, Any]]],
    marcos: list[dict[str, Any]],
    cfg: Julgamentos,
) -> list[dict[str, Any]]:
    """Cada julgamento uma vez, do mais antigo ao mais novo.

    ``achados``: tudo o que as regras leram, por indicador. O que só o diário diz entra quando
    nenhum andamento do mesmo tipo o acompanha."""
    saida: list[dict[str, Any]] = []
    for indicador, especies in cfg.especies.items():
        lidos = sorted(
            (a for a in achados.get(indicador, []) if a["data"]),
            key=lambda a: (a["data"][:10], a["_ordem"]),
        )
        dos_andamentos = [a["data"][:10] for a in lidos if a["lista"] != DIARIO]
        for a in lidos:
            dia = a["data"][:10]
            if a["lista"] == DIARIO and any(
                mais_dias(dia, -_IGUAIS) <= d <= mais_dias(dia, _FOLGA) for d in dos_andamentos
            ):
                continue
            perto = mais_dias(dia, -_IGUAIS) if indicador == RESULTADO else dia
            if any(
                j["_indicador"] == indicador and j["_valor"] == a["valor"] and j["data"] >= perto
                for j in saida
            ):
                continue
            saida.append(
                {
                    "data": dia,
                    "especie": especies.get(str(a["valor"]), especies.get("", indicador)),
                    "resultado": cfg.resultado if a["valor"] is True else a["valor"],
                    "evidencia": a["evidencia"],
                    "lista": a["lista"],
                    "_indicador": indicador,
                    "_valor": a["valor"],
                    "_nivel": a.get("nivel"),
                    "_grau": a.get("grau"),
                    "_hora": a["data"],
                    "_ordem": a["_ordem"],
                    "_inferido": a["_inferido"],
                }
            )
    # Houve sentença e o andamento não diz o resultado: melhor dizer isso do que calar.
    sentencas = [j["data"] for j in saida if j["_indicador"] == RESULTADO]
    for m in marcos:
        dia = str(m.get("data") or "")[:10]
        if m["marco"] not in cfg.sem_resultado or not dia or (nivel(m) or 1) > 1:
            continue
        if any(mais_dias(dia, -_IGUAIS) <= d <= mais_dias(dia, _IGUAIS) for d in sentencas) or any(
            j["evidencia"] in m["descricao"] for j in saida if j["data"] == dia
        ):
            continue
        sentencas.append(dia)
        saida.append(
            {
                "data": dia,
                "especie": cfg.outra,
                "resultado": cfg.outro,
                "evidencia": m["descricao"],
                "lista": "movimentos",
                "_indicador": "",
                "_valor": None,
                "_nivel": nivel(m),
                "_grau": m.get("grau"),
                "_hora": str(m["data"]),
            }
        )
    return sorted(saida, key=lambda j: j["_hora"])


def publicos(feitos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """O que vai para a ficha: sem o que só serve à conta, e com a instância por extenso."""
    saida = []
    for j in feitos:
        onde = INSTANCIA.get(str(j["_grau"] or "")) or {2: "2º grau", 3: "tribunal superior"}.get(
            j["_nivel"] or 0
        )
        saida.append(
            {
                "data": j["data"],
                "especie": j["especie"],
                "resultado": j["resultado"],
                "fase": j["fase"],
                **({"instancia": onde} if onde else {}),
                "evidencia": j["evidencia"],
                "lista": j["lista"],
            }
        )
    return saida


def _ultima(sentencas: list[dict[str, Any]]) -> dict[str, Any]:
    """A mais nova; duas no mesmo dia, vale a da regra de cima."""
    dia = sentencas[-1]["data"]
    ultima: dict[str, Any] = min(
        (j for j in sentencas if j["data"] == dia), key=lambda j: j["_ordem"]
    )
    return ultima


def resultado(
    feitos: list[dict[str, Any]], cfg: Julgamentos, execucao_desde: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """A última sentença e o que o tribunal fez com ela.

    A extinção no cumprimento não troca o resultado da ação; o acordo, sim. O andamento diz que o
    recurso foi provido, e não a favor de quem: ``sentenca_revista`` é à parte, e ``vencedor`` diz
    quem ganhou."""
    das_acoes = [j for j in feitos if j["_indicador"] == RESULTADO]
    # "Extinto o processo" no tribunal é o fim do recurso, quando houve sentença na origem.
    das_acoes = [j for j in das_acoes if (j["_nivel"] or 1) == 1] or das_acoes
    antes = [
        j
        for j in das_acoes
        if not execucao_desde or j["data"] < execucao_desde[:10] or j["_valor"] in cfg.encerra
    ]
    if not das_acoes:
        return None, None
    ultima = _ultima(antes or das_acoes)
    if ultima["_valor"] in cfg.nao_troca:
        # Extinto depois que o tribunal julgou o mérito: acabou o processo, e não a condenação.
        for j in reversed(antes or das_acoes):
            if j["_valor"] in cfg.nao_troca:
                continue
            if any(
                j["data"] <= r["data"] < ultima["data"]
                and cfg.revisao.get(r["_indicador"], {}).get(str(r["_valor"])) in cfg.confirma
                for r in feitos
            ):
                ultima = j
            break
    sentenca = {
        "valor": ultima["_valor"],
        "data": ultima["_hora"],
        "evidencia": ultima["evidencia"],
        "lista": ultima["lista"],
        "ocorrencias": len(das_acoes),
        **({"inferido": True} if ultima["_inferido"] else {}),
    }
    outras = [j["data"] for j in das_acoes if j["_valor"] != ultima["_valor"]]
    if outras:
        sentenca["primeira"] = outras[0]
    revista: dict[str, Any] | None = None
    for valor in cfg.revisao_ordem:  # a reforma vale mais que a confirmação que veio depois
        for j in feitos:
            if (
                j["data"] >= ultima["data"]
                and cfg.revisao.get(j["_indicador"], {}).get(str(j["_valor"])) == valor
                and not cfg.revisao_ignora.search(j["evidencia"].lower())
            ):
                revista = {
                    "valor": valor,
                    "data": j["_hora"],
                    "evidencia": j["evidencia"],
                    "lista": j["lista"],
                    "ocorrencias": 1,
                    **({"inferido": True} if j["_inferido"] else {}),
                }
        if revista:
            break
    return sentenca, revista


def _quem_recorreu(evidencia: str, partes: list[dict[str, Any]], cfg: Vencedor) -> str:
    """O lado de quem recorreu, pelo que o andamento diz ou pelo nome da parte. Vazio: não se sabe,
    ou os dois lados aparecem."""
    dito = f" {so_palavras(evidencia)} "
    lados = {lado for lado, padrao in cfg.quem_recorreu if padrao.search(dito)}
    for p in partes:
        nome = so_palavras(p.get("nome") or "")
        if len(nome) < _NOME or cfg.papel_de_recurso.search(so_palavras(p.get("papel") or "")):
            continue
        if (lado := cfg.lados.get(str(p.get("polo")))) and f" {nome} " in dito:
            lados.add(lado)
    return lados.pop() if len(lados) == 1 else ""


def vencedor(
    feitos: list[dict[str, Any]],
    sentenca: dict[str, Any] | None,
    partes: list[dict[str, Any]],
    cfg: Julgamentos,
    execucao_desde: str = "",
) -> dict[str, Any] | None:
    """A quem o processo deu razão até aqui: a sentença e, por cima dela, cada recurso provido.

    Quem perdeu tudo é quem tinha por que recorrer. Fora isso, sem saber de quem era o recurso, o
    resultado é ``a conferir``: chutar seria pior que não dizer (D-334). Também quando o pedido foi
    negado e mesmo assim começou a cobrança: ou são os honorários, ou o andamento da sentença falava
    de outra coisa."""
    regra = cfg.vencedor
    if regra is None or sentenca is None:
        return None
    quem = regra.sentenca.get(str(sentenca["valor"]))
    if quem is None:
        return None
    base = sentenca
    deduzido, recorreu = False, ""
    providos: list[tuple[dict[str, Any], str, str]] = []
    for j in feitos:
        if (
            j["_indicador"] != regra.recurso
            or j["data"] < sentenca["data"][:10]
            or cfg.revisao_ignora.search(j["evidencia"].lower())
        ):
            continue
        fez = cfg.revisao.get(j["_indicador"], {}).get(str(j["_valor"]), "")
        if fez == regra.anula:
            quem, base, providos = regra.ninguem, j, []
            break
        if fez in regra.recursos:
            providos.append((j, fez, _quem_recorreu(j["evidencia"], partes, regra)))
    # O mesmo julgamento volta em outro andamento: conta uma vez em cada tribunal, e vale o que
    # diz de quem era o recurso.
    com_lado = {j["_nivel"] for j, _, lado in providos if lado}
    contados: set[tuple[Any, str]] = set()
    for j, fez, lado in providos:
        if (j["_nivel"], lado) in contados or (not lado and j["_nivel"] in com_lado):
            continue
        contados.add((j["_nivel"], lado))
        quem = regra.recursos[fez].get(quem, {}).get(lado, regra.a_conferir)
        base, deduzido, recorreu = j, not lado, lado
    if quem == regra.nao_cobra and execucao_desde:
        quem, deduzido, recorreu = regra.a_conferir, False, ""
    ganhou = [p for p in partes if regra.lados.get(str(p.get("polo"))) == quem and p.get("nome")]
    if any(regra.papel_de_recurso.search(so_palavras(p.get("papel") or "")) for p in ganhou):
        ganhou = []  # a capa é a do recurso: ali, o primeiro polo é quem recorreu
    return {
        "valor": quem,
        "data": base.get("_hora") or base["data"],
        "evidencia": base["evidencia"],
        "lista": base["lista"],
        "ocorrencias": 1,
        **({"nomes": [str(p["nome"]) for p in ganhou[:3]]} if ganhou else {}),
        **({"recorreu": recorreu} if recorreu else {}),
        **({"deduzido": True} if deduzido else {}),
        **({"inferido": True} if base.get("inferido") or base.get("_inferido") else {}),
    }


# --- Fase e situação --------------------------------------------------------------------------


def eventos(
    listas: dict[str, list[dict[str, Any]]],
    marcos: list[dict[str, Any]],
    feitos: list[dict[str, Any]],
    trocas_de_classe: Iterable[tuple[str, str, str]],
) -> tuple[list[Evento], bool]:
    """Tudo o que pode mudar o estado, na ordem do tempo, e se há andamento do 1º grau.

    O que acontece no tribunal com o processo que também tem andamento no 1º grau leva o sufixo
    ``@tribunal``: a baixa de lá devolve o processo, não o arquiva."""
    niveis = {n for m in listas.get("movimentos", []) if (n := nivel(m))}
    do_primeiro = 1 in niveis or not niveis

    def nome(base: str, n: int | None) -> str:
        return base + NO_TRIBUNAL if do_primeiro and (n or 1) > 1 else base

    saida = [
        Evento(str(m.get("data") or ""), nome(m["marco"], nivel(m)), m["descricao"], "movimentos")
        for m in marcos
        if m.get("data")
    ]
    saida += [
        Evento(
            j["_hora"],
            nome(f"{_DEPOIS}{j['_indicador']}={j['_valor']}", j["_nivel"]),
            j["evidencia"],
            j["lista"],
        )
        for j in feitos
        if j["_indicador"]
    ]
    saida += [
        Evento(quando, f"classe:{g}", dito, "movimentos") for quando, g, dito in trocas_de_classe
    ]
    return sorted(saida, key=lambda e: e.data), do_primeiro


def percorrer(estado: Estado, inicial: str, fatos: Iterable[Evento]) -> list[tuple[str, Evento]]:
    """Cada mudança de estado, com o fato que a causou."""
    atual, saida = inicial, []
    for e in fatos:
        for p in estado.passos:
            if not e.nomes.isdisjoint(p.entra) and (not p.de or atual in p.de):
                if p.valor != atual:
                    atual = p.valor
                    saida.append((atual, e))
                break
    return saida


def _estado(valor: str, e: Evento) -> dict[str, Any]:
    return {
        "valor": valor,
        "data": e.data or None,
        "evidencia": e.evidencia,
        "lista": e.lista,
        "ocorrencias": 1,
    }


def _abertura(listas: dict[str, list[dict[str, Any]]]) -> Evento:
    """O andamento mais antigo ou, sem nenhum, a publicação mais antiga."""
    for lista, data, texto in (
        ("movimentos", "data_hora", "descricao"),
        (DIARIO, "data_disponibilizacao", "texto"),
    ):
        if itens := [i for i in listas.get(lista, []) if i.get(data)]:
            primeiro = min(itens, key=lambda i: str(i[data]))
            dito = " ".join(str(primeiro.get(texto) or "").split())[:180]
            return Evento(str(primeiro[data]), "", dito, lista)
    return Evento("", "", "", "movimentos")


def _comeco(
    fase: Estado,
    transicoes: list[dict[str, Any]],
    grupo: str,
    fatos: list[Evento],
    listas: dict[str, list[dict[str, Any]]],
    bib: Biblioteca,
) -> str:
    """Em que fase o processo nasceu. A classe de hoje pode ser a do recurso ou a do cumprimento, e
    ele ter começado antes dela."""
    if transicoes and (c := bib.classe(transicoes[0]["de"])):
        grupo = c.grupo
    nasceu = fase.da_classe.get(grupo, fase.inicial)
    if nasceu == fase.no_tribunal:
        return fase.inicial if any(nivel(m) for m in listas.get("movimentos", [])) else nasceu
    antes = set(fase.antes_da_execucao)
    if grupo in bib.classes_de_passagem and any(e.nomes & antes for e in fatos):
        return fase.inicial
    return nasceu


def montar(
    bib: Biblioteca,
    listas: dict[str, list[dict[str, Any]]],
    marcos: list[dict[str, Any]],
    feitos: list[dict[str, Any]],
    transicoes: list[dict[str, Any]],
    classe: Classe | None,
    onde: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """``(indicadores, caminho)``: a fase e a situação de hoje e cada mudança, com a data.

    ``feitos`` ganha a fase em que cada julgamento saiu."""
    fase, situacao = bib.fase, bib.situacao
    assert fase is not None
    fatos, do_primeiro = eventos(listas, marcos, feitos, trocas(transicoes, bib))
    grupo = classe.grupo if classe else ""
    comeco = (
        _comeco(fase, transicoes, grupo, fatos, listas, bib) if do_primeiro else fase.no_tribunal
    )
    abertura = _abertura(listas)
    das_fases = [(comeco, abertura), *percorrer(fase, comeco, fatos)]

    for j in feitos:
        antes = [v for v, e in das_fases if e.data <= j["_hora"] and e.evidencia != j["evidencia"]]
        atual = antes[-1] if antes else comeco
        if atual in fase.execucoes:
            j["fase"] = atual
        elif j["_indicador"] in fase.da_execucao:
            j["fase"] = fase.execucoes[0]
        else:
            j["fase"] = fase.no_tribunal if (j["_nivel"] or 1) > 1 else fase.inicial
            if j["_indicador"] in fase.do_recurso:
                j["fase"] = fase.no_tribunal

    # O que a capa e a instância de hoje dizem, quando nenhum andamento contou.
    hoje = das_fases[-1][0]
    dia = fatos[-1].data if fatos else ""
    certa = fase.da_classe.get(grupo)
    if certa in fase.execucoes and hoje not in fase.execucoes:
        assert classe is not None
        # Nenhum andamento diz quando a classe mudou: a data fica vazia, e não inventada.
        das_fases.append((certa, Evento("", "", f"classe: {classe.nome}", "campos")))
        hoje = certa
    if onde and hoje not in fase.execucoes:
        la = (NIVEL.get(str(onde.get("grau"))) or 1) > 1
        dito = Evento(onde.get("desde") or dia, "", f"tramita no {onde['instancia']}", "campos")
        if la and hoje in fase.antes_do_tribunal:
            das_fases.append((fase.no_tribunal, dito))
        elif (
            not la
            and hoje == fase.no_tribunal
            and das_fases[-1][1].nome not in fase.sem_sair  # recorreu, e ainda não subiu
            and do_primeiro
            and onde["certeza"] == CONFIRMADA
        ):
            das_fases.append((fase.de_volta, dito))

    saida = {fase.indicador: _estado(*das_fases[-1])}
    das_situacoes: list[tuple[str, Evento]] = []
    if situacao:
        dos_andamentos = [e for e in fatos if e.lista != DIARIO]
        das_situacoes = [
            (situacao.inicial, abertura),
            *percorrer(situacao, situacao.inicial, dos_andamentos),
        ]
        saida[situacao.indicador] = _estado(*das_situacoes[-1])
    return saida, _caminho(das_fases, das_situacoes)


def _caminho(
    fases: list[tuple[str, Evento]], situacoes: list[tuple[str, Evento]]
) -> list[dict[str, Any]]:
    """Fase e situação juntas, a cada mudança de uma delas."""
    sem_dia = "9999"  # o que a capa diz sem data vem por último
    mudancas = sorted(
        [(e.data or sem_dia, 0, v, e) for v, e in fases[1:]]
        + [(e.data or sem_dia, 1, v, e) for v, e in situacoes[1:]],
        key=lambda x: x[0],
    )
    mudancas = [(fases[0][1].data, 0, *fases[0]), *mudancas]
    fase, situacao = fases[0][0], situacoes[0][0] if situacoes else None
    saida: list[dict[str, Any]] = []
    for _, qual, valor, e in mudancas:
        fase, situacao = (valor, situacao) if qual == 0 else (fase, valor)
        trecho = {
            "desde": e.data[:10] or None,
            "fase": fase,
            **({"situacao": situacao} if situacao else {}),
            "evidencia": " ".join(e.evidencia.split())[:180],
        }
        if saida and saida[-1]["desde"] == trecho["desde"] and trecho["desde"]:
            saida.pop()  # no mesmo dia, vale onde o processo ficou
        if saida and all(saida[-1].get(k) == trecho.get(k) for k in ("fase", "situacao")):
            continue
        saida.append(trecho)
    return saida


def percurso(consolidado: dict[str, Any]) -> dict[str, Any] | None:
    """As etapas com a data em que cada uma começou, para comparar processos (D-340).

    Sem andamento não há percurso: de quem só se tem publicação, falta saber o que passou em
    silêncio. Processo em segredo também não entra: nem na conta, nem na comparação."""
    campos, caminho = consolidado.get("campos") or {}, consolidado.get("caminho") or []

    def campo(nome: str) -> Any:
        return (campos.get(nome) or {}).get("valor")

    movimentos = (consolidado.get("listas") or {}).get("movimentos")
    if not caminho or not movimentos or campo("segredo_justica") is True:
        return None
    etapas: list[list[str | None]] = []
    for p in caminho:
        nome = ARQUIVADO if p.get("situacao") == ARQUIVADO else p["fase"]
        if nome == SENTENCIADO and any(e[0] == RECURSAL for e in etapas):
            nome = DE_VOLTA
        if not etapas or etapas[-1][0] != nome:
            etapas.append([nome, p.get("desde")])
    # O andamento mais antigo que se tem pode ser do meio do caminho: vale a distribuição.
    # Só com o recurso à vista, essa é a data da ação, e a do recurso não se sabe.
    distribuicao = str(campo("data_distribuicao") or "")[:10] or None
    etapas[0][1] = None if etapas[0][0] == RECURSAL else distribuicao
    graus = consolidado.get("instancias") or {}
    da_origem = [i.get("orgao_julgador") for g in ("G1", "JE") for i in graus.get(g, {}).values()]
    so_recurso = any(NIVEL.get(g) != 1 for g in graus)
    original = (consolidado.get("classes") or {}).get("original") or {}
    dados = {
        "suspenso": caminho[-1].get("situacao") == "Suspenso",
        "vara": next(filter(None, da_origem), None if so_recurso else campo("orgao_julgador")),
        "comarca": campo("comarca"),
        "classe": original.get("nome"),
    }
    return {"etapas": etapas, **{k: v for k, v in dados.items() if v}}


# --- Classe -----------------------------------------------------------------------------------


def trocas(transicoes: list[dict[str, Any]], bib: Biblioteca) -> list[tuple[str, str, str]]:
    """``(data, grupo da classe nova, trecho)`` de cada mudança de classe."""
    return [
        (t["data"], c.grupo, t["texto"])
        for t in transicoes
        if (c := bib.classe(t["para"])) is not None
    ]


def classes(
    campos: dict[str, Any],
    transicoes: list[dict[str, Any]],
    instancias: dict[str, dict[str, Any]],
    bib: Biblioteca,
    fase: str | None,
) -> dict[str, Any]:
    """A classe de hoje e a original, pela tabela do CNJ, e se a da capa ficou para trás.

    A original que ninguém guardou fica de fora: a do recurso não é a da ação."""
    texto = (campos.get("classe") or {}).get("valor")
    codigo = (campos.get("classe_codigo") or {}).get("valor")
    atual = bib.classe(texto, codigo)
    saida: dict[str, Any] = {}
    if atual:
        saida["atual"] = atual.publica()
    do_primeiro = [
        (i["classe"], i.get("classe_codigo"))
        for grau, fontes in instancias.items()
        if NIVEL.get(grau) == 1
        for i in fontes.values()
        if i.get("classe")
    ]
    candidatas: list[tuple[Any, Any]] = [(t["de"], None) for t in transicoes[:1]]
    candidatas += [*do_primeiro, (texto, codigo)]
    for nome, cod in candidatas:
        c = bib.classe(nome, cod)
        if c and c.grupo not in bib.classes_de_passagem:
            saida["original"] = c.publica()
            break
    if atual and bib.fase and fase in bib.fase.execucoes and atual.grupo == "conhecimento":
        saida["desatualizada"] = True
    return saida


# --- Em palavras ----------------------------------------------------------------------------

ESTADOS = frozenset({"fase", "situacao"})  # dizem onde o processo está, e não um fato achado
_REVISTA = {
    "mantida": "mantida no recurso",
    "reformada": "reformada no recurso",
    "reformada em parte": "reformada em parte no recurso",
    "anulada": "anulada no recurso",
    "completada por embargos": "corrigida em embargos de declaração",
}


def valor(indicadores: dict[str, Any], nome: str) -> Any:
    return (indicadores.get(nome) or {}).get("valor")


def onde_esta(indicadores: dict[str, Any]) -> str | None:
    return fase_em_palavras(valor(indicadores, "fase"), valor(indicadores, "situacao"))


def fase_em_palavras(fase: Any, situacao: Any) -> str | None:
    """“Recursal, suspenso”. Em andamento é o esperado, e não se diz."""
    if situacao and situacao != "Em andamento":
        return f"{fase}, {str(situacao).lower()}" if fase else str(situacao)
    return fase and str(fase)


def em_palavras(consolidado: dict[str, Any]) -> str | None:
    """O resultado de hoje. Quando o que chegou não diz quem ganhou a reforma, manda ler."""
    indicadores = consolidado.get("indicadores") or {}
    desfecho = valor(indicadores, "desfecho")
    revista = _REVISTA.get(str(valor(indicadores, "sentenca_revista")))
    if desfecho is None:
        julgados = consolidado.get("julgamentos") or []
        if not any(j["especie"] == "outro" for j in julgados):
            return None
        dito = "Julgado, e o andamento não diz o resultado"
        return f"{dito}: leia a decisão" if revista is None else f"{dito}; sentença {revista}"
    dito = str(desfecho)[:1].upper() + str(desfecho)[1:]
    if revista is None:
        return dito
    ler = ": leia o acórdão" if valor(indicadores, VENCEDOR) == A_CONFERIR else ""
    return f"{dito}, sentença {revista}{ler}"


_GANHOU = {
    "parte autora": "A parte autora ganhou",
    "parte ré": "A parte ré ganhou",
    "em parte": "Cada lado ganhou uma parte",
    "acordo": "As partes fizeram acordo",
    "sem vencedor": "Ninguém ganhou",
    A_CONFERIR: "Falta ler a decisão para saber quem ganhou",
}
_RECORREU = {"parte autora": "da parte autora", "parte ré": "da parte ré"}
_ENCERRAM = frozenset({"acordo"})


def quem_ganhou(consolidado: dict[str, Any]) -> dict[str, Any] | None:
    """Quem ganhou, em palavras, com o porquê, a certeza e se ainda pode mudar (D-334)."""
    indicadores = consolidado.get("indicadores") or {}
    info = indicadores.get(VENCEDOR)
    if not info:
        return None
    quem, desfecho = info["valor"], str(valor(indicadores, RESULTADO))
    revista = str(valor(indicadores, REVISTA) or "")
    porque = f"Sentença: {desfecho}"
    if revista in ("reformada", "reformada em parte"):
        dono = _RECORREU.get(str(info.get("recorreu")))
        fim = "provido" if revista == "reformada" else "provido em parte"
        porque += f"; depois, recurso {f'{dono} ' if dono else ''}{fim}"
        if info.get("deduzido") and quem != A_CONFERIR:
            porque += ". O andamento não diz de quem era o recurso: deduzido de quem havia perdido"
    elif revista:
        porque += f", {_REVISTA[revista]}"
    if quem == A_CONFERIR:
        if revista in ("reformada", "reformada em parte"):
            porque += ". O andamento não diz de quem era o recurso"
        else:
            porque += ". Mesmo assim começou a cobrança, que costuma ser de quem ganhou"
    final = (
        quem in _ENCERRAM
        or bool(valor(indicadores, "transito_em_julgado"))
        or valor(indicadores, "arquivamento") == "definitivo"
    )
    return {
        "quem": quem,
        "dito": _GANHOU.get(quem, quem),
        **({"nomes": info["nomes"]} if info.get("nomes") else {}),
        "por_que": f"{porque}.",
        "certeza": "a conferir"
        if quem == A_CONFERIR
        else "deduzida"
        if info.get("deduzido")
        else "lida",
        "definitivo": final and quem != A_CONFERIR,
        "data": str(info["data"])[:10],
        "trecho": info["evidencia"],
    }


def ganhou_em_linha(g: dict[str, Any]) -> str:
    """Numa frase, para as fichas em texto."""
    dito = str(g["quem"])  # os nomes já estão nas partes
    if g["certeza"] == "deduzida":
        dito += ", deduzido de quem havia perdido"
    if g["certeza"] != A_CONFERIR and not g["definitivo"]:
        dito += "; ainda pode mudar"
    return dito
