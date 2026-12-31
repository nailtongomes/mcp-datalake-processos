"""Biblioteca de schemas e scripts (D-06, D-07, D-08).

Um pacote é uma pasta::

    pacotes/juridico/
        schemas/capa.v1.json          JSON Schema do tipo "capa", versão 1
        scripts/pje_capa_html.py      um script (contrato abaixo)
        fixtures/pje_capa_html/       casos aprovados: <caso>.html + <caso>.esperado.json

Contrato de um script::

    TIPO = "capa"
    VERSAO = 3
    FORMATOS = ("html",)          # opcional: html, json, texto
    MOTORES = ("tjrn-pje-1g",)    # opcional: motores sugeridos pelos robôs que o preferem
    PRIORIDADE = 0                # opcional: desempate entre scripts que reconhecem o mesmo item

``TIPO = "pagina-lixo"`` vale para qualquer captura e roda por último (D-249).

    def reconhece(item: str) -> bool: ...
    def extrai(item: str) -> dict: ...   # validado pelo schema do tipo

Extensões de schema (lidas pelo serviço, nunca executadas):

    x-volatil      campos ignorados no hash do limpo (D-04)
    x-desmembra    o tipo é um envelope ``{"fragmentos": [{"tipo", "fonte"?, "dados"}]}``: cada
                   fragmento é validado pelo schema do seu tipo e publicado na sua chave (D-18)
    x-colecao      ``{"campo": "publicacoes", "id": "id", "ordem": "data"}``: versões novas
                   acumulam itens em vez de substituir a lista (D-19)
    x-plausivel    regras de plausibilidade por campo: lixo vai para a quarentena (D-38)
    x-entidade     o que entra na visão consolidada (D-20). Cada campo é um caminho
                   (``"valor_causa": "valor_causa"``), um caminho com a data do fato
                   (``{"caminho": "classe", "data": "consultado_em"}``), o item mais recente de
                   uma lista (``{"lista": "publicacoes", "caminho": "classe",
                   "data": "data_disponibilizacao"}``) ou uma lista juntada entre fontes
                   (``{"caminho": "partes", "chave": ["documento", "nome"]}``); ``"sem":
                   ["texto"]`` tira campos pesados dos itens da visão (ficam só no limpo)

``pacote.json`` (opcional) na raiz do pacote; tudo declarativo, nada executável (D-22, D-23)::

    {"prioridade_fontes": ["jusbr", "autos"],
     "criterios": {"classe": "recente"},
     "transicoes": [{"campo": "classe", "lista": "movimentos", "texto": "descricao",
                     "data": "data_hora",
                     "padrao": "evolu[ií]da a classe de (?P<de>.+) para (?P<para>.+)"}],
     "marcos": {"lista": "movimentos", "texto": "descricao", "data": "data_hora",
                "regras": [{"marco": "sentença", "padrao": "^julgad[oa] procedente"}]},
     "indicadores": {"listas": {"movimentos": {"texto": "descricao", "data": "data_hora"}},
                     "ruido": "\\bintimacao\\b|\\bcertidao\\b",
                     "escolha": {"desfecho": "ordem"},
                     "regras": [{"indicador": "revelia_decretada",
                                 "padrao": "decretad[oa] a revelia", "ignorar": "sob pena de"},
                                {"indicador": "desfecho", "valor": "improcedente",
                                 "padrao": "julgad[oa] improcedente", "em": ["movimentos"]},
                                {"indicador": "prazo_decorrido",
                                 "padrao": "decorrido prazo de (?P<alvo>.+?) em \\d"}]}}

Indicadores (D-27) são fatos com data e evidência (o trecho que casou), não decisões: "revelia
decretada em 2025-05-20", "desfecho: improcedente". O grupo ``alvo`` guarda quem o andamento
nomeia (``prazo decorrido de BANCO X``), para a consulta perguntar "foi a minha parte?"; o
grupo ``valor`` captura uma quantia (``R$ 1.234,56``), que vira ``montante`` (D-33).
Lista com ``"apoio": true`` só completa: vale para a regra que a cita em ``em``, quando nenhuma
outra lista trouxe o indicador, e não conta como último movimento (D-280).
``apos`` amarra a regra ao item anterior da lista: ``{"padrao": "expedicao de aviso de recebimento",
"documento": "^citacao$"}`` só aceita o aviso entregue se o último expedido antes dele acompanha um
documento desse tipo (D-314).
``conclui`` diz o que prova um fato: ``{"citacao": {"feito": "realizada", "deduzido": "deduzida",
"de": {"contestacao": [], "desfecho": ["procedente"]}}}``. O valor ``feito`` vale mesmo com
notícia mais nova; sem ele, os indicadores de ``de`` (com um dos valores, ou qualquer um) bastam
para o ``deduzido``, com a evidência deles (D-314).
``encerra`` diz que marcos encerram um indicador de estado: ``{"arquivamento":
["desarquivamento"]}`` (D-147).

Estados (D-330): em que ponto o processo está (``fase``) e se está andando (``situacao``). Cada
passo diz que fato leva a que estado, e de quais estados ele parte (vazio: de qualquer um)::

    "fase": {"indicador": "fase", "inicial": "Conhecimento", "valores": {"Recursal": "no tribunal"},
             "passos": [{"para": "Sentenciado", "entra": ["indicador:desfecho"],
                         "de": ["Conhecimento"]}]}

O fato é um marco, um julgamento (``indicador:nome`` ou ``indicador:nome=valor``) ou a troca de
classe (``classe:grupo``). O que acontece no tribunal, num processo que também tem andamento no
1º grau, leva ``@tribunal`` no fim. Só o primeiro passo que serve vale.

Julgamentos (D-331): ``julgamentos.especies`` diz que indicadores são julgamentos e a espécie de
cada valor; ``revisao``, o que cada um faz com a sentença. ``classes.json``, ao lado, é a tabela
de classes do CNJ, com o grupo de cada uma (D-332). ``vencedor`` diz a quem cada resultado dá
razão, e o que muda quando o recurso de um lado é provido (D-334). ``tipos`` são as listas
fechadas, com a definição de cada valor: uma regra do pacote com valor fora da lista não carrega
(D-333).

Mudança de lugar (D-154): ``"mudancas": {"orgao_julgador": ["redistribuição"]}``. Depois do marco, o
valor visto só antes dele é o anterior, e não um conflito.

Marca e decisão (D-153): ``"decididos": {"justica_gratuita": {"indicador": "gratuidade", "valores":
{"concedida": true, "indeferida": false}}}``. O campo da capa é a marca do sistema; com decisão
lida, vale a decisão.

Pedidos (D-35): o que se pode pedir a um robô e em que sistemas procurar cada tribunal::

    "pedidos": {
      "pecas": {"capa": {"tipos": ["capa"]},
                "documento": {"tipos": ["arquivo"], "alvo": "documento"},
                "copia_integral": {"tipos": ["arquivo"], "item": {"escopo": "integral"}}},
      "tribunais": {"8.19": [{"sistema": "eproc-tjxx", "desde_ano": 2024},
                             {"sistema": "pje-tjxx-1g", "ate_ano": 2023, "origens": ["0001"]}]},
      "sistemas": {"pje-tjxx-1g": {"login": "https://pje.exemplo.jus.br/login.seam"}}}

Uma peça é atendida quando chega captura de um dos ``tipos`` (com um item que tenha os valores
de ``item`` e, se a peça tem ``alvo``, o campo ``alvo`` igual ao alvo do pedido). Os sistemas
de um tribunal (``J.TR`` do número CNJ) são candidatos na ordem declarada; ``desde_ano``,
``ate_ano`` (ano do número) e ``origens`` (``OOOO``) restringem. ``sistemas`` guarda o link de
login de cada um (gerado por ``datalake catalogo`` a partir do mapa do operador).

O processo da API nunca executa o código de um script: lê as constantes pela AST. A execução
acontece só nos processos do executor (``executor.py``).
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import functools
import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import SchemaError, ValidationError

from .chaves import CNJ_FORMATADO
from .formatos import FORMATOS
from .plausibilidade import Regra, RegraInvalida, ler_regras

_NOME_SCRIPT = re.compile(r"^[a-z][a-z0-9_]{0,99}$")
_NOME_SCHEMA = re.compile(r"^(?P<tipo>[a-z][a-z0-9_-]{0,79})\.v(?P<versao>\d+)\.json$")
_EXTENSOES = {".html": "html", ".htm": "html", ".json": "json", ".txt": "texto"}

checker = FormatChecker()


@checker.checks("cnj")
def _formato_cnj(valor: object) -> bool:
    return not isinstance(valor, str) or bool(CNJ_FORMATADO.match(valor))


DEFEITO = "defeito"  # script local que não abre: fica de fora, e Hoje avisa (D-258)


class BibliotecaInvalida(ValueError):
    pass


@dataclass(frozen=True)
class Colecao:
    campo: str
    id: str
    ordem: str | None = None
    # Campos que dizem "é o mesmo item" mesmo com id diferente: comparados sem acento, caixa,
    # pontuação e com a data cortada no segundo (D-51). Vazio: só o id.
    unico: tuple[str, ...] = ()
    # Identificador que a fonte deu ao item: com a mesma data, é o mesmo item, ainda que o id
    # calculado e o texto tenham mudado com uma versão nova do parser (D-123).
    origem: str | None = None


@dataclass(frozen=True)
class Campo:
    """Campo simples da visão consolidada. ``lista``: o valor vem do item mais recente dela;
    com ``todas``, cada valor diferente entra com a sua data. ``complementar``: só vale enquanto
    nenhuma captura firme traz o campo, e nunca abre conflito com ela (D-123)."""

    caminho: str
    data: str | None = None
    lista: str | None = None
    todas: bool = False
    complementar: bool = False


@dataclass(frozen=True)
class Transicao:
    """Um andamento que diz que o valor de um campo mudou (``de`` -> ``para``) numa data."""

    campo: str
    lista: str
    texto: str
    data: str
    padrao: re.Pattern[str]


@dataclass(frozen=True)
class Marcos:
    """Itens de uma lista que importam (sentença, trânsito...): o resto é ruído na ficha."""

    lista: str
    texto: str
    data: str
    regras: tuple[tuple[str, re.Pattern[str]], ...]


NO_TRIBUNAL = "@tribunal"


@dataclass(frozen=True)
class Passo:
    valor: str
    entra: tuple[str, ...]
    de: tuple[str, ...] = ()  # vazio: de qualquer estado


@dataclass(frozen=True)
class Estado:
    """Um estado do processo que os fatos vão mudando: a fase ou a situação (D-330)."""

    indicador: str
    inicial: str
    valores: tuple[str, ...]
    passos: tuple[Passo, ...]
    da_classe: dict[str, str] = field(default_factory=dict)  # grupo da classe -> fase
    execucoes: tuple[str, ...] = ()  # fases em que o recurso não muda nada
    no_tribunal: str = ""
    de_volta: str = ""  # a fase de quem voltou do tribunal
    antes_do_tribunal: tuple[str, ...] = ()
    do_recurso: tuple[str, ...] = ()  # julgamento que é sempre do tribunal
    sem_sair: tuple[str, ...] = ()  # fatos do recurso que ainda não foi para o tribunal
    da_execucao: tuple[str, ...] = ()  # julgamento que só existe na execução
    antes_da_execucao: tuple[str, ...] = ()  # fatos que provam que houve a ação antes


@dataclass(frozen=True)
class Vencedor:
    """Quem ganhou: o que a sentença deu e o que cada recurso provido mudou (D-334)."""

    recurso: str  # indicador do recurso julgado
    sentenca: dict[str, str]  # resultado da sentença -> quem ganhou
    lados: dict[str, str]  # polo -> como se chama
    ninguem: str
    a_conferir: str
    # o que o recurso fez -> resultado de hoje -> quem recorreu ("": não se sabe) -> o novo
    recursos: dict[str, dict[str, dict[str, str]]]
    anula: str
    nao_cobra: str  # se ganhou e mesmo assim começou o cumprimento, algo não bate
    quem_recorreu: tuple[tuple[str, re.Pattern[str]], ...]
    papel_de_recurso: re.Pattern[str]  # apelante e apelado não dizem quem é autor e quem é réu


@dataclass(frozen=True)
class Julgamentos:
    """O que é julgamento, de que espécie, e o que ele faz com a sentença (D-331)."""

    especies: dict[str, dict[str, str]]  # indicador -> valor -> espécie; "": qualquer valor
    sem_resultado: tuple[str, ...]  # marcos que dizem que houve sentença, e não qual
    execucao: str  # marco em que a ação acabou e o cumprimento começou
    outra: str
    outro: str
    resultado: str  # de quem só aconteceu (extinção da execução)
    encerra: tuple[str, ...]  # resultado que vale mesmo depois de começar o cumprimento
    nao_troca: tuple[str, ...]  # resultado que não apaga o mérito que o tribunal já julgou
    confirma: tuple[str, ...]  # o que o tribunal fez que deixou a sentença de pé
    revisao: dict[str, dict[str, str]]
    revisao_ordem: tuple[str, ...]
    revisao_ignora: re.Pattern[str]
    vencedor: Vencedor | None = None


@dataclass(frozen=True)
class Classe:
    codigo: str
    nome: str
    grupo: str

    def publica(self) -> dict[str, str]:
        return {"codigo": self.codigo, "nome": self.nome, "grupo": self.grupo}


CRITERIOS = ("prioridade", "recente", "afirmativo")
ESCOLHAS = ("recente", "ordem")


@dataclass(frozen=True)
class Decidido:
    """O campo é só a marca do sistema; quem decide é este indicador (D-153)."""

    indicador: str
    valores: dict[str, bool]
    # Onde a marca sem pedido nem decisão é o esperado, e o que dizer (D-344).
    esperada: re.Pattern[str] | None = None
    esperada_graus: tuple[str, ...] = ()
    esperada_texto: str = ""


@dataclass(frozen=True)
class RegraIndicador:
    indicador: str
    valor: str | None  # None: o indicador é só "sim" (True)
    padrao: re.Pattern[str]
    ignorar: re.Pattern[str] | None
    em: tuple[str, ...]  # listas onde a regra procura; vazio: todas
    ordem: int
    trecho: str | None = None  # "dispositivo": só na parte que decide (D-124)
    ignorar_tipo: re.Pattern[str] | None = None  # tipo do documento em que a regra não vale
    # (texto, tipo): vale se o último item antes deste que casa com o texto leva a documento do tipo
    apos: tuple[re.Pattern[str], re.Pattern[str]] | None = None


@dataclass(frozen=True)
class Conclusao:
    """O que prova que o fato aconteceu, mesmo com notícia mais nova ou sem andamento (D-314)."""

    feito: str
    deduzido: str
    de: tuple[tuple[str, tuple[str, ...]], ...]  # indicador -> valores que servem; vazio: todos


@dataclass(frozen=True)
class Leitura:
    """Como ler um texto longo (publicação): o que é decisão, o que é citação (D-124)."""

    tipo: str | None = None  # campo com o tipo do documento
    inferido: bool = False  # o achado saiu de texto corrido, não de um andamento
    dispositivo: re.Pattern[str] | None = None  # onde começa a parte que decide
    final: int = 4000  # sem esse começo: só os últimos caracteres
    citacoes: tuple[re.Pattern[str], ...] = ()  # trechos de outro processo, apagados antes


@dataclass(frozen=True)
class Indicadores:
    """Sinais tirados dos textos das listas (andamentos, publicações), com data e evidência."""

    listas: dict[str, tuple[str, str]]  # lista -> (campo do texto, campo da data)
    regras: tuple[RegraIndicador, ...]
    ruido: re.Pattern[str] | None = None
    escolha: dict[str, str] = field(default_factory=dict)  # indicador -> recente | ordem
    leitura: dict[str, Leitura] = field(default_factory=dict)  # lista -> como ler o texto
    # As regras como foram escritas, para mostrar, trocar e comparar (D-125).
    declaradas: tuple[dict[str, Any], ...] = ()
    encerra: dict[str, tuple[str, ...]] = field(default_factory=dict)  # indicador -> marcos
    apoio: frozenset[str] = frozenset()  # listas que só completam (D-280)
    conclui: dict[str, Conclusao] = field(default_factory=dict)


@dataclass(frozen=True)
class Lista:
    """Campo de lista na visão consolidada: itens de fontes diferentes juntados por chave."""

    caminho: str
    chave: tuple[str, ...]
    sem: tuple[str, ...] = ()  # campos que não entram na visão (texto extraído, por exemplo)
    lista: str | None = None  # os itens estão dentro de cada item desta outra lista
    complementar: bool = False  # só entra se nenhuma captura firme trouxe a lista (D-123)


@dataclass(frozen=True)
class Peca:
    """O que se pode pedir a um robô e como saber que chegou (D-35)."""

    tipos: tuple[str, ...]
    item: tuple[tuple[str, str], ...] = ()
    alvo: str | None = None
    # D-106: exigência só de um dos tipos. A petição inicial chega como texto extraído ou como
    # PDF anexado; no PDF (tipo arquivo) é preciso conferir qual documento é.
    por_tipo: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = ()
    # D-135: fontes que trazem o tipo, mas não a peça inteira. A capa do DataJud vem sem partes e
    # sem valor: ajuda a ficha e não encerra o pedido de capa.
    exceto_fontes: tuple[str, ...] = ()

    def exigido(self, tipo: str) -> tuple[tuple[str, str], ...]:
        return self.item + dict(self.por_tipo).get(tipo, ())


@dataclass(frozen=True)
class RotaSistema:
    sistema: str
    desde_ano: int | None = None
    ate_ano: int | None = None
    origens: tuple[str, ...] = ()

    def serve(self, ano: int, origem: str) -> bool:
        return (
            (self.desde_ano is None or ano >= self.desde_ano)
            and (self.ate_ano is None or ano <= self.ate_ano)
            and (not self.origens or origem in self.origens)
        )


def _do_minimo(erro: ValidationError) -> bool:
    return erro.validator == "anyOf" and not erro.absolute_path


@dataclass(frozen=True)
class Schema:
    tipo: str
    versao: int
    documento: dict[str, Any]
    volateis: tuple[str, ...]
    validador: Draft202012Validator = field(compare=False, repr=False)
    desmembra: bool = False
    colecao: Colecao | None = None
    campos: dict[str, Campo] = field(default_factory=dict)
    listas: dict[str, Lista] = field(default_factory=dict)
    plausivel: tuple[Regra, ...] = ()

    def sem_minimo(self, dados: Any) -> bool:
        """Falta o mínimo que o tipo pede para valer como inteiro (o ``anyOf`` do schema)."""
        return any(map(_do_minimo, self._so_minimo.iter_errors(dados)))

    @functools.cached_property
    def _so_minimo(self) -> Draft202012Validator:
        """Sem olhar campo por campo: era um terço do tempo de refazer uma ficha (D-298)."""
        return Draft202012Validator({k: v for k, v in self.documento.items() if k != "properties"})

    def erros(self, dados: Any, limite: int = 5, minimo: bool = True) -> list[str]:
        """``minimo=False`` aceita o dado incompleto, mas não o errado nem o que só diz de que
        processo é."""
        if not minimo and isinstance(dados, dict):
            so_numero = (self.documento.get("x-entidade") or {}).get("numero")
            minimo = all(k == so_numero or v in (None, "", [], {}) for k, v in dados.items())
        saida = []
        for erro in sorted(self.validador.iter_errors(dados), key=lambda e: list(e.path)):
            caminho = ".".join(str(p) for p in erro.absolute_path) or "(raiz)"
            texto = erro.message
            if _do_minimo(erro):
                if not minimo:
                    continue
                exigidos: Any = erro.validator_value  # o ``anyOf`` do schema: sempre uma lista
                jeitos = [" e ".join(j.get("required", [])) for j in exigidos]
                texto = f"falta o mínimo: {', ou '.join(j for j in jeitos if j)}"
            saida.append(f"{caminho}: {texto}")
            if len(saida) >= limite:
                break
        return saida


@dataclass(frozen=True)
class Script:
    nome: str
    pacote: str
    tipo: str
    versao: int
    formatos: tuple[str, ...]
    motores: tuple[str, ...]
    prioridade: int
    codigo: str
    sha: str
    caminho: Path


@dataclass(frozen=True)
class Candidato:
    """O que o executor recebe: o código e a posição na ordem de preferência."""

    nome: str
    versao: int
    sha: str
    codigo: str
    rank: tuple[int, int]  # (casa com o motor, prioridade): maior vem primeiro


# Scripts deste tipo não leem processo: reconhecem a página que não traz nenhum (login, captcha,
# erro). Entram no fim da fila de qualquer captura, e o que só eles reconhecem é descartado (D-249).
LIXO = "pagina-lixo"

# Aumente quando o código da consolidação ou dos vínculos mudar o que grava: as fichas são
# recalculadas ao subir, como já acontece quando muda uma regra do pacote (D-20).
PROJECAO = 10


@dataclass
class Biblioteca:
    schemas: dict[str, Schema] = field(default_factory=dict)  # tipo -> versão vigente
    scripts: dict[str, Script] = field(default_factory=dict)
    pastas: list[Path] = field(default_factory=list)
    # Script local de mesmo nome que um da imagem, e o que a conferência ao subir achou (D-109).
    # Fora da comparação: a publicação confere se a biblioteca carregada é a prevista.
    locais: list[dict[str, Any]] = field(default_factory=list, compare=False)
    sobreposicoes: list[dict[str, Any]] = field(default_factory=list, compare=False)
    prioridade_fontes: list[str] = field(default_factory=list)
    # Quem só leva a captura (n8n): a fonte dos fragmentos é a que o script deduz (D-50).
    transportes: set[str] = field(default_factory=set)
    # Fonte que só vale enquanto nenhuma captura de verdade traz o dado (descoberta, D-56).
    provisorias: set[str] = field(default_factory=set)
    # Completa o que falta sem disputar com a captura do tribunal (D-135).
    complementares: set[str] = field(default_factory=set)
    criterios: dict[str, str] = field(default_factory=dict)  # campo -> CRITERIOS
    mudancas: dict[str, tuple[str, ...]] = field(default_factory=dict)  # campo -> marcos (D-154)
    zero_e_falta: set[str] = field(default_factory=set)  # campos em que 0 é "não informado" (D-281)
    decididos: dict[str, Decidido] = field(default_factory=dict)  # campo -> decisão (D-153)
    transicoes: list[Transicao] = field(default_factory=list)
    marcos: Marcos | None = None
    indicadores: Indicadores | None = None
    fase: Estado | None = None
    situacao: Estado | None = None
    julgamentos: Julgamentos | None = None
    # Tabela de classes do CNJ (D-332): código -> classe, e o nome sem acento -> código.
    classes: dict[str, Classe] = field(default_factory=dict)
    classes_por_nome: dict[str, str] = field(default_factory=dict)
    classes_de_passagem: tuple[str, ...] = ()  # grupos que nunca são a classe original
    tipos: dict[str, dict[str, str]] = field(default_factory=dict)  # lista fechada -> definições
    indicadores_pacote: dict[str, Any] = field(default_factory=dict)  # sem as trocas (D-125)
    trocas: dict[str, dict[str, Any]] = field(default_factory=dict)  # indicador -> em uso
    regras_pacote: list[dict[str, Any]] = field(default_factory=list)  # como estão no disco
    pecas: dict[str, Peca] = field(default_factory=dict)
    tribunais: dict[str, list[RotaSistema]] = field(default_factory=dict)  # "J.TR" -> sistemas
    sistemas: dict[str, dict[str, str]] = field(default_factory=dict)  # sistema -> {login}

    # Uma biblioteca nova é instalada a cada recarga.
    catalogo_json: bytes | None = field(default=None, init=False, compare=False, repr=False)
    schemas_json: dict[str, bytes] = field(
        default_factory=dict, init=False, compare=False, repr=False
    )

    def classe(self, nome: Any, codigo: Any = None) -> Classe | None:
        """A classe da tabela do CNJ: pelo nome, que é o que o tribunal mostra, ou pelo código."""
        texto = str(nome or "").strip()
        achado = texto if texto.isdigit() else self.classes_por_nome.get(_sem_enfeite(texto))
        return self.classes.get(achado or str(codigo or ""))

    def tipos_de(self, indicador: str) -> dict[str, str]:
        """Os valores que ele pode ter, com a definição: os do pacote e os aprovados (D-333)."""
        aprovados: dict[str, str] = self.trocas.get(indicador, {}).get("tipos", {})
        return self.tipos.get(indicador, {}) | aprovados

    def listas_fechadas(self) -> dict[str, dict[str, str]]:
        nomes = [*self.tipos, *(n for n, t in self.trocas.items() if t.get("tipos"))]
        return {n: self.tipos_de(n) for n in dict.fromkeys(nomes)}

    def oficial(self, fonte: str) -> bool:
        """Tribunal ou diário, pela ordem de prioridade. O resto é nome que alguém deu."""
        return any(fnmatchcase(fonte, p) for p in self.prioridade_fontes)

    @property
    def regras_sha(self) -> str:
        """Muda quando muda o que a visão consolidada lê: reconsolidar as entidades (D-20)."""
        regras = {
            "projecao": PROJECAO,
            "prioridade": self.prioridade_fontes,
            "provisorias": sorted(self.provisorias),
            "complementares": sorted(self.complementares),
            "pacotes": self.regras_pacote,
            "trocas": self.trocas,
            "tipos": {
                t: {
                    k: v
                    for k, v in s.documento.items()
                    if k
                    in (
                        "x-entidade",
                        "x-colecao",
                        "x-minuto",
                        "x-sinonimos",
                        "x-instancia",
                        "x-por-instancia",
                        "x-vincular",
                        "x-classificacao",
                    )
                }
                for t, s in sorted(self.schemas.items())
            },
        }
        return hashlib.sha256(json.dumps(regras, sort_keys=True).encode()).hexdigest()[:16]

    def candidatos(self, tipo: str, formato: str, motor: str | None) -> list[Candidato]:
        saida: list[Candidato] = []
        lixo: list[Candidato] = []
        for s in self.scripts.values():
            if s.tipo not in (tipo, LIXO) or (s.formatos and formato not in s.formatos):
                continue
            casa_motor = 1 if motor and motor in s.motores else 0
            c = Candidato(s.nome, s.versao, s.sha, s.codigo, (casa_motor, s.prioridade))
            (lixo if s.tipo == LIXO else saida).append(c)
        for lista in (saida, lixo):
            lista.sort(key=lambda c: (-c.rank[0], -c.rank[1], c.nome))
        # Depois de todos, e um por vez: dois que reconhecem o mesmo lixo não são um empate.
        return saida + [
            dataclasses.replace(c, rank=(-1 - i, c.rank[1])) for i, c in enumerate(lixo)
        ]


def _constantes(arvore: ast.Module, caminho: Path) -> dict[str, Any]:
    valores: dict[str, Any] = {}
    funcoes: dict[str, int] = {}
    for no in arvore.body:
        if isinstance(no, ast.Assign) and len(no.targets) == 1:
            alvo = no.targets[0]
            if isinstance(alvo, ast.Name) and alvo.id.isupper():
                try:
                    valores[alvo.id] = ast.literal_eval(no.value)
                except ValueError:
                    continue
        elif isinstance(no, ast.FunctionDef):
            funcoes[no.name] = len(no.args.args)
    for nome in ("reconhece", "extrai"):
        if funcoes.get(nome) != 1:
            raise BibliotecaInvalida(f"{caminho}: falta a função {nome}(item) com um argumento")
    return valores


def _ler_script(caminho: Path, pacote: str) -> Script:
    return script_de_codigo(caminho.read_text(encoding="utf-8"), caminho.stem, pacote, caminho)


def script_de_codigo(codigo: str, nome: str, pacote: str, caminho: Path | None = None) -> Script:
    """Lê o contrato do script pela AST, sem executar nada (D-08). Serve à proposta (D-48)."""
    caminho = caminho or Path(f"<proposta {nome}>")
    if not _NOME_SCRIPT.match(nome):
        raise BibliotecaInvalida(f"{caminho}: nome de script inválido (use [a-z0-9_])")
    try:
        arvore = ast.parse(codigo, filename=str(caminho))
    except SyntaxError as exc:
        raise BibliotecaInvalida(f"{caminho}: erro de sintaxe: {exc}") from exc
    c = _constantes(arvore, caminho)
    tipo, versao = c.get("TIPO"), c.get("VERSAO")
    if not isinstance(tipo, str) or not tipo:
        raise BibliotecaInvalida(f"{caminho}: TIPO deve ser um texto literal")
    if not isinstance(versao, int) or versao < 1:
        raise BibliotecaInvalida(f"{caminho}: VERSAO deve ser um inteiro literal >= 1")
    formatos = tuple(c.get("FORMATOS", ()))
    if any(f not in FORMATOS for f in formatos):
        raise BibliotecaInvalida(f"{caminho}: FORMATOS aceita só {', '.join(FORMATOS)}")
    prioridade = c.get("PRIORIDADE", 0)
    if not isinstance(prioridade, int):
        raise BibliotecaInvalida(f"{caminho}: PRIORIDADE deve ser inteiro")
    return Script(
        nome=nome,
        pacote=pacote,
        tipo=tipo,
        versao=versao,
        formatos=formatos,
        motores=tuple(str(m) for m in c.get("MOTORES", ())),
        prioridade=prioridade,
        codigo=codigo,
        sha=hashlib.sha256(codigo.encode()).hexdigest(),
        caminho=caminho,
    )


@functools.lru_cache(maxsize=256)
def _schema_valido(texto: str) -> None:
    """Confere o próprio JSON Schema. O texto que já passou não é conferido de novo na recarga."""
    Draft202012Validator.check_schema(json.loads(texto))


def _ler_schema(caminho: Path) -> Schema:
    m = _NOME_SCHEMA.match(caminho.name)
    if not m:
        raise BibliotecaInvalida(f"{caminho}: nome deve ser <tipo>.v<N>.json")
    try:
        texto = caminho.read_text(encoding="utf-8")
        _schema_valido(texto)
        documento = json.loads(texto)
    except (ValueError, SchemaError) as exc:
        raise BibliotecaInvalida(f"{caminho}: schema inválido: {exc}") from exc
    try:
        plausivel = ler_regras(documento.get("x-plausivel"))
    except RegraInvalida as exc:
        raise BibliotecaInvalida(f"{caminho}: {exc}") from exc
    volateis = documento.get("x-volatil", [])
    if not isinstance(volateis, list) or not all(isinstance(v, str) for v in volateis):
        raise BibliotecaInvalida(f"{caminho}: x-volatil deve ser uma lista de caminhos")
    colecao = documento.get("x-colecao")
    if colecao is not None:
        if (
            not isinstance(colecao, dict)
            or not isinstance(colecao.get("campo"), str)
            or not isinstance(colecao.get("id"), str)
            or not isinstance(colecao.get("ordem", ""), str)
            or not isinstance(colecao.get("unico", []), list)
            or not isinstance(colecao.get("origem", ""), str)
        ):
            raise BibliotecaInvalida(f"{caminho}: x-colecao precisa de campo e id (textos)")
        colecao = Colecao(
            colecao["campo"],
            colecao["id"],
            colecao.get("ordem"),
            tuple(str(u) for u in colecao.get("unico", [])),
            colecao.get("origem"),
        )
    campos: dict[str, Campo] = {}
    listas: dict[str, Lista] = {}
    entidade = documento.get("x-entidade", {})
    if not isinstance(entidade, dict):
        raise BibliotecaInvalida(f"{caminho}: x-entidade deve ser um objeto")
    for nome, regra in entidade.items():
        if isinstance(regra, str):
            campos[nome] = Campo(regra)
        elif (
            isinstance(regra, dict)
            and "chave" not in regra
            and isinstance(regra.get("caminho"), str)
            and set(regra) <= {"caminho", "data", "lista", "todas", "complementar"}
            and all(isinstance(regra.get(k, ""), str) for k in ("data", "lista"))
            and all(isinstance(regra.get(k, False), bool) for k in ("todas", "complementar"))
            and (not regra.get("lista") or regra.get("data"))
            and (not regra.get("todas") or regra.get("lista"))
        ):
            campos[nome] = Campo(
                regra["caminho"],
                regra.get("data"),
                regra.get("lista"),
                regra.get("todas", False),
                regra.get("complementar", False),
            )
        elif (
            isinstance(regra, dict)
            and isinstance(regra.get("caminho"), str)
            and isinstance(regra.get("chave"), list)
            and regra["chave"]
            and all(isinstance(c, str) for c in regra["chave"])
            and set(regra) <= {"caminho", "chave", "sem", "lista", "complementar"}
            and isinstance(regra.get("lista", ""), str)
            and isinstance(regra.get("complementar", False), bool)
            and isinstance(regra.get("sem", []), list)
            and all(isinstance(c, str) for c in regra.get("sem", []))
        ):
            listas[nome] = Lista(
                regra["caminho"],
                tuple(regra["chave"]),
                tuple(regra.get("sem", [])),
                regra.get("lista"),
                regra.get("complementar", False),
            )
        else:
            raise BibliotecaInvalida(
                f"{caminho}: x-entidade.{nome} deve ser um caminho, {{caminho, data?, lista?, "
                "todas?, complementar?} (lista exige data; todas exige lista) ou {caminho, "
                "chave: [...], sem?: [...], lista?, complementar?}"
            )
    return Schema(
        tipo=m["tipo"],
        versao=int(m["versao"]),
        documento=documento,
        volateis=tuple(volateis),
        validador=Draft202012Validator(documento, format_checker=checker),
        desmembra=bool(documento.get("x-desmembra")),
        colecao=colecao,
        campos=campos,
        listas=listas,
        plausivel=plausivel,
    )


def _regex(config: Path, onde: str, padrao: Any) -> re.Pattern[str]:
    if not isinstance(padrao, str) or not padrao:
        raise BibliotecaInvalida(f"{config}: {onde}: padrao deve ser um texto")
    try:
        return re.compile(padrao, re.IGNORECASE)
    except re.error as exc:
        raise BibliotecaInvalida(f"{config}: {onde}: regex inválida: {exc}") from exc


def _textos(config: Path, onde: str, regra: Any, nomes: tuple[str, ...]) -> dict[str, str]:
    if not isinstance(regra, dict) or not all(isinstance(regra.get(n), str) for n in nomes):
        raise BibliotecaInvalida(f"{config}: {onde} precisa de {', '.join(nomes)} (textos)")
    return {n: regra[n] for n in nomes}


def _ler_pacote(bib: Biblioteca, config: Path) -> None:
    """Regras declarativas do pacote: prioridade, critérios, transições e marcos (D-22, D-23).

    As expressões regulares são do pacote (revisadas no git) e só servem para casar texto:
    continua não havendo código de pacote rodando na API (D-08)."""
    try:
        dados = json.loads(config.read_text(encoding="utf-8"))
        prioridade = dados["prioridade_fontes"]
    except (ValueError, KeyError, TypeError) as exc:
        raise BibliotecaInvalida(f"{config}: precisa de prioridade_fontes") from exc
    if not isinstance(prioridade, list) or not all(isinstance(f, str) for f in prioridade):
        raise BibliotecaInvalida(f"{config}: prioridade_fontes deve ser lista de textos")
    bib.prioridade_fontes += [f for f in prioridade if f not in bib.prioridade_fontes]
    transportes = dados.get("transportes", [])
    if not isinstance(transportes, list) or not all(isinstance(t, str) for t in transportes):
        raise BibliotecaInvalida(f"{config}: transportes deve ser lista de textos")
    bib.transportes |= set(transportes)
    for chave, destino in (
        ("fontes_provisorias", bib.provisorias),
        ("fontes_complementares", bib.complementares),
        ("zero_e_falta", bib.zero_e_falta),
    ):
        fontes = dados.get(chave, [])
        if not isinstance(fontes, list) or not all(isinstance(t, str) for t in fontes):
            raise BibliotecaInvalida(f"{config}: {chave} deve ser lista de textos")
        destino |= set(fontes)

    criterios = dados.get("criterios", {})
    if not isinstance(criterios, dict) or any(c not in CRITERIOS for c in criterios.values()):
        raise BibliotecaInvalida(f"{config}: criterios: campo -> {' | '.join(CRITERIOS)}")
    bib.criterios.update(criterios)

    transicoes = dados.get("transicoes", [])
    if not isinstance(transicoes, list):
        raise BibliotecaInvalida(f"{config}: transicoes deve ser uma lista")
    for i, t in enumerate(transicoes):
        onde = f"transicoes[{i}]"
        campos = _textos(config, onde, t, ("campo", "lista", "texto", "data"))
        padrao = _regex(config, onde, t.get("padrao"))
        if not {"de", "para"} <= set(padrao.groupindex):
            raise BibliotecaInvalida(f"{config}: {onde}: o padrao precisa dos grupos de e para")
        bib.transicoes.append(Transicao(padrao=padrao, **campos))

    marcos = dados.get("marcos")
    if marcos is not None:
        campos = _textos(config, "marcos", marcos, ("lista", "texto", "data"))
        regras = marcos.get("regras")
        if not isinstance(regras, list) or not regras:
            raise BibliotecaInvalida(f"{config}: marcos.regras deve ser uma lista não vazia")
        compiladas = []
        for i, r in enumerate(regras):
            onde = f"marcos.regras[{i}]"
            nome = _textos(config, onde, r, ("marco",))["marco"]
            compiladas.append((nome, _regex(config, onde, r.get("padrao"))))
        bib.marcos = Marcos(regras=tuple(compiladas), **campos)

    if (indicadores := dados.get("indicadores")) is not None:
        bib.indicadores = _ler_indicadores(config, indicadores)
        bib.indicadores_pacote = indicadores
    if (julgados := dados.get("julgamentos")) is not None:
        bib.julgamentos = _ler_julgamentos(config, julgados, bib)
    if (tabela := config.with_name("classes.json")).exists():
        _ler_classes(tabela, bib)
    fase = dados.get("fase")
    if isinstance(fase, dict) and "regras" in fase and "passos" not in fase:
        fase = None  # amostra de produção anterior à 0.62: a fase de lá não se calcula mais aqui
    if fase is not None:
        bib.fase = _ler_estado(config, "fase", fase, bib)
    if (situacao := dados.get("situacao")) is not None:
        bib.situacao = _ler_estado(config, "situacao", situacao, bib)
    _ler_tipos(config, dados.get("tipos", {}), bib)
    for nome, eventos in (bib.indicadores.encerra if bib.indicadores else {}).items():
        _conferir_eventos(config, f"indicadores.encerra.{nome}", eventos, bib)

    for campo, eventos in dados.get("mudancas", {}).items():
        _conferir_eventos(config, f"mudancas.{campo}", eventos, bib)
        bib.mudancas[campo] = tuple(eventos)
    for campo, regra in dados.get("decididos", {}).items():
        nome = _textos(config, f"decididos.{campo}", regra, ("indicador",))["indicador"]
        _conferir_eventos(config, f"decididos.{campo}", [f"indicador:{nome}"], bib)
        valores = regra.get("valores")
        if not isinstance(valores, dict) or not all(isinstance(v, bool) for v in valores.values()):
            raise BibliotecaInvalida(f"{config}: decididos.{campo}.valores: valor -> true | false")
        esperada: tuple[Any, ...] = ()
        if (e := regra.get("esperada")) is not None:
            onde = f"decididos.{campo}.esperada"
            lido = _textos(config, onde, e, ("padrao", "texto"))
            esperada = (_regex(config, onde, lido["padrao"]), tuple(e["graus"]), lido["texto"])
        bib.decididos[campo] = Decidido(nome, valores, *esperada)

    if (pedidos := dados.get("pedidos")) is not None:
        _ler_pedidos(bib, config, pedidos)

    bib.regras_pacote.append(
        {
            k: dados.get(k)
            for k in (
                *("criterios", "transicoes", "marcos", "indicadores", "fase"),
                *("mudancas", "decididos", "zero_e_falta", "situacao", "julgamentos"),
            )
            if k in dados
        }
        | ({"classes": hashlib.sha256(tabela.read_bytes()).hexdigest()} if bib.classes else {})
    )


NOME_PECA = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
NOME_SISTEMA = re.compile(r"^[a-z0-9._-]{1,60}$")
_TRIBUNAL = re.compile(r"^\d\.\d{2}$")
_CAMPO = re.compile(r"^[a-z_][a-z0-9_]{0,59}$")


def _ler_pedidos(bib: Biblioteca, config: Path, dados: Any) -> None:
    """Catálogo de peças e mapa tribunal -> sistemas (D-35). Os tipos são conferidos no fim."""
    if not isinstance(dados, dict) or not set(dados) <= {"pecas", "tribunais", "sistemas"}:
        raise BibliotecaInvalida(f"{config}: pedidos: {{pecas?, tribunais?, sistemas?}}")
    sistemas = dados.get("sistemas", {})
    if not isinstance(sistemas, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.sistemas: sistema -> {{login}}")
    for nome, info in sistemas.items():
        if (
            not NOME_SISTEMA.match(nome)
            or not isinstance(info, dict)
            or not set(info) <= {"login"}
            or not re.match(r"^https?://", str(info.get("login") or ""))
        ):
            raise BibliotecaInvalida(
                f"{config}: pedidos.sistemas.{nome}: {{login: https://...}} e nome [a-z0-9._-]"
            )
        bib.sistemas[nome] = {"login": info["login"]}
    pecas = dados.get("pecas", {})
    if not isinstance(pecas, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.pecas: nome -> {{tipos, item?, alvo?}}")
    for nome, regra in pecas.items():
        onde = f"{config}: pedidos.pecas.{nome}"
        if not NOME_PECA.match(nome):
            raise BibliotecaInvalida(f"{onde}: nome inválido (use [a-z0-9_])")
        if nome in bib.pecas:
            raise BibliotecaInvalida(f"{onde}: peça declarada em dois pacotes")
        tipos = regra.get("tipos") if isinstance(regra, dict) else None
        item = regra.get("item", {}) if isinstance(regra, dict) else None
        alvo = regra.get("alvo") if isinstance(regra, dict) else None
        por_tipo = regra.get("por_tipo", {}) if isinstance(regra, dict) else None
        exceto = regra.get("exceto_fontes", []) if isinstance(regra, dict) else None
        if (
            not isinstance(regra, dict)
            or not set(regra) <= {"tipos", "item", "alvo", "por_tipo", "exceto_fontes"}
            or not isinstance(tipos, list)
            or not tipos
            or not all(isinstance(t, str) for t in tipos)
            or not isinstance(item, dict)
            or not all(_CAMPO.match(str(k)) and isinstance(v, str) for k, v in item.items())
            or (alvo is not None and not (isinstance(alvo, str) and _CAMPO.match(alvo)))
            or not isinstance(exceto, list)
            or not all(isinstance(f, str) for f in exceto)
            or not isinstance(por_tipo, dict)
            or not set(por_tipo) <= set(tipos)
            or not all(
                isinstance(r, dict)
                and all(_CAMPO.match(str(k)) and isinstance(v, str) for k, v in r.items())
                for r in por_tipo.values()
            )
        ):
            raise BibliotecaInvalida(
                f"{onde}: {{tipos: [...], item?: {{campo: valor}}, alvo?: campo, "
                "por_tipo?: {tipo: {campo: valor}}, exceto_fontes?: [...]}"
            )
        bib.pecas[nome] = Peca(
            tuple(tipos),
            tuple(sorted(item.items())),
            alvo,
            tuple((t, tuple(sorted(r.items()))) for t, r in sorted(por_tipo.items())),
            tuple(exceto),
        )
    tribunais = dados.get("tribunais", {})
    if not isinstance(tribunais, dict):
        raise BibliotecaInvalida(f"{config}: pedidos.tribunais: J.TR -> [{{sistema, ...}}]")
    for tribunal, rotas in tribunais.items():
        onde = f"{config}: pedidos.tribunais.{tribunal}"
        if not _TRIBUNAL.match(tribunal) or not isinstance(rotas, list) or not rotas:
            raise BibliotecaInvalida(f"{onde}: chave J.TR (ex.: 8.19) e lista não vazia")
        destino = bib.tribunais.setdefault(tribunal, [])
        for i, r in enumerate(rotas):
            ok = (
                isinstance(r, dict)
                and set(r) <= {"sistema", "desde_ano", "ate_ano", "origens"}
                and isinstance(r.get("sistema"), str)
                and NOME_SISTEMA.match(r["sistema"])
                and all(
                    r.get(k) is None or (isinstance(r[k], int) and not isinstance(r[k], bool))
                    for k in ("desde_ano", "ate_ano")
                )
                and isinstance(r.get("origens", []), list)
                and all(
                    isinstance(o, str) and re.fullmatch(r"\d{4}", o) for o in r.get("origens", [])
                )
            )
            if not ok:
                raise BibliotecaInvalida(
                    f"{onde}[{i}]: {{sistema: [a-z0-9._-], desde_ano?, ate_ano?, origens?: "
                    '["OOOO"]}}'
                )
            destino.append(
                RotaSistema(
                    r["sistema"], r.get("desde_ano"), r.get("ate_ano"), tuple(r.get("origens", []))
                )
            )


_NOME_INDICADOR = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
CAMPOS_REGRA = {
    "indicador",
    "valor",
    "padrao",
    "ignorar",
    "em",
    "trecho",
    "ignorar_tipo",
    "apos",
}


def _ler_leitura(config: Path, onde: str, regra: dict[str, Any], extra: set[str]) -> Leitura:
    citacoes = regra.get("citacoes", [])
    final = regra.get("final", 4000)
    if (
        not extra <= {"tipo", "inferido", "dispositivo", "final", "citacoes"}
        or not isinstance(regra.get("tipo", ""), str)
        or not isinstance(regra.get("inferido", False), bool)
        or not isinstance(citacoes, list)
        or not isinstance(final, int)
        or final < 1
    ):
        raise BibliotecaInvalida(
            f"{config}: {onde}: {{texto, data, tipo?, inferido?, dispositivo?, final?, citacoes?}}"
        )
    return Leitura(
        tipo=regra.get("tipo"),
        inferido=regra.get("inferido", False),
        dispositivo=_regex(config, onde, regra["dispositivo"]) if "dispositivo" in regra else None,
        final=final,
        citacoes=tuple(_regex(config, f"{onde}.citacoes", c) for c in citacoes),
    )


def _lista_de_textos(valor: Any) -> bool:
    return isinstance(valor, list) and all(isinstance(x, str) for x in valor)


def _conferir_eventos(config: Path, onde: str, nomes: Iterable[str], bib: Biblioteca) -> None:
    """Marco ou indicador escrito errado faria a regra nunca valer, sem aviso."""
    marcos = {nome for nome, _ in bib.marcos.regras} if bib.marcos else set()
    indicadores = {r.indicador for r in bib.indicadores.regras} if bib.indicadores else set()
    for nome in nomes:
        if nome not in marcos and nome not in {f"indicador:{i}" for i in indicadores}:
            raise BibliotecaInvalida(f"{config}: {onde}: não há marco nem indicador {nome!r}")


_LISTAS_DO_ESTADO = (
    *("execucoes", "antes_do_tribunal", "do_recurso", "sem_sair"),
    *("da_execucao", "antes_da_execucao"),
)


def _ler_estado(config: Path, onde: str, dados: Any, bib: Biblioteca) -> Estado:
    campos = _textos(config, onde, dados, ("indicador", "inicial"))
    if not _NOME_INDICADOR.match(campos["indicador"]):
        raise BibliotecaInvalida(f"{config}: {onde}.indicador deve ser [a-z0-9_]")
    valores = dados.get("valores")
    if not isinstance(valores, dict) or campos["inicial"] not in valores:
        raise BibliotecaInvalida(f"{config}: {onde}.valores: valor -> o que ele quer dizer")
    if not isinstance(dados.get("passos"), list) or not dados["passos"]:
        raise BibliotecaInvalida(f"{config}: {onde}.passos deve ser uma lista não vazia")

    def conhecidos(lugar: str, nomes: Iterable[str]) -> None:
        for nome in nomes:
            if nome and nome not in valores:
                raise BibliotecaInvalida(f"{config}: {lugar}: {nome!r} não está em {onde}.valores")

    passos = []
    for i, p in enumerate(dados["passos"]):
        aqui = f"{onde}.passos[{i}]"
        if (
            not isinstance(p, dict)
            or not set(p) <= {"para", "entra", "de"}
            or not isinstance(p.get("para"), str)
            or not _lista_de_textos(p.get("entra"))
            or not p["entra"]
            or not _lista_de_textos(p.get("de", []))
        ):
            raise BibliotecaInvalida(f"{config}: {aqui}: {{para, entra: [...], de?: [...]}}")
        conhecidos(aqui, [p["para"], *p.get("de", [])])
        for nome in p["entra"]:
            limpo = nome.removesuffix(NO_TRIBUNAL).partition("=")[0]
            if not limpo.startswith("classe:"):
                _conferir_eventos(config, aqui, [limpo], bib)
            elif limpo.removeprefix("classe:") not in bib.tipos.get("grupo_da_classe", {}):
                raise BibliotecaInvalida(f"{config}: {aqui}: não há grupo {nome!r} em classes.json")
        passos.append(Passo(p["para"], tuple(p["entra"]), tuple(p.get("de", []))))
    da_classe = dados.get("da_classe", {})
    listas = {k: dados.get(k, []) for k in _LISTAS_DO_ESTADO}
    if not isinstance(da_classe, dict) or not all(_lista_de_textos(x) for x in listas.values()):
        raise BibliotecaInvalida(f"{config}: {onde}: da_classe: grupo -> fase; e listas de textos")
    no_tribunal, de_volta = dados.get("no_tribunal", ""), dados.get("de_volta", "")
    conhecidos(onde, [no_tribunal, de_volta, *da_classe.values(), *listas["execucoes"]])
    conhecidos(onde, listas["antes_do_tribunal"])
    return Estado(
        campos["indicador"],
        campos["inicial"],
        tuple(valores),
        tuple(passos),
        da_classe,
        tuple(listas["execucoes"]),
        no_tribunal,
        de_volta,
        tuple(listas["antes_do_tribunal"]),
        tuple(listas["do_recurso"]),
        tuple(listas["sem_sair"]),
        tuple(listas["da_execucao"]),
        tuple(listas["antes_da_execucao"]),
    )


_LISTAS_DOS_JULGAMENTOS = ("sem_resultado", "encerra", "nao_troca", "confirma", "revisao_ordem")


def _ler_vencedor(config: Path, dados: Any) -> Vencedor:
    onde = "julgamentos.vencedor"
    nomes = ("recurso", "ninguem", "a_conferir", "anula", "nao_cobra", "papel_de_recurso")
    campos = _textos(config, onde, dados, nomes)
    tabelas = {k: dados.get(k) for k in ("sentenca", "lados", "quem_recorreu", "recursos")}
    if not all(isinstance(v, dict) for v in tabelas.values()):
        raise BibliotecaInvalida(f"{config}: {onde}: tabelas em {', '.join(tabelas)}")
    return Vencedor(
        campos["recurso"],
        tabelas["sentenca"],
        tabelas["lados"],
        campos["ninguem"],
        campos["a_conferir"],
        tabelas["recursos"],
        campos["anula"],
        campos["nao_cobra"],
        tuple(
            (lado, _regex(config, f"{onde}.quem_recorreu", padrao))
            for lado, padrao in tabelas["quem_recorreu"].items()
        ),
        _regex(config, f"{onde}.papel_de_recurso", campos["papel_de_recurso"]),
    )


def _ler_julgamentos(config: Path, dados: Any, bib: Biblioteca) -> Julgamentos:
    onde = "julgamentos"
    nomes = ("execucao", "outra", "outro", "resultado", "revisao_ignora")
    campos = _textos(config, onde, dados, nomes)
    especies, revisao = dados.get("especies"), dados.get("revisao", {})
    for nome, tabela in (("especies", especies), ("revisao", revisao)):
        if not isinstance(tabela, dict) or not all(
            isinstance(v, dict) and all(isinstance(x, str) for x in v.values())
            for v in tabela.values()
        ):
            raise BibliotecaInvalida(f"{config}: {onde}.{nome}: indicador -> {{valor: texto}}")
        _conferir_eventos(config, f"{onde}.{nome}", [f"indicador:{i}" for i in tabela], bib)
    listas = {k: dados.get(k, []) for k in _LISTAS_DOS_JULGAMENTOS}
    if not all(_lista_de_textos(x) for x in listas.values()):
        quais = ", ".join(_LISTAS_DOS_JULGAMENTOS)
        raise BibliotecaInvalida(f"{config}: {onde}: listas de textos em {quais}")
    marcos = [*listas["sem_resultado"], campos["execucao"]]
    _conferir_eventos(config, f"{onde}.sem_resultado", marcos, bib)
    return Julgamentos(
        especies,
        tuple(listas["sem_resultado"]),
        campos["execucao"],
        campos["outra"],
        campos["outro"],
        campos["resultado"],
        tuple(listas["encerra"]),
        tuple(listas["nao_troca"]),
        tuple(listas["confirma"]),
        revisao,
        tuple(listas["revisao_ordem"]),
        _regex(config, f"{onde}.revisao_ignora", campos["revisao_ignora"]),
        _ler_vencedor(config, dados["vencedor"]) if "vencedor" in dados else None,
    )


def _sem_enfeite(nome: str) -> str:
    """O nome da classe como o tribunal escreve: com o código no fim, em maiúsculas, sem acento."""
    limpo = unicodedata.normalize("NFKD", nome).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", re.sub(r"\s*\(\d+\)\s*$", "", limpo)).strip()


def _ler_classes(caminho: Path, bib: Biblioteca) -> None:
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    grupos, tabela = dados.get("grupos"), dados.get("classes")
    if not isinstance(grupos, dict) or not isinstance(tabela, dict):
        raise BibliotecaInvalida(f"{caminho}: use {{grupos: {{...}}, classes: {{...}}}}")
    passagem = dados.get("de_passagem", [])
    if not _lista_de_textos(passagem) or not set(passagem) <= set(grupos):
        raise BibliotecaInvalida(f"{caminho}: de_passagem: grupos que estão em grupos")
    for codigo, linha in tabela.items():
        if not _lista_de_textos(linha) or len(linha) not in (2, 3) or linha[1] not in grupos:
            raise BibliotecaInvalida(f"{caminho}: classe {codigo}: [nome, grupo, extinta?]")
        bib.classes[codigo] = Classe(codigo, linha[0], linha[1])
    # Dois códigos com o mesmo nome: vale o que o CNJ mantém em uso.
    for codigo, linha in sorted(tabela.items(), key=lambda x: (len(x[1]), int(x[0]))):
        bib.classes_por_nome.setdefault(_sem_enfeite(linha[0]), codigo)
    bib.classes_de_passagem = tuple(passagem)
    bib.tipos["grupo_da_classe"] = grupos


def _ler_tipos(config: Path, dados: Any, bib: Biblioteca) -> None:
    """As listas fechadas, com a definição de cada valor; regra com valor de fora não carrega."""
    if not isinstance(dados, dict) or not all(
        isinstance(v, dict) and v and all(isinstance(d, str) and d for d in v.values())
        for v in dados.values()
    ):
        raise BibliotecaInvalida(f"{config}: tipos: lista -> {{valor: definição}}")
    bib.tipos |= dados
    for estado, nome in ((bib.fase, "fase"), (bib.situacao, "situacao")):
        if estado:
            texto = json.loads(config.read_text(encoding="utf-8"))[nome]["valores"]
            bib.tipos[estado.indicador] = texto
    for r in bib.indicadores.regras if bib.indicadores and dados else ():
        if r.valor is not None and r.valor not in dados.get(r.indicador, {}):
            raise BibliotecaInvalida(
                f"{config}: tipos.{r.indicador}: falta dizer o que é {r.valor!r}"
            )
    if (j := bib.julgamentos) and dados:
        usadas = {j.outra, *(e for v in j.especies.values() for e in v.values())}
        fechadas = [("julgamento", usadas), ("sentenca_revista", set(j.revisao_ordem))]
        if v := j.vencedor:
            novos = (n for t in v.recursos.values() for x in t.values() for n in x.values())
            fechadas.append(("vencedor", {v.ninguem, v.a_conferir, *v.sentenca.values(), *novos}))
        for nome, valores in fechadas:
            if faltam := valores - set(dados.get(nome, {})):
                raise BibliotecaInvalida(f"{config}: tipos.{nome}: falta {sorted(faltam)[0]!r}")


def _ler_conclui(config: Path, dados: Any, regras: list[RegraIndicador]) -> dict[str, Conclusao]:
    nomes = {r.indicador for r in regras}
    if not isinstance(dados, dict):
        raise BibliotecaInvalida(f"{config}: indicadores.conclui deve ser um objeto")
    saida = {}
    for nome, c in dados.items():
        onde = f"indicadores.conclui.{nome}"
        campos = _textos(config, onde, c, ("feito", "deduzido"))
        de = c.get("de")
        if not isinstance(de, dict) or not all(_lista_de_textos(v) for v in de.values()):
            raise BibliotecaInvalida(f"{config}: {onde}.de: indicador -> [valores]")
        if fora := {nome, *de} - nomes:
            raise BibliotecaInvalida(f"{config}: {onde}: {sorted(fora)[0]} não tem regra")
        valores = tuple((k, tuple(v)) for k, v in de.items())
        saida[nome] = Conclusao(campos["feito"], campos["deduzido"], valores)
    return saida


def _ler_indicadores(config: Path, dados: Any) -> Indicadores:
    if not isinstance(dados, dict):
        raise BibliotecaInvalida(f"{config}: indicadores deve ser um objeto")
    listas_cfg = dados.get("listas")
    if not isinstance(listas_cfg, dict) or not listas_cfg:
        raise BibliotecaInvalida(f"{config}: indicadores.listas: lista -> {{texto, data}}")
    listas = {}
    leitura = {}
    for nome, regra in listas_cfg.items():
        onde = f"indicadores.listas.{nome}"
        campos = _textos(config, onde, regra, ("texto", "data"))
        listas[nome] = (campos["texto"], campos["data"])
        if regra.get("apoio", False) not in (True, False):
            raise BibliotecaInvalida(f"{config}: {onde}.apoio: true | false")
        if extra := set(regra) - {"texto", "data", "apoio"}:
            leitura[nome] = _ler_leitura(config, onde, regra, extra)
    escolha = dados.get("escolha", {})
    if not isinstance(escolha, dict) or any(e not in ESCOLHAS for e in escolha.values()):
        raise BibliotecaInvalida(f"{config}: indicadores.escolha: nome -> recente | ordem")
    encerra = dados.get("encerra", {})
    if not isinstance(encerra, dict) or not all(_lista_de_textos(e) for e in encerra.values()):
        raise BibliotecaInvalida(f"{config}: indicadores.encerra: nome -> [marcos]")
    ruido = dados.get("ruido")
    regras_cfg = dados.get("regras")
    if not isinstance(regras_cfg, list) or not regras_cfg:
        raise BibliotecaInvalida(f"{config}: indicadores.regras deve ser uma lista não vazia")
    regras = []
    for i, r in enumerate(regras_cfg):
        onde = f"indicadores.regras[{i}]"
        nome = _textos(config, onde, r, ("indicador",))["indicador"]
        if not _NOME_INDICADOR.match(nome):
            raise BibliotecaInvalida(f"{config}: {onde}: indicador deve ser [a-z0-9_]")
        valor = r.get("valor")
        em = r.get("em", [])
        if valor is not None and not isinstance(valor, str):
            raise BibliotecaInvalida(f"{config}: {onde}: valor deve ser texto")
        if not isinstance(em, list) or any(x not in listas for x in em):
            raise BibliotecaInvalida(f"{config}: {onde}: em deve citar listas de indicadores")
        padrao = _regex(config, onde, r.get("padrao"))
        if not set(padrao.groupindex) <= {"alvo", "valor"}:
            raise BibliotecaInvalida(f"{config}: {onde}: grupos com nome aceitos: alvo e valor")
        ignorar = _regex(config, onde, r["ignorar"]) if r.get("ignorar") is not None else None
        trecho = r.get("trecho")
        if trecho not in (None, "dispositivo"):
            raise BibliotecaInvalida(f'{config}: {onde}: trecho só aceita "dispositivo"')
        tipo = _regex(config, onde, r["ignorar_tipo"]) if r.get("ignorar_tipo") else None
        apos = None
        if r.get("apos") is not None:
            textos = _textos(config, f"{onde}.apos", r["apos"], ("padrao", "documento"))
            apos = (
                _regex(config, onde, textos["padrao"]),
                _regex(config, onde, textos["documento"]),
            )
        if extra := set(r) - CAMPOS_REGRA:
            raise BibliotecaInvalida(f"{config}: {onde}: campo desconhecido: {sorted(extra)[0]}")
        regras.append(
            RegraIndicador(nome, valor, padrao, ignorar, tuple(em), i, trecho, tipo, apos)
        )
    for nome in escolha:
        if nome not in {r.indicador for r in regras}:
            raise BibliotecaInvalida(f"{config}: indicadores.escolha: {nome} não tem regra")
    return Indicadores(
        listas=listas,
        regras=tuple(regras),
        ruido=_regex(config, "indicadores.ruido", ruido) if ruido is not None else None,
        escolha=dict(escolha),
        leitura=leitura,
        declaradas=tuple(regras_cfg),
        encerra={nome: tuple(e) for nome, e in encerra.items()},
        apoio=frozenset(n for n, r in listas_cfg.items() if r.get("apoio")),
        conclui=_ler_conclui(config, dados.get("conclui", {}), regras),
    )


def trocar_regras(
    dados: dict[str, Any], trocas: dict[str, dict[str, Any]], onde: str = "indicadores"
) -> Indicadores:
    """``dados``: os indicadores do pacote. ``trocas``: indicador -> ``{regras, escolha?}`` que
    vale no lugar das regras dele (D-125). A posição do indicador é mantida."""
    antigas = list(dados["regras"])
    escolha = dict(dados.get("escolha", {}))
    for nome, troca in trocas.items():
        posicao = next((i for i, r in enumerate(antigas) if r["indicador"] == nome), len(antigas))
        novas = [{"indicador": nome, **r} for r in troca["regras"]]
        antigas = [
            *(r for r in antigas[:posicao]),
            *novas,
            *(r for r in antigas[posicao:] if r["indicador"] != nome),
        ]
        if troca.get("escolha"):
            escolha[nome] = troca["escolha"]
    return _ler_indicadores(Path(onde), {**dados, "regras": antigas, "escolha": escolha})


def ler_caminho(dados: Any, caminho: str) -> Any:
    """``a.b.c`` em dicionários aninhados; ``None`` se algum pedaço não existir."""
    atual = dados
    for parte in caminho.split("."):
        if not isinstance(atual, dict):
            return None
        atual = atual.get(parte)
    return atual


def _tem_schema(bib: Biblioteca, s: Script) -> None:
    if s.tipo not in bib.schemas:
        raise BibliotecaInvalida(f"script {s.nome}: tipo {s.tipo!r} não tem schema")


def _guardar(bib: Biblioteca, script: Script, local: bool) -> None:
    existente = bib.scripts.get(script.nome)
    if existente is not None and not local:
        raise BibliotecaInvalida(f"script {script.nome} aparece em dois pacotes")
    if existente is not None:
        vale = script.versao > existente.versao
        bib.locais.append(
            {
                "script": script.nome,
                "versao": script.versao,
                "situacao": "substitui" if vale else "ignorado",
                "com": f"{existente.nome}@{existente.versao}",
            }
        )
        if not vale:
            return
    bib.scripts[script.nome] = script


@contextlib.contextmanager
def _guardado(bib: Biblioteca, caminho: Path, local: bool) -> Iterator[None]:
    """Arquivo local com defeito fica de fora, anotado: ele não derruba o serviço (D-258). Defeito
    no pacote da imagem continua impedindo a subida, e a atualização volta sozinha."""
    try:
        yield
    except (BibliotecaInvalida, UnicodeDecodeError) as exc:
        if not local:
            raise
        nome = caminho.stem if caminho.suffix == ".py" else caminho.name
        bib.locais.append(
            {"script": nome, "versao": None, "situacao": DEFEITO, "com": str(exc)[:300]}
        )


def carregar(pastas: Iterable[Path], local: Path | None = None) -> Biblioteca:
    """``local``: o pacote local de correções aprovadas pela API (D-48), por último. Nele um
    script pode substituir o de mesmo nome do pacote da imagem, se a ``VERSAO`` for maior; se a
    imagem já trouxe versão igual ou maior (o commit chegou), o local é ignorado."""
    bib = Biblioteca()
    pastas = list(pastas)
    if local is not None and local.is_dir():
        pastas.append(local)
    for pasta in pastas:
        pasta = Path(pasta)
        if not pasta.is_dir():
            raise BibliotecaInvalida(f"pacote não encontrado: {pasta}")
        bib.pastas.append(pasta)
        config = pasta / "pacote.json"
        if config.exists():
            _ler_pacote(bib, config)
        for caminho in sorted((pasta / "schemas").glob("*.json")):
            with _guardado(bib, caminho, pasta == local):
                schema = _ler_schema(caminho)
                atual = bib.schemas.get(schema.tipo)
                if atual is None or schema.versao > atual.versao:
                    bib.schemas[schema.tipo] = schema
        for caminho in sorted((pasta / "scripts").glob("*.py")):
            if caminho.name.startswith("_"):
                continue
            with _guardado(bib, caminho, pasta == local):
                script = _ler_script(caminho, pasta.name)
                if pasta == local:
                    _tem_schema(bib, script)
                _guardar(bib, script, pasta == local)
    for s in bib.scripts.values():
        _tem_schema(bib, s)
    for nome, peca in bib.pecas.items():
        if faltam := [t for t in peca.tipos if t not in bib.schemas]:
            raise BibliotecaInvalida(f"pedidos.pecas.{nome}: tipo sem schema: {', '.join(faltam)}")
    return bib


@dataclass(frozen=True)
class Fixture:
    script: str
    caso: str
    caminho: Path
    formato: str
    esperado: Any


def fixtures(bib: Biblioteca) -> list[Fixture]:
    saida = []
    for pasta in bib.pastas:
        for caminho in sorted((pasta / "fixtures").glob("*/*")):
            formato = _EXTENSOES.get(caminho.suffix)
            if formato is None or caminho.name.endswith(".esperado.json"):
                continue
            esperado_path = caminho.with_name(caminho.stem + ".esperado.json")
            if not esperado_path.exists():
                raise BibliotecaInvalida(f"{caminho}: falta {esperado_path.name}")
            saida.append(
                Fixture(
                    script=caminho.parent.name,
                    caso=caminho.stem,
                    caminho=caminho,
                    formato=formato,
                    esperado=json.loads(esperado_path.read_text(encoding="utf-8")),
                )
            )
    return saida
