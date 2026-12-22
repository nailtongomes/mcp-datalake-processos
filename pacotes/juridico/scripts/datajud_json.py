"""Resposta da API pública do DataJud (CNJ): capa e andamentos, sem nome de parte.

Forma: o ``hits`` da resposta (``{"total", "hits": [{"_source": {...}}]}``), a resposta inteira, a
lista de ``hits`` ou um ``_source`` só. Cada ``_source`` é o processo num grau (``G1``, ``G2``,
``JE``, ``TR``...): ``numeroProcesso``, ``tribunal``, ``dataAjuizamento`` (``20261211180330``),
``classe``, ``assuntos``, ``orgaoJulgador``, ``nivelSigilo`` e ``movimentos``.

- A capa é a do grau que andou por último, com os assuntos de todos e a distribuição mais antiga.
  Quando o processo muda de grau, a consolidação guarda a capa anterior como outra instância.
- O andamento junta o nome da tabela do CNJ com os complementos: ``Conclusão para despacho``,
  ``Distribuição (sorteio)``, ``Audiência de Instrução designada``. Nome que só faz sentido dentro
  da árvore do CNJ (``Definitivo``, código 246) sai por extenso (``Arquivamento definitivo``).
- O ``Z`` das horas é ignorado: o CNJ publica a hora local do tribunal com ele.
- ``nivelSigilo`` maior que zero vira segredo de justiça. Zero não diz nada: a API pública já
  deixa os sigilosos de fora.

A fonte é ``datajud``, declarada complementar no pacote (D-135): preenche o que falta e traz
andamento novo, sem disputar com a captura do tribunal.
"""

import hashlib
import json
import re

TIPO = "captura"
VERSAO = 1
FORMATOS = ("json",)

_CNJ = re.compile(r"^(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})$")
_DATA_HORA = re.compile(r"^(\d{4})-?(\d{2})-?(\d{2})(?:[T ]?(\d{2}):?(\d{2}):?(\d{2}))?")
# Folhas da tabela de movimentos do CNJ cujo nome não diz nada sozinho.
_POR_EXTENSO = {
    "245": "Arquivamento provisório",
    "246": "Arquivamento definitivo",
    "898": "Suspensão do processo por decisão judicial",
}
_GRAU = re.compile(r"^[A-Z0-9]{1,10}$")


def _texto(valor):
    return " ".join(str(valor if valor is not None else "").split())


def _processos(d):
    """Os ``_source`` da resposta, em qualquer das formas aceitas."""
    if isinstance(d, dict) and isinstance(d.get("hits"), dict):
        d = d["hits"]
    if isinstance(d, dict) and isinstance(d.get("hits"), list):
        d = d["hits"]
    itens = d if isinstance(d, list) else [d]
    fontes = [i.get("_source", i) if isinstance(i, dict) else None for i in itens]
    return [
        f
        for f in fontes
        if isinstance(f, dict)
        and f.get("numeroProcesso")
        and isinstance(f.get("classe"), dict)
        and ("dataHoraUltimaAtualizacao" in f or "nivelSigilo" in f or "@timestamp" in f)
    ]


def reconhece(item):
    try:
        return bool(_processos(json.loads(item)))
    except ValueError:
        return False


def _cnj(valor):
    m = _CNJ.match(_texto(valor))
    return "{}-{}.{}.{}.{}.{}".format(*m.groups()) if m else None


def _data_hora(valor):
    m = _DATA_HORA.match(_texto(valor))
    if not m:
        return None
    ano, mes, dia, h, mi, s = m.groups()
    return f"{ano}-{mes}-{dia}T{h or '00'}:{mi or '00'}:{s or '00'}"


def _nome(valor):
    nome = _texto(valor.get("nome")) if isinstance(valor, dict) else ""
    return nome if len(nome) >= 2 else None


def _codigo(valor):
    codigo = _texto(valor.get("codigo")) if isinstance(valor, dict) else ""
    return codigo if re.fullmatch(r"\d{1,8}", codigo) else None


def _achatar(itens):
    """O CNJ às vezes manda a lista de assuntos dentro de outra lista."""
    for i in itens if isinstance(itens, list) else []:
        if isinstance(i, list):
            yield from _achatar(i)
        elif isinstance(i, dict):
            yield i


def _grau(p):
    grau = _texto(p.get("grau")).upper()
    return grau if _GRAU.match(grau) else None


def _descricao(m):
    nome = _nome(m)
    if nome is None:
        return None
    nome = _POR_EXTENSO.get(_codigo(m), nome)
    complementos, situacao = {}, None
    for c in _achatar(m.get("complementosTabelados")):
        valor, rotulo = _nome(c), _texto(c.get("descricao"))
        if valor is None or rotulo == "dirigida_por":
            continue
        if rotulo == "situacao_da_audiencia":
            situacao = valor
        else:
            complementos[valor] = None
    if situacao:
        nome = f"{nome if 'audi' in nome.lower() else 'Audiência ' + nome} {situacao}"
    for c in complementos:
        nome += f" {c}" if re.match(r"(?:para|em) ", c) else f" ({c})"
    return nome


def _movimentos(p):
    grau, vezes, saida = _grau(p), {}, []
    for m in _achatar(p.get("movimentos")):
        data_hora, descricao = _data_hora(m.get("dataHora")), _descricao(m)
        if not data_hora or not descricao:
            continue
        base = (data_hora, descricao.casefold(), grau or "")
        vezes[base] = vezes.get(base, 0) + 1
        texto = "|".join((*base, str(vezes[base])))
        mov = {
            "id": "m" + hashlib.sha256(texto.encode("utf-8")).hexdigest()[:16],
            "data_hora": data_hora,
            "descricao": descricao,
        }
        if grau:
            mov["grau"] = grau
        saida.append(mov)
    return saida


def _limpo(d):
    return {k: v for k, v in d.items() if v not in (None, [], {})}


def extrai(item):
    processos = _processos(json.loads(item))
    if not processos:
        raise ValueError("esperava a resposta do DataJud: hits com _source")
    numeros = {_cnj(p["numeroProcesso"]) for p in processos}
    if len(numeros) != 1 or None in numeros:
        raise ValueError("a resposta precisa ser de um processo só, com número válido")
    numero = numeros.pop()

    lidos = [(p, _movimentos(p)) for p in processos]

    def andou(lido):
        p, movimentos = lido
        ultimo = max((m["data_hora"] for m in movimentos), default="")
        return (ultimo, _data_hora(p.get("dataHoraUltimaAtualizacao")) or "")

    lidos.sort(key=andou, reverse=True)
    atual = lidos[0][0]
    distribuicoes = [d for d in (_data_hora(p.get("dataAjuizamento")) for p, _ in lidos) if d]
    tribunal = re.sub(r"[^A-Z0-9]", "", _texto(atual.get("tribunal")).upper())
    assuntos = dict.fromkeys(
        n for p, _ in lidos for n in (_nome(a) for a in _achatar(p.get("assuntos"))) if n
    )
    capa = _limpo(
        {
            "numero": numero,
            "tribunal": tribunal if 2 <= len(tribunal) <= 10 else None,
            "classe": _nome(atual.get("classe")),
            "classe_codigo": _codigo(atual.get("classe")),
            "orgao_julgador": _nome(atual.get("orgaoJulgador")),
            "assuntos": list(assuntos),
            "grau": _grau(atual),
            "data_distribuicao": min(distribuicoes)[:10] if distribuicoes else None,
            "segredo_justica": any(
                isinstance(p.get("nivelSigilo"), int) and p["nivelSigilo"] > 0 for p, _ in lidos
            )
            or None,
            "consultado_em": _data_hora(atual.get("dataHoraUltimaAtualizacao")),
        }
    )
    fragmentos = []
    if capa.get("classe") or (capa.get("tribunal") and capa.get("assuntos")):
        fragmentos.append({"tipo": "capa", "fonte": "datajud", "dados": capa})
    unicos = {m["id"]: m for _, movimentos in lidos for m in movimentos}
    if unicos:
        ordenados = sorted(unicos.values(), key=lambda m: (m["data_hora"], m["id"]))
        dados = {"numero_processo": numero, "movimentos": ordenados}
        fragmentos.append({"tipo": "movimentacao", "fonte": "datajud", "dados": dados})
    if not fragmentos:
        raise ValueError("nada aproveitável na resposta do DataJud")
    return {"fragmentos": fragmentos}
