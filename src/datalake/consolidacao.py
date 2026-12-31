"""Visão consolidada de uma entidade: várias fontes sujas, uma leitura organizada (D-20).

Função pura (sem banco): recebe a última versão limpa de cada chave da entidade e devolve

- ``campos``: um valor por campo (``x-entidade`` nos schemas), escolhido pela resolução do
  curador ou pelo critério do campo (D-22): ``prioridade`` das fontes (o padrão) ou
  ``recente`` (o fato mais novo vence; valor que um andamento diz ter sido substituído perde),
  ``afirmativo`` (o "sim" explícito vence o "não", que costuma ser só o padrão da fonte),
  com as fontes que concordam e as alternativas;
- ``conflitos``: campos em que as fontes discordam e ninguém resolveu;
- ``listas``: itens de listas (partes, publicações, movimentos) juntados entre fontes pela
  chave declarada, com ``fontes`` e as ``divergencias`` de cada item;
- ``marcos``: os itens que importam (sentença, trânsito em julgado...), pelas regras do pacote;
- ``indicadores``: fatos tirados dos textos (revelia decretada, desfecho, citação...), cada um
  com valor, data e o trecho que serviu de evidência (D-27); quantias viram ``montante`` (D-33);
- ``anotacoes``: o que foi descoberto por fora e devolvido (D-32), separado dos fatos;
- ``financeiro``: valor da causa, quantias achadas nos textos e anotações financeiras, juntos,
  cada um com origem e data (D-33): é a matéria-prima de quem calcula risco.

``resumo`` reduz tudo isso ao que uma análise em massa lê (D-28): poucos KB por entidade.

Comparação tolerante: sem acento, sem caixa, sem pontuação; números arredondados em centavos.
"BANCO FICTICIO S/A" e "Banco Ficticio S.A." concordam; 43442.95 e 43442.950 também.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any

from . import classificacao, magistrados, trajeto, tramitacao
from .acentos import com_posicoes, sem_acento, so_palavras
from .biblioteca import (
    Biblioteca,
    Campo,
    Decidido,
    Indicadores,
    Leitura,
    Lista,
    RegraIndicador,
    ler_caminho,
)
from .chaves import FONTE_USUARIO


@dataclass(frozen=True)
class Registro:
    chave: str
    fonte: str
    tipo: str
    dados: Any
    publicado_em: float
    externo: bool = False  # publicado por um agente externo (IA), não por script (D-24)
    historico: bool = False


def normalizar(valor: Any) -> str:
    """Forma de comparação. Não é a forma exibida: essa continua a da fonte escolhida."""
    if isinstance(valor, bool):
        return str(valor).lower()
    if isinstance(valor, int | float):
        return f"{float(valor):.2f}"
    if isinstance(valor, str):
        return so_palavras(valor)
    return repr(valor)


def comparavel(valor: Any) -> str:
    """Forma usada para dizer se duas fontes concordam: ``normalizar`` sem espaços, para
    "00.000.000/0001-91" e "00000000000191", ou "S/A" e "SA", serem o mesmo valor."""
    return normalizar(valor).replace(" ", "")


def cem_vezes(conflito: dict[str, Any]) -> tuple[float, float] | None:
    """``(o maior, o menor)`` quando um valor em dinheiro é exatamente 100 vezes o outro: a vírgula
    se perdeu ao digitar no tribunal (D-328). Divergência de verdade não dá conta redonda."""
    if not conflito["campo"].startswith("valor_"):
        return None
    centavos = {
        round(v["valor"] * 100): v["valor"]
        for v in conflito["valores"]
        if isinstance(v["valor"], int | float) and not isinstance(v["valor"], bool)
    }
    menores = [c for c in sorted(centavos) if c > 0 and c * 100 in centavos]
    return (centavos[menores[0] * 100], centavos[menores[0]]) if menores else None


def _chaves_item(item: dict[str, Any], campos: tuple[str, ...]) -> list[str]:
    """Todas as chaves preenchidas, na ordem de força (documento antes de nome). Espaços somem
    para documento com e sem máscara casarem."""
    return [
        f"{campo}={comparavel(item[campo])}"
        for campo in campos
        if item.get(campo) not in (None, "", [])
    ]


def _casa(a: dict[str, Any], b: dict[str, Any], campos: tuple[str, ...]) -> bool:
    """O item ``b`` é o mesmo que ``a``? Casa pela chave mais forte que os dois têm; um campo
    mais forte que ela, presente nos dois e diferente, separa: mesmo nome com documentos
    diferentes são duas pessoas (homônimos). Mesmo documento com nomes diferentes é uma só,
    com o nome em ``divergencias``."""
    for campo in campos:
        va, vb = a.get(campo), b.get(campo)
        if va in (None, "", []) or vb in (None, "", []):
            continue
        return comparavel(va) == comparavel(vb)
    return False


def identidade(item: dict[str, Any], campos: tuple[str, ...]) -> str | None:
    """O que diz "é o mesmo item" numa coleção, apesar de id diferente (D-51): datas até o
    segundo, textos sem acento, caixa e pontuação. ``None`` se faltar algum campo."""
    partes = []
    for campo in campos:
        valor = item.get(campo)
        if valor in (None, "", []):
            return None
        data = _data(valor) if campo.startswith("data") else None
        partes.append(data if data else comparavel(valor))
    return "|".join(partes)


# Campos que identificam um item de lista aninhada (advogados de uma parte), na ordem de força.
_IDENTIFICA = ("documento", "cpf", "oab", "id", "nome")


def _unir_lista(atual: list[Any], nova: list[Any]) -> list[Any]:
    """Lista aninhada vinda de outra fonte: soma os itens novos e completa os conhecidos (o
    advogado com OAB numa fonte e sem na outra é um só)."""
    saida = [dict(x) if isinstance(x, dict) else x for x in atual]
    for item in nova:
        if not isinstance(item, dict):
            if item not in saida:
                saida.append(item)
            continue
        alvo = None
        for x in saida:
            if (
                isinstance(x, dict)
                and x.get("oab")
                and item.get("oab")
                and x.get("nome")
                and comparavel(x["nome"]) == comparavel(item.get("nome"))
                and re.fullmatch(r"[A-Z]{2}\d+[A-Z]?", x["oab"])
                and re.fullmatch(r"[A-Z]{2}\d+[A-Z]?", item["oab"])
                and x["oab"][:2] != item["oab"][:2]
                and not any(
                    x.get(k) and item.get(k) and x[k] != item[k] for k in ("cpf", "documento")
                )
            ):
                x["oabs"] = list(dict.fromkeys([x["oab"], *x.get("oabs", []), item["oab"]]))
                alvo = x
                break
            if isinstance(x, dict) and _casa(x, item, _IDENTIFICA):
                alvo = x
                break
        if alvo is None:
            saida.append(dict(item))
            continue
        for k, v in item.items():
            if isinstance(v, list):
                alvo[k] = _unir_lista(alvo.get(k) or [], v)
            elif not _vazio(v) and _vazio(alvo.get(k)):
                alvo[k] = v
    return saida


def _vazio(valor: Any) -> bool:
    return valor is None or valor == "" or valor == [] or valor == {}


def _data(valor: Any) -> str | None:
    """Datas ISO comparadas como texto: ``2026-11-24`` e ``2026-12-16T23:34:37`` ordenam bem."""
    return valor[:19] if isinstance(valor, str) and len(valor) >= 10 else None


class _Ordem:
    def __init__(self, prioridade: list[str], complementares: set[str]) -> None:
        self.posicao = {f: i for i, f in enumerate(prioridade)}
        self.complementares = complementares

    def __call__(self, r: Registro) -> tuple[bool, bool, int, str, float]:
        # Script antes de agente externo (D-24); a complementar perde de todas, também da que
        # ainda não está na lista (D-313); fonte da lista primeiro; desconhecidas depois, por
        # nome; empate: a mais recente.
        return (
            r.externo,
            r.fonte in self.complementares,
            next(
                (i for f, i in self.posicao.items() if fnmatchcase(r.fonte, f)), len(self.posicao)
            ),
            r.fonte,
            -r.publicado_em,
        )


@dataclass
class _Candidato:
    valor: Any
    fonte: str
    data: str | None
    ordem: int  # posição do registro na ordem de prioridade
    complementar: bool = False
    visto: str = ""  # quando a captura viu este valor


def _valores_de(r: Registro, campo: Campo) -> list[tuple[Any, str | None]]:
    """Um valor, ou (``todas``) cada valor diferente da lista com a data mais nova dele."""
    if not campo.todas:
        return [_valor_de(r, campo)]
    vistos: dict[str, tuple[Any, str | None]] = {}
    itens = ler_caminho(r.dados, campo.lista or "")
    for item in itens if isinstance(itens, list) else []:
        if not isinstance(item, dict):
            continue
        valor = ler_caminho(item, campo.caminho)
        data = _data(ler_caminho(item, campo.data or ""))
        if _vazio(valor) or not data:
            continue
        chave = comparavel(valor)
        if chave not in vistos or data > (vistos[chave][1] or ""):
            vistos[chave] = (valor, data)
    return list(vistos.values())


def _valor_de(r: Registro, campo: Campo) -> tuple[Any, str | None]:
    if campo.lista is None:
        data = ler_caminho(r.dados, campo.data) if campo.data else None
        return ler_caminho(r.dados, campo.caminho), _data(data)
    melhor: tuple[Any, str | None] = (None, None)
    itens = ler_caminho(r.dados, campo.lista)
    for item in itens if isinstance(itens, list) else []:
        if not isinstance(item, dict):
            continue
        valor = ler_caminho(item, campo.caminho)
        data = _data(ler_caminho(item, campo.data or ""))
        if not _vazio(valor) and data and (melhor[1] is None or data > melhor[1]):
            melhor = (valor, data)
    return melhor


def _movimentos_compativeis(a: dict[str, Any], b: dict[str, Any]) -> bool:
    x, y = normalizar(a["descricao"]), normalizar(b["descricao"])
    nativos = {"contestacao", "procuracao", "peticao"}
    return x == y or not (x in nativos and y in nativos)


def _referencia_movimento(item: dict[str, Any], sinonimos: dict[str, str]) -> dict[str, Any]:
    texto = normalizar(item["descricao"])
    data = item["data_hora"][:16]
    if re.match(r"^(disponibilizado no dj eletronico|publicado .+) em \d{2} \d{2} \d{4}$", texto):
        data = "diario"
    elif texto.startswith("peticao protocolada juntada") or texto in (
        "contestacao",
        "procuracao",
        "peticao",
    ):
        data = item["data_hora"][:19]
        texto = "peticao protocolada juntada"
    return {**item, "data_hora": data, "descricao": sinonimos.get(texto, texto)}


def _equivalente(nome: str, sub: str, a: Any, b: Any) -> bool:
    if (
        sub in ("data_hora", "data_juntada")
        and isinstance(a, str)
        and isinstance(b, str)
        and a[:16] == b[:16]
        and (min(len(a), len(b)) == 16 or a[:19] == b[:19])
    ):
        return True
    if nome == "documentos" and sub == "nome":
        return comparavel(re.sub(r"(?i)\.(?:html?|pdf)$", "", a)) == comparavel(
            re.sub(r"(?i)\.(?:html?|pdf)$", "", b)
        )
    return comparavel(a) == comparavel(b)


_NOME_DE_ARQUIVO = re.compile(
    r"(?i)^.+\.(?:pdf|html?|docx?|odt|rtf|txt|p7s|jpe?g|png|tiff?|xlsx?|zip|mp[34])$"
    r"|^(?=\S*[_\d])\S+$"  # sem espaço, com sublinhado ou número: inicial_v2, DOC123
)


def _rotulos_do_documento(atual: dict[str, Any], item: dict[str, Any]) -> set[str]:
    """Nome e tipo do mesmo documento (mesmo ``id``) em duas fontes: quando só muda o jeito de
    rotular, fica o mais informativo e não há divergência (D-109). Devolve o que já resolveu.

    Cosmético é: um texto conter todas as palavras do outro ("Petição (Petição inicial)" e
    "Petição"); nome de arquivo contra descrição (o arquivo fica em ``nome_arquivo``); e nome que
    só repete o tipo contra um título de verdade. Fora disso ("Sentença" e "Decisão") é
    divergência e continua aparecendo."""
    if atual.get("id") != item.get("id") or re.match(r"seq\d+$", str(item.get("id"))):
        return set()  # "seq3" é a posição na lista de uma fonte, não um id do documento
    resolvidos: set[str] = set()
    # O tipo muda abaixo: antes, quem só repetia o próprio tipo no nome.
    so_rotulo = [
        bool(d.get("tipo")) and comparavel(d.get("nome")) == comparavel(d["tipo"])
        for d in (atual, item)
    ]
    for sub in ("tipo", "nome"):
        a, b = atual.get(sub), item.get(sub)
        if not (isinstance(a, str) and isinstance(b, str) and a and b):
            continue
        if _equivalente("documentos", sub, a, b):
            continue
        if sub == "nome":
            arquivo_a, arquivo_b = (bool(_NOME_DE_ARQUIVO.match(x.strip())) for x in (a, b))
            if arquivo_a != arquivo_b:
                atual["nome"], arquivo = (b, a) if arquivo_a else (a, b)
                atual.setdefault("nome_arquivo", arquivo)
                resolvidos.add(sub)
                continue
            if arquivo_a:
                continue  # dois arquivos de nomes diferentes: pode não ser o mesmo
        palavras_a, palavras_b = set(normalizar(a).split()), set(normalizar(b).split())
        if palavras_a and palavras_b and (palavras_a <= palavras_b or palavras_b <= palavras_a):
            if len(palavras_b) > len(palavras_a):
                atual[sub] = b
            resolvidos.add(sub)
        elif sub == "nome" and so_rotulo[0] != so_rotulo[1]:
            if so_rotulo[0]:
                atual[sub] = b
            resolvidos.add(sub)
    return resolvidos


def _blocos(r: Registro, regra: Lista) -> list[list[Any]]:
    """Os itens da regra: a lista do registro ou, com ``lista``, a que há em cada item dela."""
    if regra.lista is None:
        itens = ler_caminho(r.dados, regra.caminho)
        return [itens] if isinstance(itens, list) else []
    donos = ler_caminho(r.dados, regra.lista)
    juntos: dict[str, Any] = {}
    # Uma ocorrência por chave: a do item mais antigo que a traz (no recurso o polo se inverte).
    for dono in donos if isinstance(donos, list) else []:
        for item in (ler_caminho(dono, regra.caminho) if isinstance(dono, dict) else None) or []:
            if isinstance(item, dict) and (chaves := _chaves_item(item, regra.chave)):
                juntos.setdefault(chaves[0], item)
    return [list(juntos.values())] if juntos else []


def _juntar_listas(
    ordenados: list[Registro], bib: Biblioteca
) -> tuple[dict[str, list[dict[str, Any]]], set[str]]:
    """Listas juntadas entre fontes e quais delas só têm item de regra ``complementar``.

    As complementares vêm depois: a parte lida do destinatário de uma publicação só entra se
    nenhuma captura firme trouxe as partes (D-123)."""
    listas: dict[str, list[dict[str, Any]]] = {}
    ordem_lista: dict[str, str | None] = {}
    indices: dict[str, dict[str, dict[str, Any]]] = {}
    por_identidade: dict[str, dict[str, list[dict[str, Any]]]] = {}
    por_segundo: dict[str, list[dict[str, Any]]] = {}
    trabalho = [
        (r, schema, nome, regra)
        for r in ordenados
        if (schema := bib.schemas.get(r.tipo)) is not None
        for nome, regra in schema.listas.items()
    ]
    firmes: set[str] | None = None
    complementadas: set[str] = set()
    for r, schema, nome, regra in sorted(trabalho, key=lambda x: x[3].complementar):
        if regra.complementar and firmes is None:
            firmes = {
                n
                for n, atuais in listas.items()
                if any(f not in bib.provisorias for i in atuais for f in i["fontes"])
            }
        if regra.complementar and firmes is not None and nome in firmes:
            continue
        for itens in _blocos(r, regra):
            unico: tuple[str, ...] = ()
            if schema.colecao and schema.colecao.campo == regra.caminho:
                ordem_lista.setdefault(nome, schema.colecao.ordem)
                unico = schema.colecao.unico
            if regra.complementar:
                complementadas.add(nome)
            destino = listas.setdefault(nome, [])
            indice = indices.setdefault(nome, {})
            idents = por_identidade.setdefault(nome, {})
            ocorrencias: dict[str, int] = {}  # da mesma identidade, nesta fonte
            for item in itens:
                if not isinstance(item, dict):
                    continue
                chaves = _chaves_item(item, regra.chave)
                ref = item
                if schema.documento.get("x-minuto"):
                    ref = _referencia_movimento(item, schema.documento.get("x-sinonimos", {}))
                atual = next(
                    (
                        indice[k]
                        for k in chaves
                        if k in indice and _casa(indice[k], item, regra.chave)
                    ),
                    None,
                )
                ident = identidade(ref, unico) if unico else None
                if schema.documento.get("x-minuto"):
                    grau = item.get("grau")
                    if atual and grau and atual.get("grau") and atual["grau"] != grau:
                        atual = None
                    if atual is None and ident is not None:
                        possiveis = [
                            x
                            for x in idents.get(ident, [])
                            if r.fonte not in x["fontes"]
                            and (not grau or not x.get("grau") or x["grau"] == grau)
                        ]
                        if len({x.get("grau") for x in possiveis if x.get("grau")}) <= 1:
                            atual = next(
                                (x for x in possiveis if _movimentos_compativeis(x, item)), None
                            )
                    if atual is None and len(item["data_hora"]) >= 19:
                        # O eproc acrescenta referências e complementos ao fim do evento.
                        candidatos = []
                        for outro in por_segundo.get(item["data_hora"][:19], []):
                            if r.fonte in outro["fontes"] or (
                                grau and outro.get("grau") and grau != outro["grau"]
                            ):
                                continue
                            if not any("eproc" in f for f in [r.fonte, *outro["fontes"]]):
                                continue
                            curto, longo = sorted(
                                [normalizar(outro["descricao"]), normalizar(item["descricao"])],
                                key=len,
                            )
                            if len(curto) >= 10 and comparavel(longo).startswith(comparavel(curto)):
                                candidatos.append(outro)
                        if len(candidatos) == 1:
                            atual = candidatos[0]
                elif atual is None and ident is not None:
                    # Mesmo andamento com id diferente em outra fonte ("Distribuído por
                    # sorteio" e "Distribuido por sorteio."): a n-ésima ocorrência daqui é a
                    # n-ésima de lá; além disso, é outra ocorrência de verdade.
                    n = ocorrencias.get(ident, 0)
                    ocorrencias[ident] = n + 1
                    ja = idents.get(ident, [])
                    if n < len(ja) and r.fonte not in ja[n]["fontes"]:
                        atual = ja[n]
                if regra.sem:
                    item = {c: v for c, v in item.items() if c not in regra.sem}
                if atual is None:
                    novo = {**item, "fontes": [r.fonte]}
                    destino.append(novo)
                    if schema.documento.get("x-minuto"):
                        por_segundo.setdefault(item["data_hora"][:19], []).append(novo)
                    for k in chaves:
                        indice.setdefault(k, novo)
                    if ident is not None:
                        idents.setdefault(ident, []).append(novo)
                    continue
                if r.fonte not in atual["fontes"]:
                    atual["fontes"].append(r.fonte)
                rotulos = _rotulos_do_documento(atual, item) if nome == "documentos" else ()
                for sub, valor in item.items():
                    if sub in rotulos:
                        continue
                    if isinstance(valor, dict) and sub in ("ids", "links"):
                        atual[sub] = {**valor, **(atual.get(sub) or {})}
                        continue
                    if _vazio(valor) or isinstance(valor, dict):
                        continue
                    if isinstance(valor, list):
                        atual[sub] = _unir_lista(atual.get(sub) or [], valor)
                    elif _vazio(atual.get(sub)):
                        atual[sub] = valor  # completa o que a fonte prioritária não trouxe
                    elif not _equivalente(nome, sub, atual[sub], valor):
                        if (
                            sub == "descricao"
                            and normalizar(atual[sub]).startswith("peticao protocolada juntada")
                            and normalizar(valor) in ("contestacao", "procuracao", "peticao")
                        ):
                            valor, atual[sub] = atual[sub], valor
                        variantes = atual.setdefault("divergencias", {}).setdefault(sub, [])
                        if valor not in variantes:
                            variantes.append(valor)
                for k in _chaves_item(atual, regra.chave):
                    indice.setdefault(k, atual)
    for nome, itens in listas.items():
        campo_ordem = ordem_lista.get(nome)
        if campo_ordem:
            itens.sort(key=lambda x, c=campo_ordem: str(x.get(c) or ""))  # type: ignore[misc]
    return listas, complementadas


def _transicoes(
    listas: dict[str, list[dict[str, Any]]], bib: Biblioteca, prioridade: dict[str, int]
) -> dict[str, list[dict[str, Any]]]:
    """Andamentos que mudam o valor de um campo ("Evoluída a classe de A para B")."""
    saida: dict[str, list[dict[str, Any]]] = {}
    for t in bib.transicoes:
        for item in listas.get(t.lista, []):
            texto, data = item.get(t.texto), _data(item.get(t.data))
            m = t.padrao.search(texto) if isinstance(texto, str) and data else None
            if m is None:
                continue
            de, para = " ".join(m["de"].split()), " ".join(m["para"].split())
            if de and para and comparavel(de) != comparavel(para):
                fonte = item["fontes"][0]
                saida.setdefault(t.campo, []).append(
                    {"de": de, "para": para, "data": data, "fonte": fonte, "texto": texto}
                )
    for lista in saida.values():
        lista.sort(key=lambda x: (x["data"], prioridade.get(x["fonte"], len(prioridade))))
    return saida


VOLTA = 30  # dias: antes disso, "recebidos os autos" é o tribunal que recebeu


def _marcos(listas: dict[str, list[dict[str, Any]]], bib: Biblioteca) -> list[dict[str, Any]]:
    """Marca os itens que importam (D-23). O padrão casa com o texto normalizado (sem acento,
    minúsculo); o item continua na lista completa, só ganha ``marco``."""
    if bib.marcos is None:
        return []
    m = bib.marcos
    saida = []
    remessa = ""
    for item in sorted(listas.get(m.lista, []), key=lambda x: str(x.get(m.data) or "")):
        texto = item.get(m.texto)
        if not isinstance(texto, str):
            continue
        forma = normalizar(texto)
        for nome, padrao in m.regras:
            # Logo depois da remessa, quem recebe é o tribunal.
            retorno = (
                nome == "retorno do 2º grau"
                and forma == "recebidos os autos"
                and remessa
                and trajeto.mais_dias(remessa, VOLTA) <= str(item.get(m.data) or "")
            )
            if padrao.search(forma) or retorno:
                if nome == "remessa ao 2º grau":
                    remessa = str(item.get(m.data) or "")
                elif nome == "retorno do 2º grau":
                    remessa = ""
                item["marco"] = nome
                marco = {"data": item.get(m.data), "marco": nome, "descricao": texto}
                if grau := item.get("grau") or tramitacao.GRAU.get(trajeto.nivel(item) or 0):
                    marco["grau"] = grau
                saida.append(marco)
                break
    saida.sort(key=lambda x: str(x["data"] or ""))
    return saida


_QUANTIA = re.compile(r"^\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?$|^\d+(?:,\d{1,2})?$")


def quantia(texto: str) -> float | None:
    """``1.234,56`` -> 1234.56 (formato brasileiro); ``None`` se não for uma quantia."""
    texto = texto.strip()
    if not _QUANTIA.match(texto):
        return None
    return float(texto.replace(".", "").replace(",", "."))


_EVIDENCIA = 90  # caracteres de cada lado do trecho que casou


_CNJ = re.compile(r"\b\d{7}-?\d{2}\.?\d{4}\.?\d\.?\d{2}\.?\d{4}\b")
_FRASE = 160  # caracteres antes do trecho em que outro número de processo o desqualifica


def _sem_citacoes(forma: str, leitura: Leitura) -> str:
    """Apaga (com espaços, para as posições não mudarem) o que é transcrição de outro caso."""
    for padrao in leitura.citacoes:
        forma = padrao.sub(lambda m: " " * len(m.group()), forma)
    return forma


def _dispositivo(forma: str, leitura: Leitura) -> int:
    """Onde começa a parte que decide; sem um "ante o exposto", só o final do texto."""
    m = leitura.dispositivo.search(forma) if leitura.dispositivo else None
    return m.start() if m else max(0, len(forma) - leitura.final)


def _de_outro_processo(forma: str, inicio: int, numeros: set[str]) -> bool:
    """ "nos autos nº X foi deferida a liminar": a frase fala de outro processo."""
    antes = re.split(r"[.;!?]\s", forma[max(0, inicio - _FRASE) : inicio])[-1]
    return any(re.sub(r"\D", "", n) not in numeros for n in _CNJ.findall(antes))


def _procurar(
    regra: RegraIndicador, forma: str, inicio: int, leitura: Leitura | None, numeros: set[str]
) -> re.Match[str] | None:
    if regra.trecho is None or leitura is None:
        inicio = 0
    if regra.ignorar is not None and regra.ignorar.search(forma, inicio):
        return None
    if leitura is None or not numeros:
        return regra.padrao.search(forma, inicio)
    return next(
        (
            m
            for m in regra.padrao.finditer(forma, inicio)
            if not _de_outro_processo(forma, m.start(), numeros)
        ),
        None,
    )


def _depois_do(
    itens: list[dict[str, Any]],
    campo_texto: str,
    apos: tuple[re.Pattern[str], re.Pattern[str]],
    documentos: list[dict[str, Any]],
) -> set[int]:
    """Quais itens vêm depois de um que casa com ``apos`` e acompanha documento do tipo pedido. O
    aviso entregue não diz do que é: o último expedido antes dele diz."""
    padrao, tipo = apos
    do_tipo = {
        str(i)
        for d in documentos
        if tipo.search(sem_acento(str(d.get("tipo") or "")))
        for i in (d.get("id"), *(d.get("ids") or {}).values())
    }
    valendo, saida = False, set()
    for n, item in enumerate(itens):  # a lista vem em ordem de data
        if padrao.search(sem_acento(str(item.get(campo_texto) or ""))):
            valendo = str(item.get("id_documento")) in do_tipo
        elif valendo:
            saida.add(n)
    return saida


def _concluir(
    saida: dict[str, dict[str, Any]], achados: dict[str, list[dict[str, Any]]], cfg: Indicadores
) -> None:
    """O fato que nenhum andamento diz, mas outro prova: há contestação, houve citação (D-314).
    A sentença prova a citação mesmo quando um acordo, depois, passou a ser o resultado."""
    for nome, c in cfg.conclui.items():
        if saida.get(nome, {}).get("valor") == c.feito:
            continue
        provas = (
            (n, lido)
            for n, valores in c.de
            if n in saida
            for lido in (saida[n], *achados[n])
            if not valores or lido["valor"] in valores
        )
        if achada := next(provas, None):
            n, lido = achada
            herdado = {k: lido[k] for k in ("data", "evidencia", "lista")}
            saida[nome] = {"valor": c.deduzido, **herdado, "ocorrencias": 1, "deduzido_de": n}


def indicadores_de(
    listas: dict[str, list[dict[str, Any]]], cfg: Indicadores | None, numeros: set[str]
) -> dict[str, dict[str, Any]]:
    """Os indicadores que ``cfg`` acha nestas listas: serve para comparar regras (D-125)."""
    return _indicadores(listas, cfg, numeros)


def _indicadores(
    listas: dict[str, list[dict[str, Any]]],
    cfg: Indicadores | None,
    numeros: set[str] | None = None,
    achados: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Aplica as regras de indicadores (D-27). Por item, cada indicador pega a primeira regra
    que casa; entre itens, vence o mais recente (ou a regra de cima, com ``escolha: ordem``).
    ``achados`` sai com tudo o que foi lido, item a item: é de onde vêm os julgamentos (D-331)."""
    if cfg is None:
        return {}
    achados = {} if achados is None else achados
    ordem_de = {
        (r.indicador, True if r.valor is None else r.valor): r.ordem for r in reversed(cfg.regras)
    }
    for nome_lista, (campo_texto, campo_data) in cfg.listas.items():
        depois: dict[int, set[int]] = {
            r.ordem: _depois_do(
                listas.get(nome_lista, []), campo_texto, r.apos, listas.get("documentos", [])
            )
            for r in cfg.regras
            if r.apos and (not r.em or nome_lista in r.em)
        }
        for posicao, item in enumerate(listas.get(nome_lista, [])):
            texto = item.get(campo_texto)
            if not isinstance(texto, str) or not texto:
                continue
            forma, origem = com_posicoes(texto)
            if cfg.ruido is not None and cfg.ruido.search(forma):
                continue
            leitura = cfg.leitura.get(nome_lista)
            inicio = 0
            tipo = ""
            if leitura is not None:
                forma = _sem_citacoes(forma, leitura)
                inicio = _dispositivo(forma, leitura)
                tipo = sem_acento(str(item.get(leitura.tipo or "") or ""))
            corrigido = item.get("corrigido") or {}
            feitos = set(corrigido)  # a correção aceita vale no lugar da regra (D-311)
            for nome, certo in corrigido.items():
                if nome != "ato" and certo["valor"] is not False:
                    achados.setdefault(nome, []).append(
                        {
                            "valor": certo["valor"],
                            "data": _data(item.get(campo_data)),
                            "evidencia": certo["trecho"] or " ".join(texto.split())[:180],
                            "lista": nome_lista,
                            "nivel": trajeto.nivel(item),
                            "grau": item.get("grau"),
                            "_ordem": ordem_de.get((nome, certo["valor"]), 0),
                            "_inferido": False,
                        }
                    )
            for regra in cfg.regras:
                if regra.indicador in feitos or (regra.em and nome_lista not in regra.em):
                    continue
                if nome_lista in cfg.apoio and not regra.em:
                    continue
                if regra.apos and posicao not in depois[regra.ordem]:
                    continue
                if tipo and regra.ignorar_tipo is not None and regra.ignorar_tipo.search(tipo):
                    continue
                m = _procurar(regra, forma, inicio, leitura, numeros or set())
                if m is None:
                    continue
                feitos.add(regra.indicador)
                ini = origem[max(0, m.start() - _EVIDENCIA)] if origem else 0
                fim = origem[min(len(origem) - 1, m.end() + _EVIDENCIA)] + 1 if origem else 0
                evidencia = " ".join(texto[ini:fim].split())
                achado: dict[str, Any] = {
                    "valor": regra.valor if regra.valor is not None else True,
                    "data": _data(item.get(campo_data)),
                    "evidencia": evidencia,
                    "lista": nome_lista,
                    "nivel": trajeto.nivel(item),
                    "grau": item.get("grau"),
                    "_ordem": regra.ordem,
                    "_inferido": leitura is not None and leitura.inferido,
                }
                if "alvo" in m.re.groupindex and m["alvo"]:
                    alvo_ini, alvo_fim = origem[m.start("alvo")], origem[m.end("alvo") - 1] + 1
                    achado["alvo"] = " ".join(texto[alvo_ini:alvo_fim].split()).strip(" -.,;")
                if "valor" in m.re.groupindex and m["valor"]:
                    montante = quantia(m["valor"])
                    if montante is not None:
                        achado["montante"] = montante
                achados.setdefault(regra.indicador, []).append(achado)
    saida: dict[str, dict[str, Any]] = {}
    for nome, lista in sorted(achados.items()):
        lista = [a for a in lista if a["lista"] not in cfg.apoio] or lista
        # Mais recente primeiro (empate: regra de cima); com "ordem", a regra de cima manda.
        lista.sort(key=lambda a: (a["data"] or "", -a["_ordem"]), reverse=True)
        if cfg.escolha.get(nome) == "ordem":
            lista.sort(key=lambda a: a["_ordem"])
        if conclusao := cfg.conclui.get(nome):  # o que já aconteceu não se desfaz
            lista.sort(key=lambda a: a["valor"] != conclusao.feito)
        topo = lista[0]
        datas = sorted(a["data"] for a in lista if a["data"])
        info: dict[str, Any] = {
            "valor": topo["valor"],
            "data": topo["data"],
            "evidencia": topo["evidencia"],
            "lista": topo["lista"],
            "ocorrencias": len(lista),
        }
        if topo["_inferido"]:
            info["inferido"] = True
        if datas and datas[0] != topo["data"]:
            info["primeira"] = datas[0]
        alvos = sorted({a["alvo"] for a in lista if a.get("alvo")})
        if alvos:
            info["alvos"] = alvos[:20]
        com_montante = [a for a in lista if "montante" in a]
        if com_montante:
            info["montante"] = com_montante[0]["montante"]
            vistos: dict[tuple[str, float], None] = {}
            for a in com_montante:
                vistos.setdefault((a["data"] or "", a["montante"]), None)
            info["montantes"] = [{"data": d or None, "montante": v} for d, v in list(vistos)[:10]]
        saida[nome] = info
    _concluir(saida, achados, cfg)
    return dict(sorted(saida.items()))


def marca_da_publicacao(publicacao: dict[str, Any], unico: tuple[str, ...]) -> str:
    """A mesma publicação por outra fonte pode ter outro id: a data e o texto não mudam."""
    return hashlib.sha256((identidade(publicacao, unico) or "").encode()).hexdigest()[:32]


def _corrigir_publicacoes(
    publicacoes: list[dict[str, Any]], resolucoes: dict[str, dict[str, Any]], bib: Biblioteca
) -> None:
    """Põe em cada publicação o que o curador aceitou como certo (D-311)."""
    decididas = [(c.split(":"), r) for c, r in resolucoes.items() if c.startswith(DA_PUBLICACAO)]
    if not decididas:
        return
    colecao = bib.schemas["publicacao"].colecao
    assert colecao is not None
    for p in publicacoes:
        marca = marca_da_publicacao(p, colecao.unico)
        for (_, pid, campo), r in decididas:
            if p.get("id") == pid or marca in r["valores_vistos"]:
                certo = {"valor": r["valor"], "trecho": r.get("motivo")}
                p.setdefault("corrigido", {})[campo] = certo


def indicadores_da_publicacao(
    publicacao: dict[str, Any], bib: Biblioteca, numero: str
) -> dict[str, dict[str, Any]]:
    """O que as regras leem numa publicação sozinha, com o trecho de cada uma (D-308)."""
    listas = {"publicacoes": [publicacao]}
    return _indicadores(listas, bib.indicadores, {re.sub(r"\D", "", numero)})


def _resultado(
    indicadores: dict[str, dict[str, Any]],
    julgados: list[dict[str, Any]],
    marcos: list[dict[str, Any]],
    trocas_de_classe: list[tuple[str, str, str]],
    partes: list[dict[str, Any]],
    bib: Biblioteca,
) -> None:
    """O resultado da ação, à parte o que o tribunal fez com ele (D-331), e quem ganhou (D-334)."""
    assert bib.julgamentos is not None
    execucao = min(
        [str(m["data"]) for m in marcos if m["marco"] == bib.julgamentos.execucao and m["data"]]
        + [quando for quando, grupo, _ in trocas_de_classe if grupo == "cumprimento"],
        default="",
    )
    sentenca, revista = trajeto.resultado(julgados, bib.julgamentos, execucao)
    for nome, achado in (
        (trajeto.RESULTADO, sentenca),
        (trajeto.REVISTA, revista),
        (trajeto.VENCEDOR, trajeto.vencedor(julgados, sentenca, partes, bib.julgamentos, execucao)),
    ):
        indicadores.pop(nome, None)
        if achado:
            indicadores[nome] = achado


def _encerrar(
    indicadores: dict[str, dict[str, Any]], marcos: list[dict[str, Any]], cfg: Indicadores | None
) -> None:
    """O processo desarquivado não está arquivado: o fim do estado tira o indicador (D-147)."""
    for nome, fim in (cfg.encerra if cfg else {}).items():
        if (info := indicadores.get(nome)) and any(
            m["marco"] in fim and (_data(m["data"]) or "") >= (info["data"] or "") for m in marcos
        ):
            del indicadores[nome]


# "Comarca da Capital" e "Capital" são o mesmo lugar; "Santo Antônio" e "Santo Antônio de Pádua",
# não: por isso igualdade depois de tirar o prefixo, e não um texto dentro do outro (D-146).
_PREFIXO_LOCAL = re.compile(
    r"^(?:comarca|foro|circunscricao(?: judiciaria)?|(?:sub)?secao(?: judiciaria)?) d[aeo]s? "
)
_UF_NO_FIM = re.compile(r"\s*(?:[-/–]\s*[A-Z]{2}|\([A-Z]{2}\))\s*$")


_LUGAR_GENERICO = {
    *("comarca", "foro", "juizo", "cartorio", "secretaria", "unidade", "orgao", "julgador"),
    *("de", "da", "do", "das", "dos", "e", "a", "o"),
}
_ORDINAIS = {
    n: str(i)
    for i, par in enumerate(
        (
            "primeir",
            "segund",
            "terceir",
            "quart",
            "quint",
            "sext",
            "setim",
            "oitav",
            "non",
            "decim",
        ),
        1,
    )
    for n in (par + "a", par + "o")
}
_ORDINAL = re.compile(r"\b0*(\d+)[ao]?\b")


def _orgao(valor: Any, comarca: str | None = None) -> str:
    """ "SERRA 1 VARA" e "Comarca de Serra - Cartório da 1ª Vara" são o mesmo lugar: a ordem, o
    ordinal e o rótulo mudam de um sistema para outro (D-154). ``comarca``: a do processo, quando
    só há uma; o nome dela no meio do órgão não diferencia nada."""
    palavras = {_ORDINAIS.get(p, p) for p in _ORDINAL.sub(r"\1", normalizar(valor)).split()}
    soltas = palavras - _LUGAR_GENERICO
    sem_cidade = soltas - set(normalizar(comarca).split()) if comarca else soltas
    return " ".join(sorted(sem_cidade or soltas or palavras))


def _comarca(valor: Any) -> str:
    return _comarca_solta(valor).replace(" ", "")


def _comarca_solta(valor: Any) -> str:
    return _PREFIXO_LOCAL.sub("", normalizar(_UF_NO_FIM.sub("", str(valor))))


def _forma(nome: str, valor: Any, comarca: str | None = None) -> str:
    """Forma em que dois valores do mesmo campo se comparam."""
    if nome == "comarca":
        return _comarca(valor)
    return _orgao(valor, comarca) if nome == "orgao_julgador" else comparavel(valor)


def _decidir(
    candidatos: list[_Candidato],
    transicoes: list[dict[str, Any]],
    criterio: str,
    nome: str = "",
    comarca: str | None = None,
    mudou_em: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Agrupa valores equivalentes e ordena os grupos; diz se sobra dúvida (conflito).

    Valor que um andamento diz ter sido substituído (``de``), sem andamento posterior que o
    traga de volta (``para``), fica por último e marcado com ``substituido_em``. O mesmo vale para
    o valor visto só antes de ``mudou_em`` (a redistribuição) quando outro foi visto depois.
    """
    ultima_saida: dict[str, str] = {}
    ultima_entrada: dict[str, str] = {}
    for t in transicoes:
        ultima_saida[comparavel(t["de"])] = max(
            t["data"], ultima_saida.get(comparavel(t["de"]), "")
        )
        k = comparavel(t["para"])
        ultima_entrada[k] = max(t["data"], ultima_entrada.get(k, ""))

    def substituido_em(k: str) -> str | None:
        saiu = ultima_saida.get(k)
        return saiu if saiu and ultima_entrada.get(k, "") < saiu else None

    grupos: dict[str, dict[str, Any]] = {}
    for c in sorted(candidatos, key=lambda c: c.ordem):
        chave = _forma(nome, c.valor, comarca)
        g = grupos.setdefault(
            chave, {"valor": c.valor, "fontes": [], "data": None, "_ordem": c.ordem, "_visto": ""}
        )
        g["_visto"] = max(g["_visto"], c.data or c.visto)
        if c.fonte not in g["fontes"]:
            g["fontes"].append(c.fonte)
        if nome == "comarca" and len(str(c.valor)) > len(str(g["valor"])):
            g["valor"] = c.valor  # a forma mais descritiva
        if c.data and (g["data"] is None or c.data > g["data"]):
            g["data"] = c.data
    for k, g in grupos.items():
        g["substituido_em"] = substituido_em(k)
    if mudou_em and any(g["_visto"] >= mudou_em for g in grupos.values()):
        for g in grupos.values():
            if g["_visto"] and g["_visto"] < mudou_em:
                g["substituido_em"] = g["substituido_em"] or mudou_em

    lista = sorted(grupos.values(), key=lambda g: g["_ordem"])
    if criterio == "afirmativo":
        lista.sort(key=lambda g: g["valor"] is not True)
    if criterio == "recente":
        lista.sort(key=lambda g: g["data"] or "", reverse=True)
        lista.sort(key=lambda g: g["data"] is None)
    lista.sort(key=lambda g: g["substituido_em"] is not None)

    vivos = [g for g in lista if g["substituido_em"] is None]
    if criterio == "recente":
        # Valores de datas diferentes são evolução, não briga; dúvida é empate no topo.
        duvida = len(vivos) > 1 and vivos[0]["data"] == vivos[1]["data"]
    else:
        duvida = len(vivos) > 1
    saida = []
    for g in lista:
        g.pop("_ordem")
        g.pop("_visto")
        saida.append({k: v for k, v in g.items() if v is not None})
    return saida, duvida


_CRITERIO_DITO = {
    "prioridade": "prioridade da fonte",
    "recente": "mais recente",
    "afirmativo": "o sim explícito",
}


def _possivel_mudanca(
    valor: Any, capturado_em: list[float], lidos: list[_Candidato] | None
) -> dict[str, Any] | None:
    """A publicação mais nova que a captura cita outro valor (redistribuição, por exemplo)."""
    if not lidos:
        return None
    novo = max(lidos, key=lambda c: c.data or "")
    ultima = datetime.fromtimestamp(max(capturado_em), UTC).isoformat()[:10]
    a, b = set(normalizar(valor).split()), set(normalizar(novo.valor).split())
    if not novo.data or novo.data[:10] <= ultima or a <= b or b <= a:
        return None
    return {"valor": novo.valor, "data": novo.data, "fonte": novo.fonte}


def numeros_do(registros: list[Registro]) -> set[str]:
    """Os números com que as capturas chamam este processo (só dígitos)."""
    achados = (
        r.dados.get(c) for r in registros if isinstance(r.dados, dict) for c in _NUMERO_DO_PROCESSO
    )
    return {re.sub(r"\D", "", x) for x in achados if isinstance(x, str) and x}


_NUMERO_DO_PROCESSO = ("numero", "numero_processo")


def _mudou_em(marcos: list[dict[str, Any]], quais: tuple[str, ...]) -> str | None:
    datas = [d for m in marcos if m["marco"] in quais and (d := _data(m["data"]))]
    return max(datas, default=None)


def _decidido_pelo_juiz(
    campos: dict[str, Any], indicadores: dict[str, dict[str, Any]], cfg: dict[str, Decidido]
) -> None:
    """A capa traz a marca do sistema, que vale desde o pedido. Se há decisão, ela é o valor; se
    não há, a ficha diz que é só a marca (D-153)."""
    for campo, regra in cfg.items():
        if (info := campos.get(campo)) and info.get("resolvido_por") and not info["conflito"]:
            continue
        ind = indicadores.get(regra.indicador)
        if ind is None:
            if info is not None and info["valor"] is True:
                onde = " ".join(
                    normalizar((campos.get(c) or {}).get("valor") or "")
                    for c in ("classe", "orgao_julgador")
                )
                grau = (campos.get("grau") or {}).get("valor")
                if (
                    regra.esperada
                    and regra.esperada.search(onde)
                    and grau in (None, *regra.esperada_graus)
                ):
                    info["decisao"] = regra.esperada_texto  # no Juizado não há custas (D-344)
                else:
                    info["decisao"] = "não encontrada: a fonte pode estar marcando só o pedido"
            continue
        if ind["valor"] not in regra.valores:
            continue
        valor = regra.valores[ind["valor"]]
        ditos = [{"valor": info["valor"], "fontes": info["fontes"]}] if info else []
        campos[campo] = {
            "valor": valor,
            "fonte": "decisão",
            "fontes": next((d["fontes"] for d in ditos if d["valor"] == valor), []),
            "conflito": False,
            "alternativas": [
                v for v in (*ditos, *(info or {}).get("alternativas", [])) if v["valor"] != valor
            ],
            "criterio": "decisão",
            "data": ind["data"],
            "decisao": str(ind["valor"]),
            "evidencia": ind["evidencia"],
        }


def _anotacoes(anotacoes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Anotações atuais por campo, a mais recente primeiro (D-32)."""
    saida: dict[str, list[dict[str, Any]]] = {}
    for a in sorted(
        anotacoes, key=lambda a: (a.get("gerado_em") or "", a.get("criado_em") or 0), reverse=True
    ):
        item = {
            k: a.get(k)
            for k in (
                "id",
                "valor",
                "fonte",
                "documento",
                "categoria",
                "evidencia",
                "confianca",
                "gerado_em",
                "origem",
            )
            if a.get(k) not in (None, "")
        }
        saida.setdefault(a["campo"], []).append(item)
    return dict(sorted(saida.items()))


def _numero(valor: Any) -> float | None:
    if isinstance(valor, bool):
        return None
    if isinstance(valor, int | float):
        return float(valor)
    if isinstance(valor, str):
        return quantia(valor.replace("R$", "").strip())
    return None


def _financeiro(
    campos: dict[str, Any],
    indicadores: dict[str, dict[str, Any]],
    anotacoes: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Tudo o que é dinheiro, num lugar só, com a origem de cada número (D-33)."""
    itens: list[dict[str, Any]] = []
    for nome, info in campos.items():
        if nome.startswith("valor") and (v := _numero(info.get("valor"))) is not None:
            itens.append({"item": nome, "valor": v, "origem": "fonte", "fonte": info.get("fonte")})
    for nome, info in indicadores.items():
        if "montante" in info:
            itens.append(
                {
                    "item": nome,
                    "valor": info["montante"],
                    "data": info.get("data"),
                    "origem": "indicador",
                    "evidencia": info.get("evidencia"),
                }
            )
    for campo, lista in anotacoes.items():
        for a in lista:
            if a.get("categoria") == "financeiro" and (v := _numero(a.get("valor"))) is not None:
                itens.append(
                    {
                        "item": campo,
                        "valor": v,
                        "data": a.get("gerado_em"),
                        "origem": a.get("origem") or "anotação",
                        "fonte": a.get("fonte"),
                        "evidencia": a.get("evidencia"),
                        "confianca": a.get("confianca"),
                        "documento": a.get("documento"),
                    }
                )
    return [{k: v for k, v in i.items() if v not in (None, "")} for i in itens]


def _sem_provisorias(
    listas: dict[str, list[dict[str, Any]]], provisorias: set[str]
) -> dict[str, list[dict[str, Any]]]:
    """Numa lista que já tem item de captura, item só de fonte provisória sai (D-56): a parte
    "FULANO" da descoberta não fica ao lado da "FULANO DA SILVA" (CPF ...) da capa."""
    saida = {}
    for nome, itens in listas.items():

        def so_provisoria(item: dict[str, Any]) -> bool:
            fontes = item.get("fontes") or ([item["fonte"]] if item.get("fonte") else [])
            return bool(fontes) and all(f in provisorias for f in fontes)

        if any(not so_provisoria(i) for i in itens):
            itens = [i for i in itens if not so_provisoria(i)]
        saida[nome] = itens
    return saida


# O mesmo primeiro ou segundo grau, com o nome que cada sistema dá.
_MESMO_GRAU = {"JE": "G1", "TR": "G2"}


def _mesmo_grau(item: dict[str, Any]) -> str:
    grau = str(item.get("grau") or "")
    return _MESMO_GRAU.get(grau, grau)


def _so_novidade(
    listas: dict[str, list[dict[str, Any]]], complementares: set[str], datas: dict[str, str]
) -> dict[str, list[dict[str, Any]]]:
    """Item que só a fonte complementar traz (D-135). O mesmo andamento sai com outro texto e às
    vezes outro segundo, então comparar um a um duplicaria a lista: numa lista com data, dela só
    entra o que é mais novo que o último item das outras fontes no mesmo grau. Lista sem data
    fica como nas provisórias."""
    saida = {}
    for nome, itens in listas.items():
        so_dela = [set(i.get("fontes") or []) <= complementares for i in itens]
        campo = datas.get(nome, "")
        ultimo: dict[str, str] = {}
        for i, dela in zip(itens, so_dela, strict=True):
            if not dela:
                grau = _mesmo_grau(i)
                ultimo[grau] = max(ultimo.get(grau, ""), str(i.get(campo) or "")[:16])
        if not ultimo or not any(so_dela):
            saida[nome] = itens
            continue
        ficam = []
        for i, dela in zip(itens, so_dela, strict=True):
            if dela:
                grau = _mesmo_grau(i)
                # Quem não diz o grau pode ser de qualquer um: compara com todos.
                antes = max(
                    (d for g, d in ultimo.items() if not grau or g in (grau, "")), default=""
                )
                if not campo or str(i.get(campo) or "")[:16] <= antes:
                    continue
            ficam.append(i)
        saida[nome] = ficam
    return saida


def consolidar(
    registros: list[Registro],
    bib: Biblioteca,
    resolucoes: dict[str, dict[str, Any]] | None = None,
    anotacoes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A ficha do que as fontes trazem. O arquivo que um usuário anexou é lido à parte e só
    preenche o que ficou vazio: alterado, não chega perto do dado do tribunal (D-233)."""
    anexos = [r for r in registros if r.fonte == FONTE_USUARIO]
    if not anexos:
        return _consolidar(registros, bib, resolucoes, anotacoes)
    fontes = [r for r in registros if r.fonte != FONTE_USUARIO]
    ficha = _consolidar(fontes, bib, resolucoes, anotacoes)
    dos_anexos = _consolidar(anexos, bib)
    for nome, info in dos_anexos["campos"].items():
        ficha["campos"].setdefault(nome, info)
    # O endereço do processo nos sistemas decide aonde o robô vai: não sai de um anexo.
    cheias = {
        nome
        for nome, itens in dos_anexos["listas"].items()
        if itens and nome != "acessos" and not ficha["listas"].get(nome)
    }
    ficha["listas"] |= {nome: dos_anexos["listas"][nome] for nome in cheias}
    for nome, info in dos_anexos["indicadores"].items():
        if info.get("lista") in cheias:
            ficha["indicadores"].setdefault(nome, info)
    if bib.marcos and bib.marcos.lista in cheias:
        ficha["marcos"] = dos_anexos["marcos"]
    if not ficha.get("magistrados") and (juizes := dos_anexos.get("magistrados")):
        ficha["magistrados"] = juizes
    ficha["fontes"] = sorted({*ficha["fontes"], FONTE_USUARIO})
    # O que só o anexo trouxe continua valendo a pena pedir ao tribunal.
    das_pecas = {t for p in bib.pecas.values() for t in p.tipos}
    so_anexo = ({r.tipo for r in anexos} - {r.tipo for r in fontes}) & das_pecas
    if parciais := sorted({*ficha.get("parciais", []), *so_anexo}):
        ficha["parciais"] = parciais
    ficha["financeiro"] = _financeiro(ficha["campos"], ficha["indicadores"], ficha["anotacoes"])
    return ficha


CANCELADAS = "publicacoes_canceladas"
# Resolução sobre o que uma publicação diz (D-311): ``publicacao:<id>:<ato ou indicador>``.
DA_PUBLICACAO = "publicacao:"


def _sem_canceladas(
    registros: list[Registro], bib: Biblioteca
) -> tuple[list[Registro], list[dict[str, Any]]]:
    """Tira das coleções o item que a fonte cancelou (D-306). Basta uma dizer: a que o leu antes
    do cancelamento não o devolve. O cancelado fica à parte, para ninguém achar que sumiu."""
    fora: dict[str, dict[str, Any]] = {}
    for r in registros:
        s = bib.schemas.get(r.tipo)
        if s is None or s.colecao is None or not isinstance(r.dados, dict):
            continue
        for item in r.dados.get(s.colecao.campo) or []:
            if isinstance(item, dict) and item.get("cancelada"):
                visto = fora.setdefault(str(item.get(s.colecao.id)), {**item, "fontes": []})
                visto["fontes"] = sorted({*visto["fontes"], r.fonte})
                visto.pop("partes", None)
    if not fora:
        return registros, []
    vivos = []
    for r in registros:
        s = bib.schemas.get(r.tipo)
        if s is not None and s.colecao is not None and isinstance(r.dados, dict):
            c = s.colecao
            itens = r.dados.get(c.campo) or []
            ficam = [i for i in itens if not isinstance(i, dict) or str(i.get(c.id)) not in fora]
            if len(ficam) < len(itens):
                r = replace(r, dados={**r.dados, c.campo: ficam})
        vivos.append(r)
    ordem = sorted(fora.values(), key=lambda i: str(i.get("data_disponibilizacao") or ""))
    return vivos, ordem


def _oab_da_publicacao(listas: dict[str, list[dict[str, Any]]]) -> None:
    """O Jus.br traz o advogado sem OAB, e a publicação do mesmo processo a traz: nome igual, aqui
    dentro, é a mesma pessoa (D-315). O CPF já fez o trabalho dele (juntar grafias) e não fica."""
    ditas: dict[str, list[str]] = {}
    for pub in listas.get("publicacoes", []):
        for a in pub.get("advogados") or []:
            if isinstance(a, dict) and a.get("oab") and a.get("nome"):
                suas = ditas.setdefault(normalizar(a["nome"]), [])
                if a["oab"] not in suas:
                    suas.append(a["oab"])

    def completo(a: Any) -> Any:
        if not isinstance(a, dict):
            return a
        a = {k: v for k, v in a.items() if k != "cpf"}
        if not a.get("oab") and (suas := ditas.get(normalizar(str(a.get("nome") or "")))):
            a |= {"oab": suas[0], **({"oabs": suas} if len(suas) > 1 else {})}
        return a

    if partes := listas.get("partes"):
        listas["partes"] = [
            {**p, "advogados": [completo(a) for a in p["advogados"]]} if p.get("advogados") else p
            for p in partes
        ]


def _consolidar(
    registros: list[Registro],
    bib: Biblioteca,
    resolucoes: dict[str, dict[str, Any]] | None = None,
    anotacoes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    resolucoes = resolucoes or {}
    registros, canceladas = _sem_canceladas(registros, bib)
    ordem = _Ordem(bib.prioridade_fontes, bib.complementares)
    # O que uma IA de fora leu entra depois das fontes, por regra própria (D-152).
    todos, classificados = registros, classificacao.dos_registros(registros, bib)
    registros = [r for r in registros if r.tipo not in classificacao.tipos(bib)]
    ordenados = sorted(registros, key=ordem)
    listas, complementadas = _juntar_listas(ordenados, bib)
    _corrigir_publicacoes(listas.get("publicacoes", []), resolucoes, bib)
    if bib.provisorias:
        # O nome lido da publicação não tira o que a descoberta sabe (o CNPJ, por exemplo).
        listas |= _sem_provisorias(
            {n: i for n, i in listas.items() if n not in complementadas}, bib.provisorias
        )
    if bib.complementares:
        listas = _so_novidade(
            listas,
            bib.complementares,
            {
                nome: s.colecao.ordem
                for s in bib.schemas.values()
                if s.colecao and s.colecao.ordem
                for nome, regra in s.listas.items()
                if regra.caminho == s.colecao.campo
            },
        )
    _oab_da_publicacao(listas)
    instancias: dict[str, dict[str, Any]] = {}
    principais: dict[str, str] = {}
    graus: list[tuple[str, str]] = []  # de quando é cada capa e de que instância
    for r in ordenados:
        if not (schema := bib.schemas.get(r.tipo)):
            continue
        if (eixo := schema.documento.get("x-instancia")) and (grau := r.dados.get(eixo)):
            principais.setdefault(eixo, grau)
            graus.append((str(r.dados.get("consultado_em") or ""), grau))
            for g, info in {**r.dados.get("outras_instancias", {}), grau: r.dados}.items():
                instancias.setdefault(g, {})[r.fonte] = {
                    k: info[k] for k in schema.documento["x-por-instancia"] if k in info
                }
    for schema in bib.schemas.values():
        if (destino := schema.documento.get("x-vincular")) and schema.colecao:
            docs = {str(d["id"]): d for d in listas.get(destino, [])}
            for arq in listas.get(schema.colecao.campo, []):
                ids = {str(arq["documento"])} if arq.get("documento") else set()
                ids.update(
                    str(i.get("documento") or i.get("id"))
                    for i in arq.get("indice", [])
                    if i.get("documento") or i.get("id")
                )
                # O índice completo e o histórico ficam uma só vez na lista de arquivos.
                referencia = {
                    k: v for k, v in arq.items() if k not in ("indice", "historico", "divergencias")
                }
                for identificador in ids:
                    if doc := docs.get(identificador):
                        doc.setdefault("arquivos", []).append(referencia)
    transicoes = _transicoes(listas, bib, ordem.posicao)
    marcos = _marcos(listas, bib)
    achados: dict[str, list[dict[str, Any]]] = {}
    indicadores = _indicadores(listas, bib.indicadores, numeros_do(registros), achados)
    _encerrar(indicadores, marcos, bib.indicadores)
    trocas_de_classe = trajeto.trocas(transicoes.get("classe", []), bib)
    julgados: list[dict[str, Any]] = []
    if bib.julgamentos:
        julgados = trajeto.julgamentos(achados, marcos, bib.julgamentos)
        _resultado(indicadores, julgados, marcos, trocas_de_classe, listas.get("partes", []), bib)

    onde = tramitacao.montar(
        next((n for n in sorted(numeros_do(registros)) if len(n) == 20), ""),
        bib,
        listas,
        graus,
        next((o for r in ordenados if (o := r.dados.get("orgao_julgador"))), None),
        normalizar,
        (resolucoes.get("grau") or {}).get("valor"),
    )
    if onde and onde["certeza"] == tramitacao.CONFIRMADA:
        # A classe e o órgão são os de onde o processo está hoje, quando alguma capa é de lá.
        nivel = tramitacao.NIVEL[onde["grau"]]
        for eixo in principais:
            if de_la := [g for _, g in graus if tramitacao.NIVEL.get(g) == nivel]:
                principais[eixo] = de_la[0]

    decididos = {
        nome.removeprefix(classificacao.INDICADOR): r
        for nome, r in resolucoes.items()
        if nome.startswith(classificacao.INDICADOR)
    }
    lidos_ia = [classificacao.itens(r, bib) for r in classificados]
    base = classificacao.textos(registros, bib, normalizar) if classificados else ""

    def achado(valor: Any, trecho: Any) -> bool:
        return classificacao.confere(valor, trecho, base, normalizar)

    pareceres = classificacao.nos_indicadores(
        [i for _, inds in lidos_ia for i in inds],
        indicadores,
        set(decididos),
        bib,
        achado,
        lambda a, b: comparavel(a) == comparavel(b),
    )
    for nome, decisao in decididos.items():
        atual = indicadores.get(nome) or {}
        quando = datetime.fromtimestamp(decisao["criado_em"], UTC).isoformat()[:10]
        if str(atual.get("data") or "")[:10] <= quando:  # fato mais novo reabre a leitura
            indicadores[nome] = {
                "data": None,
                "evidencia": decisao.get("motivo") or "",
                "lista": "curador",
                "ocorrencias": 1,
                **atual,
                "valor": decisao["valor"],
                "resolvido_por": decisao.get("autor"),
            }

    # --- Campos simples -------------------------------------------------------------------
    candidatos: dict[str, list[_Candidato]] = {}
    for i, r in enumerate(ordenados):
        schema = bib.schemas.get(r.tipo)
        if schema is None:
            continue
        for nome, campo in schema.campos.items():
            if (
                (eixo := schema.documento.get("x-instancia"))
                and nome in (eixo, *schema.documento["x-por-instancia"])
                and r.dados.get(eixo)
                and r.dados[eixo] != principais[eixo]
            ):
                continue
            for valor, data in _valores_de(r, campo):
                if not _vazio(valor) and (valor != 0 or nome not in bib.zero_e_falta):
                    candidatos.setdefault(nome, []).append(
                        _Candidato(
                            valor,
                            r.fonte,
                            data,
                            i,
                            campo.complementar or r.fonte in bib.complementares,
                            datetime.fromtimestamp(r.publicado_em, UTC).isoformat()[:19],
                        )
                    )
    # Na presença de acervo, uma captura sem data do fato usa a data original.
    # Sem acervo preservamos a regra de empate da D-22.
    for nome, grupo in candidatos.items():
        if bib.criterios.get(nome) == "recente" and any(
            ordenados[c.ordem].historico for c in grupo
        ):
            for c in grupo:
                if not c.data:
                    c.data = datetime.fromtimestamp(
                        ordenados[c.ordem].publicado_em, UTC
                    ).isoformat()[:19]
    for nome, lista_t in transicoes.items():
        for t in lista_t:  # o valor novo de uma transição também é evidência, datada
            pos = ordem.posicao.get(t["fonte"], len(ordem.posicao))
            candidatos.setdefault(nome, []).append(
                _Candidato(t["para"], t["fonte"], t["data"], pos)
            )

    for nome, lista in candidatos.items():
        # Fonte provisória (D-56) não briga com captura: some do campo que outra fonte traz.
        firmes = [c for c in lista if c.fonte not in bib.provisorias]
        if firmes and len(firmes) < len(lista):
            candidatos[nome] = firmes

    # Lido de publicação (D-123): vale sozinho; ao lado de uma captura, só avisa da mudança.
    lidos: dict[str, list[_Candidato]] = {}
    for nome, lista in candidatos.items():
        capturados = [c for c in lista if not c.complementar]
        if capturados and len(capturados) < len(lista):
            lidos[nome] = [c for c in lista if c.complementar]
            candidatos[nome] = capturados

    # Uma comarca só: o nome dela dentro do órgão julgador não diferencia uma vara da outra.
    cidades = {_comarca(c.valor): _comarca_solta(c.valor) for c in candidatos.get("comarca", [])}
    cidade = next(iter(cidades.values())) if len(cidades) == 1 else None

    campos: dict[str, Any] = {}
    conflitos: list[dict[str, Any]] = []
    disputas: dict[str, dict[str, Any]] = {}
    for nome, lista in sorted(candidatos.items()):
        criterio = bib.criterios.get(nome, "prioridade")
        if all(c.complementar for c in lista) and any(
            c.fonte not in bib.complementares for c in lista
        ):
            criterio = "recente"
        mudou_em = _mudou_em(marcos, bib.mudancas.get(nome, ()))
        valores, duvida = _decidir(
            lista, transicoes.get(nome, []), criterio, nome, cidade, mudou_em
        )
        if nome in principais:
            duvida = False
        escolhido = valores[0]
        saida: dict[str, Any] = {
            "valor": escolhido["valor"],
            "fonte": escolhido["fontes"][0],
            "fontes": escolhido["fontes"],
            "conflito": duvida,
            "alternativas": valores[1:],
        }
        if criterio != "prioridade":
            saida["criterio"] = criterio
        if escolhido.get("data"):
            saida["data"] = escolhido["data"]
        if nome in transicoes:
            saida["transicoes"] = [
                {k: t[k] for k in ("de", "para", "data", "fonte")} for t in transicoes[nome]
            ]
        resolucao = resolucoes.get(nome)
        if resolucao is not None:
            vistos = set(resolucao.get("valores_vistos") or [])
            novos = [v for v in valores if comparavel(v["valor"]) not in vistos]
            mesmo = [v for v in valores if comparavel(v["valor"]) == comparavel(resolucao["valor"])]
            saida.update(
                valor=resolucao["valor"],
                fonte="curador",
                fontes=mesmo[0]["fontes"] if mesmo else [],
                alternativas=[
                    v for v in valores if comparavel(v["valor"]) != comparavel(resolucao["valor"])
                ],
                resolvido_por=resolucao.get("autor"),
                # Valor que nenhuma fonte trazia quando o curador decidiu: a dúvida volta.
                conflito=bool(novos),
            )
        if mudanca := _possivel_mudanca(
            saida["valor"], [ordenados[c.ordem].publicado_em for c in lista], lidos.get(nome)
        ):
            saida["possivel_mudanca"] = mudanca
        campos[nome] = saida
        disputas[nome] = {
            "campo": nome,
            "criterio": "resolução desatualizada" if resolucao else _CRITERIO_DITO[criterio],
            "valores": valores,
        }

    _decidido_pelo_juiz(campos, indicadores, bib.decididos)
    juizes = magistrados.montar(listas, normalizar)
    magistrados.nos_campos(campos, juizes, (indicadores.get("desfecho") or {}).get("data"))
    # Sugestão de IA que o curador aceitou num campo que nenhuma fonte traz.
    for lido in (i for cs, _ in lidos_ia for i in cs if i["campo"] not in campos):
        if aceita := resolucoes.get(lido["campo"]):
            campos[lido["campo"]] = {
                "valor": aceita["valor"],
                "fonte": "curador",
                "fontes": [],
                "conflito": False,
                "alternativas": [],
                "resolvido_por": aceita.get("autor"),
            }
    pareceres = [
        *classificacao.nos_campos(
            [i for cs, _ in lidos_ia for i in cs],
            campos,
            set(resolucoes),
            bib,
            achado,
            lambda nome, a, b: _forma(nome, a, cidade) == _forma(nome, b, cidade),
        ),
        *pareceres,
    ]
    for nome, info in campos.items():
        if info["conflito"]:
            dito = next(
                (p for p in pareceres if p["campo"] == nome and p["situacao"] == "sugestao"), None
            )
            conflitos.append(
                {
                    **disputas[nome],
                    "escolhido": info["valor"],
                    **({"sugestao_ia": dito} if dito else {}),
                }
            )

    # Sem andamento nem publicação não se sabe a fase: dizer "Conhecimento" seria um chute.
    caminho: list[dict[str, Any]] = []
    if bib.fase and (listas.get("movimentos") or listas.get("publicacoes")):
        estados, caminho = trajeto.montar(
            bib,
            listas,
            marcos,
            julgados,
            transicoes.get("classe", []),
            bib.classe(
                (campos.get("classe") or {}).get("valor"),
                (campos.get("classe_codigo") or {}).get("valor"),
            ),
            onde,
        )
        indicadores.update(estados)
    classe = trajeto.classes(
        campos,
        transicoes.get("classe", []),
        instancias,
        bib,
        (indicadores.get("fase") or {}).get("valor"),
    )

    fontes = sorted({r.fonte for r in registros})
    notas = _anotacoes([*(anotacoes or []), *classificacao.anotacoes(todos, bib)])
    # Tipos que só vieram de fonte que não traz a peça inteira (D-135) ou incompletos, de quem os
    # tinha (D-188): ainda há o que pedir.
    incompletos = {
        r.chave
        for r in registros
        if r.externo and (s := bib.schemas.get(r.tipo)) and s.sem_minimo(r.dados)
    }
    parciais = sorted(
        {
            t
            for p in bib.pecas.values()
            for t in p.tipos
            if (vieram := [r for r in registros if r.tipo == t])
            and all(r.fonte in p.exceto_fontes or r.chave in incompletos for r in vieram)
        }
    )
    return {
        **({"tramitacao": onde} if onde else {}),
        **({"instancias": instancias} if instancias else {}),
        **({"classes": classe} if classe else {}),
        **({"julgamentos": trajeto.publicos(julgados)} if julgados else {}),
        **({"caminho": caminho} if caminho else {}),
        **({"parciais": parciais} if parciais else {}),
        **({"classificacao": pareceres} if pareceres else {}),
        **({"magistrados": lista_j} if (lista_j := magistrados.publica(juizes)) else {}),
        "fontes": fontes,
        "campos": campos,
        "conflitos": conflitos,
        "listas": {**listas, **({CANCELADAS: canceladas} if canceladas else {})},
        "marcos": marcos,
        "indicadores": indicadores,
        "anotacoes": notas,
        "financeiro": _financeiro(campos, indicadores, notas),
    }


def _ultimo(itens: list[dict[str, Any]], campo_texto: str, campo_data: str) -> dict[str, Any]:
    melhor: dict[str, Any] = {}
    for item in itens:
        data = _data(item.get(campo_data))
        if data and data >= melhor.get("data", ""):
            texto = " ".join(str(item.get(campo_texto) or "").split())
            melhor = {"data": data, "texto": texto[:240]}
    return melhor


def resumo(consolidado: dict[str, Any], bib: Biblioteca) -> dict[str, Any]:
    """O que análises em massa leem (D-28): campos simples, partes, indicadores, últimos eventos
    e contagens. Fica materializado ao lado do consolidado; exportar 30 mil linhas lê só isso."""
    listas = consolidado.get("listas", {})
    fontes_texto: dict[str, tuple[str, str]] = {}
    if bib.marcos is not None:
        fontes_texto[bib.marcos.lista] = (bib.marcos.texto, bib.marcos.data)
    if bib.indicadores is not None:
        fontes_texto.update(
            {n: x for n, x in bib.indicadores.listas.items() if n not in bib.indicadores.apoio}
        )
    ultimos = {}
    for nome, (campo_texto, campo_data) in fontes_texto.items():
        if u := _ultimo(listas.get(nome, []), campo_texto, campo_data):
            ultimos[nome] = u
    marcos = consolidado.get("marcos") or []
    return {
        "campos": {
            nome: info["valor"]
            for nome, info in consolidado.get("campos", {}).items()
            if not isinstance(info["valor"], list | dict)
        },
        **({"parciais": consolidado["parciais"]} if consolidado.get("parciais") else {}),
        **({"tramitacao": onde} if (onde := consolidado.get("tramitacao")) else {}),
        "conflitos": [c["campo"] for c in consolidado.get("conflitos", [])],
        **(
            {"sugestoes": abertas}
            if (
                abertas := [
                    p["campo"]
                    for p in consolidado.get("classificacao", [])
                    if p["situacao"] == classificacao.SUGESTAO
                ]
            )
            else {}
        ),
        "partes": [
            {k: p.get(k) for k in ("polo", "nome", "documento")} for p in listas.get("partes", [])
        ],
        "indicadores": consolidado.get("indicadores", {}),
        **({"classes": classe} if (classe := consolidado.get("classes")) else {}),
        **({"percurso": p} if (p := trajeto.percurso(consolidado)) else {}),
        "ultimos": ultimos,
        "ultimo_marco": (
            {"data": _data(marcos[-1]["data"]), "marco": marcos[-1]["marco"]} if marcos else None
        ),
        "contagens": {nome: len(itens) for nome, itens in sorted(listas.items())},
        "fontes": consolidado.get("fontes", []),
        "anotacoes": {
            campo: lista[0]["valor"] for campo, lista in consolidado.get("anotacoes", {}).items()
        },
        "financeiro": consolidado.get("financeiro", []),
        "acessos": [
            {k: a.get(k) for k in ("sistema", "grau", "id_interno") if a.get(k)}
            for a in listas.get("acessos", [])
        ],
    }


def ultimo_evento(res: dict[str, Any]) -> str | None:
    """Data do fato mais novo (andamento ou publicação): o filtro ``novidades_desde``."""
    datas = [u["data"] for u in res.get("ultimos", {}).values() if u.get("data")]
    return max(datas) if datas else None


def texto_busca(consolidado: dict[str, Any]) -> str:
    """Texto normalizado para a busca da lista de entidades (partes, classe, órgão...)."""
    pedacos: list[str] = []
    for info in consolidado["campos"].values():
        if isinstance(info["valor"], str):
            pedacos.append(info["valor"])
    for item in consolidado["listas"].get("partes", []):
        pedacos.append(str(item.get("nome") or ""))
        pedacos.append(str(item.get("documento") or ""))
    return " | ".join(normalizar(p) for p in pedacos if p)[:4000]
