"""O corpo de cada pedido da API: o que as rotas aceitam receber."""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import Query
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from .. import coletores, pedidos, trabalhos
from ..analises import Filtro
from ..chaves import normalizar_entidade
from ..entender import Valor, lista_de_numeros, lista_de_pecas
from ..ingestao import Entrada

RelacaoDita = Literal[
    "recurso",
    "origem",
    "apenso",
    "carta",
    "cumprimento",
    "relacionado",
    "separado",
    "automatico",
]
TEXTO_CURTO = r"^[A-Za-z0-9._@-]{1,80}$"
# Toda lista continua do mesmo jeito: ``depois_de`` = o ``proximo`` recebido (D-239).
Continuar = Annotated[
    int, Query(ge=0, le=2**53, description="para continuar: o ``proximo`` recebido")
]


class BrutoIn(BaseModel):
    """Uma captura. Mande ``chave`` ou, se preferir, ``fonte`` + ``entidade`` + ``tipo`` (D-40)."""

    chave: str | None = Field(default=None, max_length=300, description="fonte:entidade:tipo")
    fonte: str | None = Field(default=None, max_length=80, description="sem chave: ex. tjrn-pje-1g")
    entidade: str | None = Field(default=None, max_length=200, description="sem chave: o CNJ")
    tipo: str | None = Field(default=None, max_length=80, description="sem chave: ex. capa")
    conteudo: str | dict[str, Any] | list[Any] = Field(
        description="HTML, texto ou JSON (texto ou objeto) como foi capturado"
    )
    origem: str | None = Field(default=None, max_length=2000, description="URL ou sistema")
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    formato: Literal["html", "json", "texto"] | None = None
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    etiquetas: str | list[Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list,
        max_length=2000,
        description='etiquetas da entidade (D-21, D-45): lista ou "cliente_x;novo_processo"',
    )
    metadados: dict[str, Any] | None = None
    historico: bool = False
    capturado_em: datetime | None = None
    coletor: str | None = Field(
        default=None,
        pattern=rf"^{coletores.DECLARADO.pattern}$",
        description="o script que trouxe: nome, nome@versao ou nome#digital (D-130)",
    )

    @model_validator(mode="after")
    def _montar_chave(self) -> BrutoIn:
        if self.historico and (
            not self.capturado_em
            or self.capturado_em.utcoffset() is None
            or self.capturado_em.timestamp() > time.time()
        ):
            raise ValueError("carga histórica exige capturado_em passado com fuso")
        partes = (self.fonte, self.entidade, self.tipo)
        if self.chave is None:
            if not all(partes):
                raise ValueError("envie chave (fonte:entidade:tipo) ou fonte, entidade e tipo")
            self.chave = ":".join(p.strip() for p in partes if p)
        elif any(partes):
            raise ValueError("envie chave ou fonte/entidade/tipo, não os dois")
        return self

    def entrada(self) -> Entrada:
        dados = self.model_dump(exclude={"fonte", "entidade", "tipo"})
        return Entrada(**dados)


# A remessa aberta em ``POST /v1/envios``: acompanha e desfaz tudo o que veio com ela (D-187).
Remessa = Annotated[str | None, Field(default=None, max_length=16, description="POST /v1/envios")]


class LoteIn(BaseModel):
    itens: list[BrutoIn] = Field(min_length=1)
    envio: Remessa = None


class ClassificadoIn(BaseModel):
    """Dado já no formato do schema do tipo, classificado por um serviço externo (D-65)."""

    chave: str | None = Field(default=None, max_length=300, description="fonte:entidade:tipo")
    fonte: str | None = Field(default=None, max_length=80, description="quem trouxe o dado")
    entidade: str | None = Field(default=None, max_length=200, description="o CNJ")
    tipo: str | None = Field(default=None, max_length=80, description="capa, movimentacao...")
    dados: dict[str, Any] = Field(description="no formato de GET /v1/tipos/{tipo}/schema")
    origem: str | None = Field(default=None, max_length=2000)
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    etiquetas: str | list[Annotated[str, Field(max_length=2000)]] = Field(
        default_factory=list, max_length=2000
    )
    capturado_em: datetime | None = None
    autor: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9._-]{0,39}$")

    @model_validator(mode="after")
    def _montar_chave(self) -> ClassificadoIn:
        partes = (self.fonte, self.entidade, self.tipo)
        if self.chave is None:
            if not all(partes):
                raise ValueError("envie chave (fonte:entidade:tipo) ou fonte, entidade e tipo")
            self.chave = ":".join(p.strip() for p in partes if p)
        elif any(partes):
            raise ValueError("envie chave ou fonte/entidade/tipo, não os dois")
        return self

    def entrada(self) -> Entrada:
        assert self.chave is not None
        return Entrada(
            chave=self.chave,
            conteudo=self.dados,
            origem=self.origem,
            motor=self.autor,
            formato="json",
            clientes=self.clientes,
            etiquetas=self.etiquetas,
            capturado_em=self.capturado_em,
        )


class ClassificadosIn(BaseModel):
    itens: list[ClassificadoIn] = Field(min_length=1, max_length=500)
    envio: Remessa = None


class VarreduraIn(BaseModel):
    """Uma consulta por CPF, CNPJ ou OAB num tribunal ou sistema (D-66): quantos processos a
    fonte disse ter. A base calcula quantos são novos para ela e a variação desde a última."""

    tribunal: str | None = Field(default=None, max_length=20, description="TJRN, TRF5...")
    sistema: str | None = Field(default=None, pattern=r"^[a-z0-9._-]{1,60}$")
    total: int | None = Field(default=None, ge=0, description="o total que a fonte informou")
    consultado_em: str | None = Field(default=None, max_length=25)


class DescobertasIn(BaseModel):
    """Resultado de um serviço de descoberta (D-56): cada item vira a ficha mínima do processo.

    Item: ``{"numero": "<CNJ>"}`` e, quando a busca achar, ``classe``, ``data_distribuicao``,
    ``tribunal``, ``segredo_justica``, ``polo_ativo``/``polo_passivo`` (nomes ou objetos com
    ``nome``, ``documento``, ``advogados``) e ``busca``. Uma planilha de 5 mil CNJs para
    conferir arquivamento cabe num lote só: mande só os números e a etiqueta do serviço."""

    itens: list[dict[str, Any]] = Field(default_factory=list, max_length=5000)
    etiquetas: str | list[Annotated[str, Field(max_length=80)]] = Field(
        default_factory=list, description='etiquetas de todos os itens: "servico_x;cliente_y"'
    )
    clientes: list[Annotated[str, Field(pattern=TEXTO_CURTO)]] = Field(
        default_factory=list, max_length=200
    )
    busca: str | None = Field(
        default=None,
        max_length=140,
        description="de onde vieram, para os itens sem busca: oab:RN12345",
    )
    motor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    varredura: VarreduraIn | None = Field(
        default=None, description="registra a varredura (com ``busca``): data, total e novos"
    )

    @model_validator(mode="after")
    def _algo(self) -> DescobertasIn:
        if not self.itens and self.varredura is None:
            raise ValueError("mande itens, ou a varredura (que pode não ter achado nada)")
        if self.varredura is not None and not self.busca:
            raise ValueError("varredura precisa de busca: cpf:..., cnpj:... ou oab:UF123")
        return self


class DevolvidoIn(BaseModel):
    bruto_id: int
    dados: dict[str, Any]


class ScriptIn(BaseModel):
    nome: str = Field(pattern=r"^[a-z][a-z0-9_]{0,119}$")
    codigo: str = Field(min_length=20, max_length=500_000)


class DevolucaoIn(BaseModel):
    """Lote processado por fora (D-48): os dados e, se houver, o script que os gerou."""

    itens: list[DevolvidoIn] = Field(default_factory=list, max_length=500)
    autor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    script: ScriptIn | None = None
    amostra: int = Field(default=100, ge=1, le=1000)


class ExemploIn(BaseModel):
    entrada: str = Field(min_length=1, max_length=2_000_000, description="a captura como chega")
    esperado: Any = Field(default=None, description="a saída que o script deve dar (dados)")
    entidade: str | None = Field(default=None, max_length=200)


Contagem = dict[Annotated[str, Field(max_length=200)], Annotated[int, Field(ge=0)]]


class ComparacaoIn(BaseModel):
    """O que quem propõe viu nos arquivos dele (D-263): contagens e nomes de campo, sem dado."""

    model_config = ConfigDict(extra="forbid")
    arquivos: int = Field(ge=0)
    situacoes: Contagem = Field(default_factory=dict, max_length=10)
    ganhou: Contagem = Field(default_factory=dict, max_length=300)
    perdeu: Contagem = Field(default_factory=dict, max_length=300)
    mudou: Contagem = Field(default_factory=dict, max_length=300)


class PropostaIn(ScriptIn):
    motivo: str | None = Field(None, max_length=500, description="o que melhora, em uma frase")
    comparacao: ComparacaoIn | None = None
    sinal_id: int | None = Field(None, gt=0)
    grupo_id: int | None = None
    autor: str | None = Field(default=None, pattern=TEXTO_CURTO)
    amostra: int = Field(default=100, ge=1, le=1000)
    exemplos: list[ExemploIn] = Field(
        default_factory=list,
        max_length=20,
        description="casos (entrada e saída esperada) rodados no processo isolado (D-73)",
    )


class DecisaoIn(BaseModel):
    reprocessar_pendentes: bool = True
    motivo: str | None = Field(default=None, max_length=500)
    forcar: bool = False  # compatibilidade: não remove bloqueios
    aceitar_perdas: bool = Field(
        default=False,
        description="curador: aprova o script que tira campos ou itens (veja backtest.perde), "
        "quando é só isso que impede; exige motivo",
    )


class AutomaticaIn(BaseModel):
    ligada: bool


class ReleituraIn(BaseModel):
    acao: Literal["aceitar", "manter", "continuar"]
    motivo: str = Field(min_length=3, max_length=500)
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=500, description="vazio: todas as que esperam"
    )


class DescarteIn(BaseModel):
    motivo: str = Field(min_length=3, max_length=300)


class RetiradaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    motivo: str = Field(min_length=3, max_length=300, description="fica na auditoria")
    aplicar: bool = Field(default=False, description="false só diz o que sairia")


class EtiquetagemIn(BaseModel):
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(min_length=1, max_length=20)
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=5000)
    remover: bool = False
    avisar_clientes: bool = Field(
        default=True,
        description="se a etiqueta abre processo a algum cliente, responde 409 com quem e quantos "
        "em vez de aplicar; repita com false para confirmar",
    )


class FiltroIn(BaseModel):
    """Recorte da base (o mesmo de ``GET /v1/entidades``)."""

    model_config = {"extra": "forbid"}  # filtro com nome errado alcançaria a base inteira

    q: str | None = Field(default=None, max_length=200)
    etiqueta: str | None = Field(
        default=None, max_length=800, description="uma ou várias: a;b (todas), !c (sem)"
    )
    sem_etiqueta: bool = False
    conflitos: bool = False
    fonte: str | None = Field(default=None, max_length=200)
    novidades_desde: str | None = Field(default=None, max_length=25)
    alterado_desde: str | None = Field(default=None, max_length=25)
    tem: list[Annotated[str, Field(max_length=60)]] = Field(default_factory=list, max_length=10)
    minima: bool = False
    so_numero: bool = False
    apenas_parciais: bool = False
    documento: str | None = Field(default=None, max_length=20)
    oab: str | None = Field(default=None, max_length=20)
    polo: Literal["ativo", "passivo", "outros"] | None = None
    tribunal: str | None = Field(default=None, max_length=80)
    uf: str | None = Field(default=None, max_length=40)
    ano: int | None = Field(default=None, ge=1900, le=2100)
    nasceu_em: Literal[1, 2, 3] | None = None
    classe: str | None = Field(default=None, max_length=120)
    fase: str | None = Field(default=None, max_length=40)
    situacao: str | None = Field(default=None, max_length=40)
    desfecho: str | None = Field(default=None, max_length=40)
    vencedor: str | None = Field(default=None, max_length=40)
    distribuido_desde: str | None = Field(default=None, max_length=25)
    distribuido_ate: str | None = Field(default=None, max_length=25)
    valor_min: Valor | None = None
    valor_max: Valor | None = None
    parado_ha_dias: int | None = Field(default=None, ge=0, le=36500)
    sem_atualizacao_dias: int | None = Field(default=None, ge=0, le=36500)
    falta: str | None = Field(default=None, max_length=40)
    inicial: str | None = Field(default=None, max_length=20)

    def filtro(self) -> Filtro:
        return Filtro(**self.model_dump())


class EtiquetagemFiltroIn(BaseModel):
    filtro: FiltroIn
    etiquetas: list[Annotated[str, Field(max_length=80)]] = Field(min_length=1, max_length=20)
    remover: bool = False
    confirmar: int | None = Field(
        default=None,
        ge=0,
        description="quantos processos o filtro alcança. Só é pedido (409, com o número) quando o "
        "filtro está vazio ou a etiqueta muda o que um cliente vê",
    )


class ListaIn(BaseModel):
    etiqueta: str = Field(max_length=80, description="nome da relação (ex.: cliente-x-2026-12)")
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=100_000
    )
    texto: str | None = Field(
        default=None,
        max_length=5_000_000,
        description="CNJs colados de planilha, qualquer separador",
    )
    dias: int = Field(default=30, ge=0, le=3650, description="captura mais velha que isso: refazer")
    avisar_clientes: bool = Field(
        default=True,
        description="se a etiqueta abre processo a algum cliente, responde 409 com quem e quantos; "
        "repita com false para confirmar",
    )


class AnotacaoIn(BaseModel):
    autor_nome: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"\S")
    entidade: str = Field(max_length=200)
    campo: str = Field(pattern=r"^[a-z][a-z0-9_]{0,79}$", description="ex.: valor_condenacao")
    valor: Any = Field(description="texto, número, booleano, lista ou objeto (até 10 KB)")
    fonte: str = Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,79}$", description="ex.: ia-local")
    documento: str | None = Field(default=None, max_length=100, description="id do documento")
    categoria: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    evidencia: str | None = Field(default=None, max_length=4000)
    confianca: str | None = Field(default=None, max_length=20)
    gerado_em: str | None = Field(default=None, max_length=25)
    versao_base: float | None = Field(
        default=None,
        description="a `versao` da ficha exportada em /v1/analises/fichas sobre a qual a "
        "análise foi feita: a resposta avisa se a ficha mudou desde então",
    )

    def registro(self) -> dict[str, Any]:
        if self.valor is None or len(json.dumps(self.valor, ensure_ascii=False)) > 10_000:
            raise ValueError(f"{self.entidade}#{self.campo}: valor vazio ou maior que 10 KB")
        dados = self.model_dump(exclude={"versao_base"})
        return {**dados, "entidade": normalizar_entidade(self.entidade)}


class PerguntaIn(BaseModel):
    """O que se quer saber de cada processo. Serve a qualquer trabalho (D-264)."""

    model_config = ConfigDict(extra="forbid")
    nome: str = Field(pattern=trabalhos.NOME, description="vira a coluna: houve_acordo")
    texto: str = Field(min_length=3, max_length=20_000, description="a pergunta ou o prompt")
    tipo: Literal["texto", "sim_nao", "numero", "data", "opcao"] = "texto"
    opcoes: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=50, description="só no tipo opcao"
    )
    le: list[Literal["ficha", "andamentos", "publicacoes", "inicial", "documentos"]] = Field(
        default=["ficha"],
        min_length=1,
        max_length=5,
        description="andamentos: todos, com as publicações; publicacoes: só elas, e a captura pede "
        "só elas; documentos: o texto de todos os PDFs",
    )
    usa: list[Annotated[str, Field(pattern=trabalhos.NOME)]] = Field(
        default_factory=list, max_length=20, description="perguntas cuja resposta entra nesta"
    )
    na_ficha: bool = Field(
        default=False,
        description="grava também como anotação na ficha, que todo cliente do processo vê",
    )

    @model_validator(mode="after")
    def _opcoes(self) -> PerguntaIn:
        if (self.tipo == "opcao") != bool(self.opcoes):
            raise ValueError("opcoes vai com o tipo opcao, e só com ele")
        self.le = sorted(set(self.le))
        return self


class TrabalhoIn(BaseModel):
    """Só ``nome`` é obrigatório: o que não vier fica como estava."""

    model_config = ConfigDict(extra="forbid")
    nome: str = Field(pattern=trabalhos.NOME, description="revisao_acme_2027")
    cliente: str | None = Field(default=None, max_length=120, description="para quem; só o nome")
    processos: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list, max_length=20_000
    )
    texto: str | None = Field(
        default=None, max_length=5_000_000, description="números colados da planilha"
    )
    perguntas: list[PerguntaIn | str] | None = Field(
        default=None,
        max_length=100,
        description="na ordem: a pergunta inteira ou só o nome de uma já guardada",
    )
    colunas: list[Annotated[str, Field(max_length=80)]] | None = Field(
        default=None,
        max_length=60,
        description="dados da ficha: ver /v1/analises/colunas. copia_integral e peticao_inicial "
        "são os links. A "
        "pergunta também pode vir aqui, para escolher o lugar dela",
    )
    titulos: dict[str, Annotated[str, Field(min_length=1, max_length=120)]] | None = Field(
        default=None, max_length=200, description="o nome que o cliente dá a cada coluna"
    )
    dias: int | None = Field(default=None, ge=0, le=3650, description="captura mais velha: refazer")
    encerrado: bool | None = None
    avisar_clientes: bool = Field(
        default=True, description="false: confirma que o cliente da etiqueta passa a ver"
    )


class LidoIn(BaseModel):
    numero: str = Field(max_length=200)
    pergunta: str = Field(pattern=trabalhos.NOME)
    valor: Any = Field(description="nulo: leu e não consta")
    trecho: str | None = Field(default=None, max_length=4_000, description="a frase que comprova")
    confianca: Literal["alta", "media", "baixa"] | None = None
    marca: str | None = Field(default=None, max_length=16, description="a que veio em faltam")

    def item(self) -> dict[str, Any]:
        return {**self.model_dump(), "numero": normalizar_entidade(self.numero)}


class RespostasIn(BaseModel):
    fonte: str = Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,79}$", description="ia ou script que leu")
    itens: list[LidoIn] = Field(min_length=1, max_length=2_000)


class AnotacoesIn(BaseModel):
    itens: list[AnotacaoIn] = Field(min_length=1, max_length=5000)


class LigacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    numero: str = Field(max_length=60, description="CNJ")
    ligado: str = Field(max_length=60, description="CNJ do outro processo")
    relacao: RelacaoDita = Field(description="o que ``ligado`` é de ``numero``")
    motivo: str | None = Field(default=None, max_length=500)


class LigacoesIn(BaseModel):
    itens: list[LigacaoIn] = Field(min_length=1, max_length=200)


class ContatoIn(BaseModel):
    pessoa: str = Field(max_length=40, description="CPF, CNPJ ou OAB (RN12345), com ou sem prefixo")
    tipo: Literal["telefone", "email", "endereco", "outro"]
    valor: str = Field(min_length=3, max_length=500)
    fonte: str = Field(pattern=r"^[a-z0-9][a-z0-9._:-]{0,79}$", description="ex.: peticao-inicial")
    entidade: str | None = Field(default=None, max_length=200, description="processo de origem")
    evidencia: str | None = Field(default=None, max_length=2000)
    confianca: str | None = Field(default=None, max_length=20)
    coletado_em: str | None = Field(default=None, max_length=25)


class ContatosIn(BaseModel):
    itens: list[ContatoIn] = Field(min_length=1, max_length=5000)


_SISTEMA = r"^[a-z0-9._-]{1,60}$"


_PECA = r"^[a-z][a-z0-9_]{0,39}$"


LEITOR_MAX_PEDIDOS = 500


LEITOR_PRIORIDADE_MAX = 5


class ConsultaSqlIn(BaseModel):
    model_config = {"extra": "forbid"}
    sql: str = Field(min_length=6, max_length=20_000, description="um SELECT sobre as visões")
    limite: int | None = Field(default=None, ge=1, le=100_000)
    formato: Literal["json", "csv"] = "json"


class FrescorIn(BaseModel):
    entidades: list[Annotated[str, Field(max_length=200)]] = Field(min_length=1, max_length=5000)
    dias: float | None = Field(
        default=None,
        ge=0,
        le=3650,
        description="mais velha que isso: velha. Vazio: 30, ou 180 se o processo está arquivado",
    )


class PedidoIn(BaseModel):
    entidade: str = Field(max_length=200, description="número CNJ (com ou sem máscara)")
    peca: str = Field(pattern=_PECA, description="capa, peticao_inicial, copia_integral...")
    alvo: str | None = Field(default=None, max_length=160, description="id do documento")
    sistema: str | None = Field(default=None, pattern=_SISTEMA, description="força o sistema")
    prioridade: int | None = Field(default=None, ge=0, le=9)


class PedidosIn(BaseModel):
    itens: list[PedidoIn] = Field(default_factory=list, max_length=5000)
    etiqueta: str | None = Field(
        default=None, max_length=80, description="pede a peça para todos desta etiqueta"
    )
    peca: str | None = Field(default=None, pattern=_PECA, description="peça, com etiqueta")
    alvo: str | None = Field(default=None, max_length=160)
    sistema: str | None = Field(default=None, pattern=_SISTEMA)
    prioridade: int = Field(default=0, ge=0, le=9)
    lote: str | None = Field(default=None, pattern=pedidos.LOTE.pattern)
    validade_dias: float | None = Field(default=None, gt=0, le=365)
    se_mais_velho_que_dias: float | None = Field(
        default=None, ge=0, le=3650, description="não pede o que a base já tem desde então"
    )
    carteira: str | None = Field(
        default=None,
        max_length=80,
        description="leitor: etiqueta de uma visão sua; os processos pedidos entram nela",
    )
    numeros: Annotated[
        list[Annotated[str, Field(max_length=40)]], BeforeValidator(lista_de_numeros)
    ] = Field(default_factory=list, max_length=5000, description="CNJs: pede ``pecas`` para todos")
    parciais: bool = Field(
        default=False, description="pede ``pecas`` para as fichas com captura parcial"
    )
    incompletas: str | None = Field(
        default=None,
        pattern=_SISTEMA,
        description="a fonte que veio cortada (GET /v1/qualidade/conferencia): pede de novo, a "
        "ela mesma, a capa e os andamentos; soma com etiqueta",
    )
    falta: str | None = Field(
        default=None,
        max_length=40,
        description="pede só o que pode trazer este dado, onde falta (GET /v1/faltas); "
        "soma com etiqueta e escolhe a peça sozinho",
    )
    inicial: Literal["listada"] | None = Field(
        default=None,
        description="pede a petição inicial só onde ela aparece nos documentos e falta o texto; "
        "soma com etiqueta e escolhe a peça sozinho",
    )
    pecas: Annotated[
        list[Annotated[str, Field(pattern=_PECA)]], BeforeValidator(lista_de_pecas)
    ] = Field(
        default_factory=list,
        max_length=6,
        description="com numeros, etiqueta ou parciais; dados = capa e movimentos",
    )
    velhas: int | None = Field(
        default=None,
        ge=1,
        le=2000,
        description="pede capa e andamentos de até tantas fichas com captura velha, das mais "
        "importantes para as menos (audiência marcada, depois as que andaram há pouco); "
        "``restam`` diz quantas ficaram. Soma com etiqueta",
    )
    filtro: FiltroIn | None = Field(
        default=None,
        description="pede ``pecas`` (padrão: dados) para o que o filtro alcança, até 5 mil por "
        'vez: {"so_numero": true, "uf": "RN"}. ``restam`` diz quantos ficaram',
    )
    simular: bool = Field(default=False, description="conta o que seria pedido e não grava")


class ReservaIn(BaseModel):
    model_config = {"extra": "forbid"}  # campo com nome errado é erro, não silêncio (pré-prod 3)

    sistema: str = Field(pattern=_SISTEMA, description="sistema em que o worker está logado")
    worker: str = Field(default="robo", pattern=TEXTO_CURTO)
    n: int = Field(default=10, ge=1, le=100)
    pecas: Annotated[
        list[Annotated[str, Field(pattern=_PECA)]], BeforeValidator(lista_de_pecas)
    ] = Field(default_factory=list)
    tribunais: list[Annotated[str, Field(pattern=r"^\d\.\d{2}$")]] = Field(
        default_factory=list, description="J.TR que o sistema atende, além do catálogo"
    )
    espera: float = Field(default=0, ge=0, le=60, description="segundos de espera longa")


class RespostaIn(BaseModel):
    resultado: Literal[
        "nao_encontrado",
        "sem_acesso",
        "inexistente",
        "erro",
        "fora_do_ar",
        "login_vencido",
        "devolvido",
    ]
    sistema: str | None = Field(default=None, pattern=_SISTEMA)
    motivo: str | None = Field(default=None, max_length=2000)


class CancelamentoIn(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=5000)
    lote: str | None = Field(default=None, pattern=pedidos.LOTE.pattern)


class VisaoIn(BaseModel):
    cliente: str = Field(pattern=TEXTO_CURTO)
    etiqueta: str = Field(max_length=80)
    ativa: bool = True


class FerramentasIn(BaseModel):
    model_config = {"extra": "forbid"}

    ferramentas: list[str] = Field(min_length=1, max_length=100, description="nomes, como no MCP")
    acao: Literal["tirar", "devolver"] = Field(
        description="tirar: some da lista de todo agente e recusa a chamada; devolver: volta"
    )


class AceiteIn(BaseModel):
    model_config = {"extra": "forbid"}

    tipo: str = Field(
        min_length=3, max_length=100, description="o ``tipo`` do item, ou configuracao.<código>"
    )
    acao: Literal["aceitar", "voltar"] = Field(
        description="aceitar: sai da fila do dia; voltar: aparece de novo"
    )
    total: int = Field(default=1, ge=0, description="quantos havia na tela ao aceitar")


class TravaIn(BaseModel):
    model_config = {"extra": "forbid"}

    acao: Literal["liberar", "desligar", "ligar"] = Field(
        description="liberar: tira a trava e recomeça a conta; desligar: também não trava mais "
        "este cliente; ligar: volta a vigiar"
    )


class ControleIn(BaseModel):
    model_config = {"extra": "forbid"}

    fonte: str = Field(pattern=_SISTEMA, description="a fonte conferida todo dia")
    numero: str | None = Field(
        default=None, max_length=60, description="o processo; vazio: o que já é controle da fonte"
    )


class ReanaliseIn(BaseModel):
    aplicar: bool = False  # sem aplicar: só simula e devolve a diferença (D-39)


class ReanaliseLoteIn(BaseModel):
    entidades: list[str] = Field(default_factory=list, max_length=200)
    script: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,120}$")
    defasadas: bool = False  # as entidades com chave vinda de versão velha de script
    fonte: str | None = Field(default=None, pattern=TEXTO_CURTO)  # defasadas desta fonte
    depois_de: str | None = Field(default=None, max_length=200)  # o ``proximo`` da anterior
    aplicar: bool = False
    limite: int = Field(default=50, ge=1, le=200)


class ResolucaoIn(BaseModel):
    campo: str = Field(max_length=80)
    valor: Any
    motivo: str | None = Field(default=None, max_length=500)


SINAIS_CLIENTE_POR_DIA = 50


SINAL_CONTEXTO_MAX = 4_000


Categoria = Literal[
    "dado_errado",
    "dado_faltando",
    "desatualizado",
    "erro",
    "lento",
    "sugestao",
    "situacao_incomum",
]


class SinalIn(BaseModel):
    categoria: Categoria
    texto: str = Field(min_length=3, max_length=4000, description="o que está errado ou falta")
    entidade: str | None = Field(default=None, max_length=200)
    chave: str | None = Field(default=None, max_length=300)
    contexto: dict[str, Any] | None = Field(
        default=None, description="livre e pequeno: ferramenta MCP, campo, valor esperado..."
    )


class AndamentoSinalIn(BaseModel):
    responsavel: str | None = Field(None, min_length=1, max_length=80, pattern=r"\S")
    fase: Literal["investigando", "diagnosticado", "correcao_proposta", "validacao", "reaberto"]
    nota: str = Field(min_length=3, max_length=2000, pattern=r"\S")
    grupo_id: int | None = Field(None, gt=0)
    proposta_id: int | None = Field(None, gt=0)


class ResolucaoSinalIn(BaseModel):
    procede: bool = Field(
        True, description="false: o relato estava errado. É assim que se mede o fiscal (D-327)"
    )
    resposta_cliente: str | None = Field(None, min_length=3, max_length=2000)
    resolucao: str = Field(min_length=3, max_length=2000)
