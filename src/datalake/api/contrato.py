"""O contrato de quem consome (D-118): só as rotas do cliente, com as respostas descritas.

O ``/openapi.json`` inteiro tem perto de 150 rotas, quase todas de operação. Quem integra um
software gera o código a partir deste recorte, em ``/openapi-cliente.json``. O teste
``test_contrato_bate_com_as_respostas`` compara cada modelo daqui com a resposta real.
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from fastapi import FastAPI
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from pydantic.json_schema import models_json_schema

# ``nao_pedido`` só aparece em POST /v1/processos com ``pedir=false``.
Situacao = Literal["pronto", "capturando", "em_analise", "nao_deu", "nao_pedido"]


class QuemSou(BaseModel):
    """Os campos de pedido e validade só vêm no token de cliente criado no painel."""

    papel: str
    cliente: str | None
    token: str = Field(description="impressão do token, para conferir qual é; não é o segredo")
    geral: bool = Field(default=False, description="enxerga a base inteira")
    pedidos: Literal["nao", "revisar", "direto"] | None = Field(
        default=None, description="se e como pede captura"
    )
    solicitar: bool | None = None
    contribuir: bool = Field(default=False, description="manda dados em POST /v1/contribuicoes")
    expira_em: int | None = None
    dias_restantes: int | None = None
    aviso: str | None = None
    travado: str | None = None
    avisos: list[str] = Field(
        default=[], description="por que está lento, ou o que o programa repete sem ganhar nada"
    )


class Previsao(BaseModel):
    tipico_minutos: int
    ate_minutos: int = Field(description="95% das últimas entregas couberam neste tempo")


class PecaPedida(BaseModel):
    peca: str | None = Field(description="capa, movimentos, peticao_inicial, copia_integral...")
    situacao: Situacao
    motivo: str | None = None
    previsao: Previsao | None = Field(
        default=None, description="nulo: sem histórico nesta fonte, ou a fila dela está parada"
    )
    parada: bool = Field(
        default=False, description="a fila desta fonte não anda agora; o motivo diz por quê"
    )


class Falta(BaseModel):
    codigo: str
    o_que: str
    peca: str | None = Field(description="o que pedir; nulo: a fonte já foi consultada e não tem")


class Confianca(BaseModel):
    situacao: Literal["em_dia", "conferir", "recapturar", "restrito"]
    motivos: list[str]
    proximo_passo: str | None
    ultima_captura: float | None = Field(description="segundos desde 1970")
    idade_dias: float | None
    parcial: bool
    minima: bool
    conflitos: list[str]
    pedido_em_aberto: list[str]


class Advogado(BaseModel):
    nome: str | None = None
    oab: str | None = None


class Parte(BaseModel):
    nome: str | None = None
    polo: str | None = None
    papel: str | None = None
    documento: str | None = Field(default=None, description="CPF ou CNPJ, só os dígitos")
    advogados: list[Advogado] = []


class Texto(BaseModel):
    data: str | None = None
    texto: str | None = None


class AtoDaPublicacao(BaseModel):
    tipo: str = Field(
        description="sentenca, acordao, decisao, despacho, ato_ordinatorio, certidao, edital, "
        "pauta, distribuicao ou outro"
    )
    de: Literal["tribunal", "titulo", "texto", "curador"] = Field(
        description="quem disse: o tribunal no próprio campo, o título do texto, o que o texto "
        "decide, ou a correção aceita pela equipe"
    )


class Publicacao(Texto):
    id: str | None = None
    ato: AtoDaPublicacao | None = None
    orgao: str | None = None
    link: str | None = None


class Prazo(BaseModel):
    prazo: str = Field(description="como está escrito: 15 dias, 5 dias úteis, 48 horas")
    para: str | None = Field(default=None, description="quem o texto manda agir, se ele diz")
    trecho: str


class Intimacao(BaseModel):
    data: str | None = None
    orgao: str | None = None
    link: str | None = None
    prazos: list[Prazo]
    intimados: list[str] = Field(description="os destinatários da publicação")


class PrazoLido(Prazo):
    quantidade: int
    unidade: Literal["dias", "horas"]


class IntimacaoDaBase(BaseModel):
    numero: str
    classe: str | None
    data: str | None
    id: str | None
    orgao: str | None
    tipo: str | None
    prazos: list[PrazoLido]
    intimados: list[str]
    advogados: list[Advogado]
    link: str | None


class Intimacoes(BaseModel):
    desde: str
    processos: int = Field(description="quantos têm publicação com prazo no período")
    itens: list[IntimacaoDaBase]
    proximo: int | None = Field(description="mande em inicio; nulo: acabou")


class AudienciaCurta(BaseModel):
    data: str
    hora: str | None = None
    situacao: Literal["marcada", "remarcada", "cancelada", "realizada", "nao_realizada"]
    tipo: str | None = None
    local: str | None = None
    modo: Literal["presencial", "virtual", "híbrida"] | None = None
    link: str | None = None
    era: str | None = Field(default=None, description="a data anterior, se foi remarcada")
    para: str | None = Field(default=None, description="remarcada: a data nova")
    trecho: str | None = None


class Audiencia(AudienciaCurta):
    origem: Literal["andamento", "publicacao"]
    dito_em: str = Field(description="quando a fonte informou")
    trecho: str


class AudienciaDaBase(Audiencia):
    numero: str
    classe: str | None
    orgao: str | None
    partes: list[str | None]


class Agenda(BaseModel):
    de: str
    ate: str
    total: int
    marcadas: int
    itens: list[AudienciaDaBase]
    proximo: int | None = Field(description="mande em inicio; nulo: acabou")


class AchadoNoTexto(BaseModel):
    onde: Literal["publicacoes", "andamentos", "arquivos"]
    data: str | None
    trecho: str
    link: str | None = None
    arquivo: str | None = Field(default=None, description="id: leia em /arquivos/{id}/texto")
    nome: str | None = None


class ProcessoAchado(BaseModel):
    numero: str
    classe: str | None
    orgao: str | None
    achados: list[AchadoNoTexto] = Field(description="os 3 mais novos")
    total: int


class AchadosNosTextos(BaseModel):
    q: str
    palavras: list[str]
    candidatos: int | None = Field(
        description="processos que têm as palavras, mesmo que em textos diferentes; pode vir nulo "
        "da segunda página em diante"
    )
    itens: list[ProcessoAchado]
    proximo: int | None = Field(description="mande em inicio; nulo: acabou")
    antigos_fora: bool = Field(
        default=False,
        description="há processos parados há muito tempo que a busca não olhou: repita com antigos",
    )


class LigadoLido(BaseModel):
    numero: str
    relacao: Literal["recurso", "origem", "apenso", "carta", "cumprimento", "relacionado"]
    tipo: str | None = None
    certeza: Literal["fonte", "texto", "equipe"] = Field(
        description="texto: citado num texto, confira; equipe: conferido por quem cuida da base"
    )


class Ligado(LigadoLido):
    na_base: bool
    classe: str | None = None
    orgao: str | None = None
    fase: str | None = None
    situacao: str | None = Field(default=None, description="em andamento, suspenso ou arquivado")
    ultimo: dict[str, Any] | None = Field(default=None, description="data e texto do mais novo")


class Documento(BaseModel):
    id: str | None = None
    data: str | None = None
    nome: str | None = None
    tipo: str | None = None


class ArquivoLido(BaseModel):
    id: str
    nome: str | None = None
    paginas: int | None = None
    tem_texto: bool = False


class Arquivo(ArquivoLido):
    baixar: str = Field(description="caminho do arquivo, com o mesmo token")
    ler: str | None = Field(default=None, description="caminho do texto, quando a base tem")


class Origem(BaseModel):
    fonte: str | None = None
    pesquisa: str | None = None


class ValorDeFonte(BaseModel):
    valor: Any
    fontes: list[str]


class Discordancia(BaseModel):
    campo: str
    valores: list[ValorDeFonte]


class Totais(BaseModel):
    andamentos: int
    publicacoes: int
    publicacoes_canceladas: int = Field(default=0, description="o diário retirou: não valem")
    documentos: int


class OutroLugar(BaseModel):
    sistema: str
    grau: str | None = None
    situacao: str = Field(description="migrado, mais antigo ou outra instância")
    ate: str | None = Field(default=None, description="quando saiu de lá")


class Tramitacao(BaseModel):
    sistema: str | None = Field(default=None, description="pje, eproc, esaj, projudi, dcp, portal")
    nome: str | None = None
    codigo: str | None = Field(default=None, description="no catálogo de tribunais: tjrj-1g-eproc")
    grau: str = Field(description="G1, JE, G2, TR ou SUP")
    instancia: str = Field(description="por extenso: 1º grau, 2º grau (turma recursal)")
    certeza: Literal["confirmada", "provavel"] = Field(
        description="provavel: saiu da remessa, do número ou do catálogo; nenhuma fonte o viu lá"
    )
    desde: str | None = Field(default=None, description="quando mudou de instância")
    evidencia: str | None = None
    outros: list[OutroLugar] = Field(default=[], description="onde ele esteve antes")


class DocumentoInicial(BaseModel):
    id: str | None = None
    nome: str | None = None
    data_juntada: str | None = None


class InicialEscolhida(DocumentoInicial):
    por: str = Field(description="quem disse que é a inicial: quem entregou a peça ou o tribunal")


class PeticaoInicial(BaseModel):
    situacao: Literal["texto", "link", "listada", "nao_localizada"] = Field(
        description="listada: aparece nos documentos, dá para pedir peticao_inicial"
    )
    truncado: bool | None = Field(default=None, description="só com texto: veio cortado")
    caracteres: int | None = None
    caracteres_originais: int | None = None
    documentos: list[DocumentoInicial] = Field(
        default=[], description="os que o tribunal chama de petição inicial: mais de um, confira"
    )
    escolhido: InicialEscolhida | None = Field(
        default=None, description="o documento lido como inicial; vazio: ninguém disse qual é"
    )
    proximos: list[DocumentoInicial] = Field(
        default=[],
        description="os outros do primeiro dia: o tribunal erra o tipo, e a inicial pode ser um",
    )


class Magistrado(BaseModel):
    nome: str
    grau: str | None = Field(default=None, description="G1, G2, JE, TR: os graus não se misturam")
    vezes: int = Field(description="em quantos atos; o mesmo ato em duas fontes conta uma vez")
    atos: dict[str, int] = Field(default={}, description="despacho, decisao, sentenca")
    ultimo: str | None = None
    fontes: list[str] = []


class SistemaDoTribunal(BaseModel):
    sistema: str
    link: str = Field(description="a entrada do sistema no tribunal")


class PeloNumero(BaseModel):
    tribunal: str | None = None
    uf: str | None = Field(None, description="o TRT de dois estados diz os dois: AM ou RR")
    ano: int
    nasceu_em: str = Field(description="1ª instância, 2ª instância ou tribunal superior")
    sistemas: list[SistemaDoTribunal] = Field(description="onde procurar, do mais provável")


class Ganhou(BaseModel):
    """Quem ganhou, até onde a base sabe (D-334)."""

    quem: Literal["parte autora", "parte ré", "em parte", "acordo", "sem vencedor", "a conferir"]
    dito: str = Field(description="a mesma coisa em palavras, pronta para a tela")
    nomes: list[str] = Field(default=[], description="de quem ganhou, até 3")
    por_que: str
    certeza: Literal["lida", "deduzida", "a conferir"] = Field(
        description="deduzida: não se diz de quem era o recurso; a conferir: leia a decisão"
    )
    definitivo: bool = Field(description="falso: ainda pode mudar")
    data: str
    trecho: str | None = None


class Julgamento(BaseModel):
    """Uma decisão que julgou algo. Os valores aceitos: ``tipos`` em /v1/analises/colunas."""

    data: str
    especie: str = Field(description="mérito, sem mérito, acordo, recurso, embargos de declaração")
    resultado: str = Field(description="procedente, não provido... ou não informado")
    fase: str | None = None
    instancia: str | None = None


class JulgamentoLido(Julgamento):
    lista: str | None = Field(default=None, description="movimentos ou publicacoes")
    evidencia: str | None = Field(default=None, description="o trecho que diz isso")


class TrechoDoCaminho(BaseModel):
    desde: str | None = Field(description="nula: só a capa diz, e não há andamento com a data")
    fase: str
    situacao: str | None = None
    evidencia: str | None = None


class ClasseDoCnj(BaseModel):
    codigo: str
    nome: str
    grupo: str = Field(description="conhecimento, cumprimento, execucao, recurso...")


class Classes(BaseModel):
    atual: ClasseDoCnj | None = None
    original: ClasseDoCnj | None = Field(default=None, description="a do começo do processo")
    desatualizada: bool = Field(
        default=False, description="a cobrança começou e o tribunal não trocou a classe"
    )


class FichaSimples(BaseModel):
    numero: str
    dados: dict[str, Any] = Field(description="classe, orgao_julgador, valor_causa, tribunal...")
    tramitacao: Tramitacao | None = Field(
        default=None, description="em que sistema e instância o processo está hoje"
    )
    pelo_numero: PeloNumero | None = Field(
        default=None, description="o que o número do processo diz, mesmo sem captura"
    )
    inicial: PeticaoInicial | None = Field(
        default=None, description="se a petição inicial está na base, e como"
    )
    resultado: str | None = Field(default=None, description="o de hoje, em palavras")
    ganhou: Ganhou | None = Field(default=None, description="nulo: ninguém julgou ainda")
    julgamentos: list[JulgamentoLido] = Field(default=[], description="do mais antigo ao mais novo")
    caminho: list[TrechoDoCaminho] = Field(default=[], description="fases por que passou, com data")
    classes: Classes | None = Field(default=None, description="pela tabela do CNJ")
    partes: list[Parte]
    magistrados: list[Magistrado] = Field(
        default=[], description="quem decide no processo, do que mais aparece ao que menos aparece"
    )
    indicadores: dict[str, dict[str, Any]]
    andamentos: list[Texto] = Field(description="os 20 mais novos; todos em /andamentos")
    publicacoes: list[Publicacao] = Field(description="as 5 mais novas")
    intimacoes: list[Intimacao] = Field(
        default=[], description="as 5 mais novas com prazo escrito; o vencimento não é calculado"
    )
    audiencias: list[Audiencia] = Field(
        default=[], description="da mais distante para a mais antiga; veja situacao"
    )
    ligados: list[Ligado] = Field(default=[], description="recurso, origem, apenso")
    documentos: list[Documento]
    arquivos: list[Arquivo]
    totais: Totais
    anotacoes: dict[str, Any]
    etiquetas: list[str]
    fontes: dict[str, list[str]] = Field(description="de onde veio cada item de dados")
    origens: list[Origem]
    discordam: list[Discordancia] = Field(description="o que cada fonte disse, quando difere")
    falta: list[Falta]
    confianca: Confianca | None
    lido_por_ia: list[str] = Field(
        default=[], description="itens de dados e indicadores que vieram da leitura de uma IA"
    )


class ProcessoPedido(BaseModel):
    numero: str
    situacao: Literal["pronto", "capturando", "em_analise", "nao_deu", "invalido"]
    motivo: str | None = Field(default=None, description="só quando o número é inválido")
    pedidos: list[PecaPedida] = []
    outros_pedidos: list[str] = Field(
        default=[], description="com pedir=false: peças já pedidas, fora das que você conferiu"
    )
    aviso: str | None = None
    ficha: FichaSimples | dict[str, Any] | str | None = Field(
        default=None, description="no formato pedido; vem também enquanto a nova não chega"
    )


class Processos(BaseModel):
    contagem: dict[str, int]
    itens: list[ProcessoPedido]
    faltam: list[str] = Field(description="a ficha não coube nesta resposta: peça à parte")


class SemFicha(BaseModel):
    detail: str
    situacao: Situacao | None = Field(default=None, description="se você já pediu")
    pedidos: list[PecaPedida] = []
    proximo_passo: str | None = None


class ProcessoListado(BaseModel):
    entidade: str
    atualizado_em: float
    fontes: list[str]
    tipos: list[str]
    registros: int
    conflitos: int
    etiquetas: list[str]
    ultimo_evento: str | None
    resumo: dict[str, Any]
    partes: list[str]
    polos: list[str | None] = Field(description="o polo de cada parte, na mesma ordem")
    indicadores: list[Any]
    fase: str | None = Field(None, description="em que ponto está, lida dos andamentos")
    situacao: str | None = Field(None, description="em andamento, suspenso ou arquivado")
    resultado: str | None = Field(None, description="o de hoje, em palavras")
    vencedor: str | None = Field(None, description="quem ganhou, até aqui")
    tramitacao: str | None = Field(None, description="onde está hoje: eproc, 1º grau")
    uf: str | None = Field(None, description="estado, pelo número do processo")
    nasceu_em: int | None = Field(None, description="instância de origem; 3 = tribunal superior")
    inicial: PeticaoInicial | None = Field(None, description="se a petição inicial está na base")


class Lista(BaseModel):
    itens: list[ProcessoListado]
    proximo: str | None = Field(description="mande em depois_de; nulo: acabou")


class Fichas(BaseModel):
    contagem: dict[str, int]
    itens: list[dict[str, Any]] = Field(
        description="numero, estado e a ficha; com formato=resumida, ``ficha`` é FichaObjetiva"
    )
    faltam: list[str]
    proximo: str | None = Field(
        default=None, description="sem numeros: guarde e mande em depois_de na próxima vez"
    )
    mais: bool | None = Field(default=None, description="sem numeros: há outra página agora")
    na_carteira: int | None = Field(
        default=None, description="na última página: quantos processos a carteira tem"
    )


class Andamentos(BaseModel):
    entidade: str
    lista: Literal["andamentos", "publicacoes"]
    total: int
    encontrados: int
    itens: list[dict[str, Any]]
    proximo: int | None = Field(description="mande em depois_de; nulo: acabou")


class Arquivos(BaseModel):
    entidade: str
    arquivos: list[dict[str, Any]]


class TextoDoArquivo(BaseModel):
    entidade: str
    id: str
    peca: str
    nome: str | None
    fonte: str
    paginas: int | None
    truncado: bool = Field(description="o texto já chegou cortado de quem capturou")
    caracteres_originais: int
    caracteres: int
    recortado: bool = Field(description="ficou texto de fora desta resposta")
    proximo: int | None = Field(description="mande em inicio; nulo: acabou")
    atencao: str | None = Field(
        default=None, description="um trecho que parece recado para uma IA. Pode não ser: confira"
    )
    texto: str


class LinhaDoDia(BaseModel):
    alvo: str = Field(description="número do processo; ou a pessoa, em busca e contato")
    quando: float
    o_que: list[str]


class GrupoDoDia(BaseModel):
    grupo: str
    titulo: str
    total: int
    itens: list[LinhaDoDia]


class ResumoDoDia(BaseModel):
    desde: float
    ate: float
    total: int
    cortado: bool = Field(description="período grande demais: o mais antigo ficou de fora")
    grupos: list[GrupoDoDia] = Field(description="do mais importante para o menos")
    proximo: int = Field(description="mande em desde de /v1/eventos para seguir daqui")


class Chegada(BaseModel):
    numero: str
    etiqueta: str
    chegou_em: float
    procurado: str | None = Field(description="CPF, CNPJ, OAB ou nome que levou até ele")
    onde: str | None = Field(description="onde a busca foi feita")
    classe: str | None
    etapa: Literal[
        "so_numero", "captura_pedida", "captura_falhou", "incompleta", "completa", "segredo"
    ]
    inicial: Literal["pedida", "falhou", "na_ficha", "listada", "sem_pedido"]
    conferir: list[str] = Field(description="o que uma pessoa precisa olhar")


class Chegadas(BaseModel):
    desde: float
    ate: float
    total: int
    cortado: bool = Field(description="há mais do que o limite: diminua o período")
    etapas: dict[str, int]
    itens: list[Chegada]


class Evento(BaseModel):
    id: int
    quando: float
    tipo: str
    entidade: str | None
    pessoa: str | None
    detalhes: dict[str, Any]


class Eventos(BaseModel):
    itens: list[Evento]
    proximo: int = Field(description="guarde e mande em depois_de")


class PecaProtocolada(BaseModel):
    id: int
    peca: str
    situacao: Situacao
    motivo: str | None = None


class Protocolo(BaseModel):
    id: int
    numero: str
    situacao: Situacao
    itens: list[PecaProtocolada] = []
    aviso: str | None = None


class Pedido(PecaPedida):
    id: int
    cliente: str
    numero: str
    criado_em: float
    pedido_em: str
    baixar: str | None = None


class Pedidos(BaseModel):
    itens: list[Pedido]
    proximo: int | None


class DadoAusente(BaseModel):
    codigo: str
    o_que: str
    processos: int
    da_para_pedir: int
    pecas: list[str]
    numeros: list[str] = Field(description="quais são, quando são poucos")


class Faltas(BaseModel):
    processos: int
    minimas: int = Field(description="só com o número ou pouco mais")
    itens: list[DadoAusente]


class Vigia(BaseModel):
    """Uma OAB, CPF, CNPJ ou nome acompanhado. O processo achado entra na carteira."""

    id: int
    por: Literal["oab", "cpf", "cnpj", "nome"]
    papel: Literal["representante"] | None = Field(
        default=None, description="representante: o CPF ou o nome é do advogado. Vazio: da parte"
    )
    busca: str = Field(default="", description="o que se procura, em palavras")
    valor: str
    etiqueta: str
    dias: int = Field(description="busca de novo a cada N dias")
    uma_vez: bool = Field(default=False, description="busca uma vez em cada lugar e termina")
    desde: str
    estado: Literal["ativa", "pausada", "em_analise", "recusada", "encerrada"] = Field(
        description="encerrada: passou do último dia, ou já rodou a sua vez; peça de novo"
    )
    ate: str | None = Field(default=None, description="último dia de busca; nulo: sem fim")
    empresa: str | None = Field(
        default=None, description="a razão social do CNPJ, usada onde só se busca por nome"
    )
    entrega: Literal["chegada", "andamentos", "inicial", "acervo"] = Field(
        default="chegada",
        description="o que vem de cada processo que chegar. acervo: a lista inteira a cada busca",
    )
    motivo: str | None = Field(description="por que espera a equipe, ou por que foi recusada")
    trazidos: int = Field(description="processos novos até aqui")
    criado_em: float
    ultima_em: float | None = Field(description="última busca, em segundos desde 1970")
    atrasada: bool
    busca_automatica: bool = Field(description="falso: a equipe ainda não busca por isto sozinha")
    aviso: str | None = None


class Vigias(BaseModel):
    itens: list[Vigia]


class NoAcervo(BaseModel):
    numero: str
    situacao: Literal["ativo", "encerrado"] | None = Field(description="nulo: a fonte não disse")
    base: str | None = Field(description="o que a fonte escreveu")
    ultimo_movimento: str | None = Field(description="AAAA-MM-DD")
    mudou: Literal["entrou", "encerrou", "reabriu", "sumiu"] | None = Field(
        description="desde a busca anterior, ou desde a data pedida. sumiu: a busca não o trouxe"
    )
    tribunal: str | None
    classe: str | None
    orgao_julgador: str | None


class Mudancas(BaseModel):
    entrou: int
    encerrou: int
    reabriu: int
    sumiu: int


class Acervo(BaseModel):
    """Os processos de quem se vigia com ``entrega`` acervo."""

    vigia: int
    valor: str
    etiqueta: str
    ultima_em: float | None = Field(description="última busca; nulo: ainda nenhuma")
    total: int
    ativos: int
    encerrados: int
    nao_informados: int
    mudancas: Mudancas
    itens: list[NoAcervo]


class VigiaEncerrada(BaseModel):
    removida: int
    alvo: str


class ItemContribuido(BaseModel):
    item: int = Field(description="a posição no que você mandou, a partir de 0")
    numero: str
    situacao: Literal["na_ficha", "guardada", "lendo", "recusada"] = Field(
        description="guardada: não deu para ler e a equipe recebeu; lendo: consulte em "
        "/v1/contribuicoes/{codigo}; recusada: não foi gravada, corrija e mande de novo"
    )
    tipo: str | None = None
    parser: str | None = None
    motivo: str | None = None
    dica: str | None = Field(default=None, description="o que fazer")


class ProcessoContribuido(BaseModel):
    numero: str
    em_segredo: bool = Field(description="a ficha traz só o que veio nesta chamada")
    na_carteira: bool = Field(description="dá para ler de novo e recebe aviso de mudança")
    aviso: str | None = None
    ficha: FichaSimples | None = Field(description="nula: nada foi lido deste processo ainda")


class Contribuicao(BaseModel):
    contribuicao: str | None = Field(
        description="guarde para desfazer; nulo: nada novo foi gravado"
    )
    contagem: dict[str, int] = Field(description="itens por situação")
    processos: list[ProcessoContribuido]
    itens: list[ItemContribuido]


class AtoLido(AtoDaPublicacao):
    trecho: str | None = None


class IndicadorLido(BaseModel):
    valor: Any
    montante: float | None = Field(default=None, description="em reais, quando há")
    trecho: str | None = None


class PublicacaoLida(BaseModel):
    item: int = Field(description="a posição no que você mandou, a partir de 0")
    codigo: str | int | None = Field(description="o do seu sistema, como veio")
    numero: str | None
    id: str | None = Field(description="desta publicação no Datalake: é o da correção")
    situacao: Literal["na_ficha", "guardada", "lendo", "recusada"]
    motivo: str | None = None
    dica: str | None = Field(default=None, description="o que fazer")
    nova: bool | None = Field(
        default=None, description="falso: a base já a tinha; nulo: não se diz (segredo, ensaio)"
    )
    cancelada: bool = Field(default=False, description="o diário a retirou: prazo não vale")
    ato: AtoLido | None = None
    prazos: list[Prazo] = Field(default=[], description="como está escrito; sem vencimento")
    audiencias: list[AudienciaCurta] = []
    indicadores: dict[str, IndicadorLido] = Field(
        default={}, description="desfecho, liminar, trânsito em julgado e outros resultados"
    )


class UltimoFato(BaseModel):
    data: str | None = None
    tipo: Literal["andamento", "publicacao"]
    o_que: str | None = None


class SituacaoAtual(BaseModel):
    fase: str | None = None
    situacao: str | None = Field(default=None, description="em andamento, suspenso ou arquivado")
    resultado: str | None = Field(default=None, description="o de hoje, em palavras")
    desfecho: str | None = Field(default=None, description="o da última sentença")
    sentenca_revista: str | None = Field(
        default=None, description="o que o recurso fez com ela: mantida, reformada, anulada"
    )
    sistema: str | None = None
    instancia: str | None = None
    certeza: Literal["confirmada", "provavel"] | None = None
    ultimo: UltimoFato | None = None


class PrazoAberto(Prazo):
    publicado_em: str | None


class ASeguir(BaseModel):
    prazos: list[PrazoAberto] = Field(
        description="os que ainda podem estar correndo, dos últimos 60 dias"
    )
    audiencias: list[AudienciaCurta] = Field(description="marcadas, de hoje em diante")


class Fato(BaseModel):
    data: str
    tipo: Literal["julgamento", "decisao", "audiencia", "parte", "andamento"]
    o_que: str = Field(description="em palavras: Sentença: improcedente")
    trecho: str | None = Field(default=None, description="o pedaço que diz isso, até 240 letras")
    publicado_em: str | None = Field(default=None, description="quando saiu no diário")


class Etapa(BaseModel):
    etapa: str | None = None
    desde: str | None = None


class Quantia(BaseModel):
    o_que: str
    valor: float
    data: str | None = None


class AdvogadoCurto(BaseModel):
    nome: str | None = None
    oab: str | None = None


class ParteCurta(BaseModel):
    nome: str | None = None
    polo: str | None = None
    papel: str | None = None
    advogados: list[AdvogadoCurto] = Field(default=[], description="os 3 primeiros")


class IndicadorDaFicha(BaseModel):
    valor: Any
    montante: float | None = None
    data: str | None = None


class LigadoCurto(BaseModel):
    numero: str
    relacao: str | None = None
    certeza: str | None = None


class TotaisDaFicha(Totais):
    partes: int


class ConfiancaCurta(BaseModel):
    situacao: str
    motivos: list[str] = []


class Depois(BaseModel):
    etapa: str
    pct: int = Field(description="de quantos, em cada 100 que saíram desta etapa")


class DoRecurso(BaseModel):
    muda_pct: int = Field(description="em quantos recursos, de cada 100, a sentença mudou")
    casos: int
    onde: str


class OQueEsperar(BaseModel):
    """O que costuma acontecer com processos parecidos (D-340). Não é prazo nem promessa."""

    dito: str = Field(description="tudo em palavras, pronto para a tela")
    etapa: str
    desde: str | None = None
    ha_dias: int | None = Field(default=None, description="até a última consulta ao tribunal")
    metade_em_dias: int | None = Field(description="metade sai desta etapa em até tantos dias")
    tres_quartos_em_dias: int | None = Field(description="3 de cada 4; nulo: não dá para saber")
    demorando: bool = Field(
        description="passou em mais de 30 dias do tempo em que 3 de cada 4 saem"
    )
    depois: list[Depois] = Field(description="as etapas que costumam vir, até 3")
    recurso: DoRecurso | None = None
    casos: int = Field(description="com quantos processos comparou; mínimo de 20")
    onde: str = Field(description="a vara; com poucos casos nela, a classe ou o tribunal")


class FichaObjetiva(BaseModel):
    """A ficha resumida: o processo numa tela. A inteira: /v1/entidades/{numero}."""

    numero: str
    tribunal: str | None = None
    classe: str | None = None
    classe_original: str | None = Field(default=None, description="a do começo, pela tabela do CNJ")
    classe_desatualizada: bool | None = None
    orgao_julgador: str | None = None
    comarca: str | None = None
    magistrado: str | None = Field(default=None, description="quem mais decide no processo")
    valor_causa: float | None = None
    distribuido_em: str | None = None
    situacao: SituacaoAtual
    a_seguir: ASeguir
    esperar: OQueEsperar | None = Field(
        default=None, description="nulo: arquivado, suspenso, em segredo ou menos de 20 casos"
    )
    julgamentos: list[Julgamento] = Field(description="até 6, do mais novo para o mais antigo")
    ganhou: Ganhou | None = Field(description="nulo: ainda não houve sentença com resultado")
    caminho: list[Etapa] = Field(description="as etapas por que passou, com a data")
    historico: list[Fato] = Field(
        description="até 12, do mais novo para o mais antigo: cada fato uma vez, sem expediente"
    )
    valores: list[Quantia] = Field(description="cada quantia com o nome: valor da causa, acordo")
    indicadores: dict[str, IndicadorDaFicha]
    partes: list[ParteCurta] = Field(description="as 10 primeiras; quantas são está em totais")
    ligados: list[LigadoCurto]
    totais: TotaisDaFicha
    falta: list[str] = Field(description="códigos do que a base ainda não tem")
    discordam: list[str] = Field(description="campos em que as fontes dizem coisas diferentes")
    confianca: ConfiancaCurta | None


class CapturaPedida(BaseModel):
    situacao: Literal[
        "nao_precisa", "seria_pedida", "pronto", "capturando", "em_analise", "nao_deu"
    ]
    motivo: str | None = None


class ProcessoDaPublicacao(BaseModel):
    numero: str
    em_segredo: bool = Field(description="a ficha traz só o que veio nesta chamada")
    na_carteira: bool
    mudou: list[str] | None = Field(
        description="em frases, o que esta chamada mudou na ficha; nulo: não se diz"
    )
    aviso: str | None = None
    ficha: FichaObjetiva | None = Field(description="nula: nada foi lido deste processo ainda")
    captura: CapturaPedida | None = Field(default=None, description="só com pedir_captura")


class PublicacoesRecebidas(BaseModel):
    contribuicao: str | None = Field(
        description="guarde para desfazer; nulo: ensaio, ou nada novo foi gravado"
    )
    ensaio: bool
    contagem: dict[str, int] = Field(description="publicações por situação")
    publicacoes: list[PublicacaoLida]
    processos: list[ProcessoDaPublicacao]


class CorrecaoRecebida(BaseModel):
    item: int
    numero: str
    publicacao: str
    campo: str
    id: int | None
    situacao: Literal["aberta", "ja_e_assim", "invalida"] = Field(
        description="aberta: espera a equipe; ja_e_assim: a leitura já dizia isso"
    )
    dito: Any = Field(description="o que a leitura diz hoje; false: não achou")
    dica: str | None


class CorrecoesRecebidas(BaseModel):
    itens: list[CorrecaoRecebida]


class Correcao(BaseModel):
    id: int
    numero: str
    publicacao: str
    campo: str
    dito: Any
    certo: Any
    trecho: str | None
    usuario: str | None
    criado_em: float
    estado: Literal["aberta", "aceita", "recusada"]
    decidido_em: float | None


class Correcoes(BaseModel):
    itens: list[Correcao]
    proximo: int | None = Field(description="mande em depois_de; nulo: acabou")


class ContagemDaContribuicao(BaseModel):
    capturas: int
    processos: int
    na_ficha: int
    pendentes: int
    lendo: int
    descartadas: int


class ContribuicaoFeita(BaseModel):
    codigo: str
    nome: str = Field(description="usuário e o código que você mandou")
    autor: str
    etiquetas: list[str]
    criado_em: float
    desfeito_em: float | None
    desfeito_por: str | None
    contagem: ContagemDaContribuicao


class Contribuicoes(BaseModel):
    contribuicoes: list[ContribuicaoFeita]


class ContribuicaoDesfeita(BaseModel):
    codigo: str
    nome: str
    aplicado: bool = Field(description="falso: só mostrou o que sairia")
    contagem: ContagemDaContribuicao | None = None
    somem: int | None = Field(default=None, description="processos que só existiam por ela")
    ficam: int | None = None
    processos: int | None = None
    restam: int | None = Field(default=None, description="repita até zero")
    parciais: list[str] = []


# Na ordem em que alguém começa: nome da rota -> resposta de sucesso.
ROTAS: dict[str, type[BaseModel] | None] = {
    "quem_sou": QuemSou,
    "obter_processos": Processos,
    "entidade": FichaSimples,
    "listar_entidades": Lista,
    "varias_fichas": Fichas,
    "andamentos": Andamentos,
    "listar_arquivos": Arquivos,
    "ler_arquivo": TextoDoArquivo,
    "baixar_arquivo": None,
    "resumo_do_dia": ResumoDoDia,
    "o_que_chegou": Chegadas,
    "ver_eventos": Eventos,
    "buscar_nos_textos": AchadosNosTextos,
    "intimacoes": Intimacoes,
    "audiencias": Agenda,
    "solicitar_captura": Protocolo,
    "listar_solicitacoes": Pedidos,
    "vigiar": Vigia,
    "listar_vigias": Vigias,
    "ver_acervo": Acervo,
    "parar_de_vigiar": VigiaEncerrada,
    "o_que_falta": Faltas,
    "contribuir": Contribuicao,
    "receber_publicacoes": PublicacoesRecebidas,
    "corrigir_publicacao": CorrecoesRecebidas,
    "listar_correcoes": Correcoes,
    "listar_contribuicoes": Contribuicoes,
    "desfazer_contribuicao": ContribuicaoDesfeita,
}
_REF = "#/components/schemas/"
_INTRO = """\
As rotas de quem consome os dados. Mande `Authorization: Bearer <token>` em toda chamada.

Comece por `POST /v1/processos`: entrega o que está em dia e pede a captura do resto. Repetir a
mesma chamada acompanha o pedido, sem duplicar; com `pedir=false` ela só lê. Parâmetro que não
existe é erro 422, com o nome certo. As respostas podem ganhar campos novos: ignore o
que não conhecer. O passo a passo está em `/v1/receitas`.
"""


def _citados(no: Any) -> set[str]:
    if isinstance(no, dict):
        achados = set().union(*(_citados(v) for v in no.values()))
        ref = no.get("$ref")
        return achados | ({ref.removeprefix(_REF)} if isinstance(ref, str) else set())
    if isinstance(no, list):
        return set().union(*(_citados(v) for v in no))
    return set()


def montar(app: FastAPI) -> dict[str, Any]:
    inteiro = app.openapi()
    onde = {
        rota.name: (rota.path_format, next(iter(rota.methods or ())).lower())
        for rota in app.routes
        if isinstance(rota, APIRoute) and rota.name in ROTAS
    }
    modelos = [m for m in ROTAS.values() if m is not None] + [SemFicha]
    _, definicoes = models_json_schema(
        [(m, "serialization") for m in modelos], ref_template=_REF + "{model}"
    )
    caminhos: dict[str, Any] = {}
    for nome, modelo in ROTAS.items():
        caminho, metodo = onde[nome]
        operacao = copy.deepcopy(inteiro["paths"][caminho][metodo])
        operacao["tags"] = ["cliente"]
        operacao["operationId"] = nome
        if modelo is not None:
            certo = next(c for c in operacao["responses"] if c.startswith("2"))
            esquema = {"$ref": _REF + modelo.__name__}
            operacao["responses"][certo]["content"] = {"application/json": {"schema": esquema}}
        if nome == "entidade":
            for p in operacao["parameters"]:
                if p["name"] == "formato":  # é o formato que este contrato descreve
                    p["required"] = True
                    p["example"] = "simples"
            operacao["responses"]["404"] = {
                "description": "Sem ficha para este token",
                "content": {"application/json": {"schema": {"$ref": _REF + "SemFicha"}}},
            }
        caminhos.setdefault(caminho, {})[metodo] = operacao
    disponiveis = {**inteiro["components"]["schemas"], **definicoes["$defs"]}
    usados: set[str] = set()
    novos = _citados(caminhos)
    while novos:
        usados |= novos
        novos = _citados([disponiveis[n] for n in novos]) - usados
    return {
        "openapi": inteiro["openapi"],
        "info": {**inteiro["info"], "title": "Datalake: consumo", "description": _INTRO},
        "paths": caminhos,
        "components": {
            **inteiro["components"],
            "schemas": {n: disponiveis[n] for n in sorted(usados)},
        },
    }


def registrar(app: FastAPI) -> None:
    pronto: dict[str, Any] = {}

    @app.get("/openapi-cliente.json", include_in_schema=False)
    def openapi_cliente() -> dict[str, Any]:
        if not pronto:  # montado uma vez, já com todas as rotas registradas
            pronto.update(montar(app))
        return pronto

    @app.get("/docs/cliente", include_in_schema=False)
    def docs_cliente() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url="/openapi-cliente.json", title="Datalake: rotas do cliente"
        )
