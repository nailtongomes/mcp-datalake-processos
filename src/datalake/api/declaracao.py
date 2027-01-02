"""Cada ferramenta MCP é declarada num lugar só, em cima da função (D-142).

O decorador guarda o que antes ficava espalhado: as rotas da API que a ferramenta chama (de onde
sai a permissão), os perfis em que aparece e se ela lê, grava ou decide. ``capacidades``, a lista
de cada conexão, o teste das instruções e ``docs/ferramentas.md`` leem daqui.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations

from ..biblioteca import DEFEITO

Tipo = Literal["leitura", "registro", "decisao"]
_PARA_QUEM = re.compile(r"^(?:\((?:robô, )?ia ou curador\)|(?:(?:Robô, )?IA ou c|C)urador\.) ")
# O mesmo, para resumir em uma frase: aqui entram também os papéis que a lista não corta.
_DE_QUEM = re.compile(
    r"^(?:\([^()]*\b(?:ia|curador|supervisor)\b[^()]*\)"
    r"|(?:Robô, )?(?:IA|Curador)(?: ou curador)?\.) "
)
F = TypeVar("F", bound=Callable[..., Any])

ESSENCIAL, CURADORIA, COMPLETO = "essencial", "curadoria", "completo"
# ``/mcp?perfil=`` (D-107): o mesmo token, só as ferramentas do trabalho da vez. Vale para o que
# é anunciado; a permissão continua sendo a do token.
PERFIS = {
    ESSENCIAL: "o dia a dia de quem consome; é o que o cliente recebe sem pedir perfil",
    "consulta": "ler e responder perguntas",
    "curadoria": "clientes, pedidos, conflitos e envio de dados; inclui a consulta",
    "parsers": "pendências, testes e propostas de script",
    COMPLETO: "tudo o que o token pode usar",
}
_ANOTACOES = {
    # Leitura não apaga por definição: o aviso de que apaga só diz algo em quem grava.
    "leitura": ToolAnnotations(read_only_hint=True),
    "registro": ToolAnnotations(read_only_hint=False, destructive_hint=False),
    "decisao": ToolAnnotations(read_only_hint=False, destructive_hint=True),
}
# O título sai do nome; aqui, só as palavras que perdem o acento ou são sigla no nome.
_ACENTOS = {
    "operacao": "operação",
    "pendencia": "pendência",
    "pendencias": "pendências",
    "proxima": "próxima",
    "referencias": "referências",
    "relacao": "relação",
    "solicitacao": "solicitação",
    "solicitacoes": "solicitações",
    "sql": "SQL",
    "referencia": "referência",
    "versao": "versão",
    "ia": "IA",
}
_TITULOS = {
    "obter_processos": "Ler processos",
    "andamentos_processo": "Andamentos do processo",
    "documentos_processo": "Documentos do processo",
    "ficha_processo": "Ficha do processo",
    "ingerir_bruto": "Enviar captura",
    "listar_sinais": "Problemas anotados",
    "saude_do_servico": "Saúde do serviço",
}


def titulo(nome: str) -> str:
    """Como a ferramenta aparece para a pessoa que autoriza cada uma: ``o_que_mudou`` vira
    "O que mudou"."""
    if nome in _TITULOS:
        return _TITULOS[nome]
    texto = " ".join(_ACENTOS.get(p, p) for p in nome.split("_"))
    return texto[0].upper() + texto[1:]


@dataclass(frozen=True)
class Ferramenta:
    nome: str
    tipo: Tipo
    rotas: tuple[str, ...]  # funções da API que ela chama: a permissão vem delas
    perfis: frozenset[str]
    resumo: str
    saida: dict[str, Any] | None  # outputSchema, só em quem sempre responde com dados
    longa: bool = False  # costuma passar do teto: anuncia ``parte`` (D-217)


FERRAMENTAS: dict[str, Ferramenta] = {}

# Nome antigo -> como se chama agora (D-161). Quem guardou o nome recebe o caminho certo em vez
# de "ferramenta desconhecida"; um teste confere se cada caminho existe.
SUBSTITUIDAS = {
    "buscar_pessoa": "processos_da_pessoa(nome=...)",
    "conferir_base": "o_que_falta(numeros=[...])",
    "decidir_vigia": 'decidir_solicitacao(vigia=..., acao="aprovar")',
    "perfil_pessoa": 'processos_da_pessoa(documento_ou_oab=..., formato="perfil")',
    "registrar_diagnostico": "reportar_problema(sinal_id=..., texto=...)",
    "situacao_do_servico": 'ver_operacao(visao="situacao", resumida=true)',
    "amostra_pendencia": "pendencias(grupo_id=...)",
    "arquivar_script_local": 'decidir_proposta(script=..., acao="arquivar"); a lista: '
    "consultar_script(locais=true)",
    "decidir_regra_de_indicador": 'decidir_versao(tipo="regra", nome=..., versao=...)',
    "descartar_pendencia": 'decidir_pendencia(acao="descartar", motivo=...)',
    "exportar_ab2l": 'ficha_processo(numero=..., formato="ab2l")',
    "reprocessar_grupo": 'decidir_pendencia(acao="reprocessar", grupo_id=...)',
    "roteiros": 'coletores(roteiro="todos")',
    "intimacoes_com_prazo": 'agenda(ver="prazos")',
    "acompanhar_sinal": "listar_sinais(sinal_id=...)",
    "arquivos_processo": "documentos_processo(numero=...): os PDFs vêm em arquivos",
    "colunas_disponiveis": "contar_processos() sem argumentos",
    "consultar_auditoria": 'ver_operacao(visao="auditoria", motivo=...)',
    "consultar_adaptadores": "meu_formato(cliente=...)",
    "consultar_referencia": "listar_referencias(id=...)",
    "decidir_adaptador": "definir_formato(exemplo={...}, aplicar=true)",
    "diagnostico_operacional": 'ver_operacao(visao="diagnostico")',
    "esquema_sql": "consultar_sql() sem argumentos",
    "exportar_ficha": 'ficha_processo(numero=..., formato="modelo")',
    "falhas_similares": 'ver_operacao(visao="formatos_parecidos")',
    "fichas_processos": "ficha_processo(numero=[...])",
    "historico_script": "consultar_script(nome=..., versoes=true)",
    "listar_falhas": 'ver_operacao(visao="falhas")',
    "monitorar_falhas": 'ver_operacao(visao="comparacao")',
    "pacote_reparo": "preparar_reparo(script=...)",
    "propor_adaptador": "definir_formato(exemplo={...}), sem código",
    "radar_parsers": 'ver_operacao(visao="radar")',
    "reanalisar_defasadas": "reanalisar(defasadas=true)",
    "reanalisar_processo": "reanalisar(numero=...)",
    "abrir_plantao": "o_que_fazer_hoje(), que já traz os avisos e o que piorou",
    "amostras_recentes": "pendencias(grupo_id=...), ou o link do dia das amostras",
    "relatorios_radar": 'ver_operacao(visao="radar")',
    "remover_formato": "definir_formato(remover=true)",
    "resolver_conflito": "resolver_conflitos(itens=[...], motivo=..., valor_novo=true)",
    "resolver_conflitos_em_lote": "resolver_conflitos(itens=[...], motivo=...)",
    "resumo_operacional": 'ver_operacao(visao="resumo")',
    "resumo_plantao": "o_que_fazer_hoje()",
    "reverter_parser": 'decidir_proposta(id=..., acao="reverter", motivo=...)',
    "testar_adaptador": "definir_formato(exemplo={...}): ensaia por padrão",
}


# O que saiu do MCP por ser melhor na tela (D-350): a credencial não passa pela conversa, e quem
# aceita perder dado de uma ficha vê antes o que sai.
_ACESSOS = "Clientes › Acessos"
SO_NO_PAINEL = {
    "compartilhar": _ACESSOS,
    "listar_compartilhamentos": _ACESSOS,
    "criar_compartilhamento": _ACESSOS,
    "alterar_compartilhamento": _ACESSOS,
    "revogar_compartilhamento": _ACESSOS,
    "fichas_em_espera": "Hoje, no aviso das fichas que esperam",
}
ANTIGAS = SUBSTITUIDAS.keys() | SO_NO_PAINEL.keys()

# Onde a pessoa faz a mesma coisa. Quem não está aqui não tem tela: a rota da API continua.
ONDE_DEVOLVER = "Operação › Saúde › Ferramentas do MCP"
NA_TELA = {
    "agenda": "Processos › Novidades",
    "coletores": "Scripts › Coletores",
    "consultar_script": "Scripts › Parsers",
    "consultar_sql": "Operação › Manutenção › Consulta SQL",
    "decidir_pendencia": "Scripts › Pendências",
    "decidir_proposta": "Scripts › Propostas",
    "decidir_solicitacao": "Hoje › Pedidos",
    "decidir_versao": "Scripts › Coletores, Roteiros e Regras",
    "definir_formato": "Clientes › Formato",
    "enviar_relacao": "Processos, colando a relação",
    "etiquetar_processos": "Processos, na lista",
    "ficha_processo": "Processos, abrindo a ficha",
    "listar_conflitos": "Hoje, no aviso dos conflitos",
    "listar_sinais": "Operação › Saúde › Problemas",
    "manter_atualizado": "Processos › Acompanhar › Manter atualizado",
    "meu_formato": "Clientes › Formato",
    "o_que_falta": "Processos › Acompanhar › O que falta",
    "pedir_capturas": "Processos › Acompanhar › O que falta",
    "pendencias": "Scripts › Pendências",
    "propor_regra_de_indicador": "Scripts › Regras",
    "propostas_de_script": "Scripts › Propostas",
    "regras_de_indicador": "Scripts › Regras",
    "resolver_conflitos": "Hoje, no aviso dos conflitos",
    "salvar_coletor": "Scripts › Coletores",
    "salvar_roteiro": "Scripts › Roteiros",
    "trabalho": "Hoje › Trabalhos",
    "saude_do_servico": "Operação › Saúde",
    "ver_operacao": "Operação › Saúde",
}
# A rotina de quem trabalha por aqui: sem uma delas, as outras perdem o começo ou o fim. As do
# cliente (essencial) também não saem.
_ROTINA = {
    "minhas_capacidades",
    "o_que_fazer_hoje",
    "proxima_tarefa",
    "devolver_tarefa",
    "vigiar",
    "capturas_pendentes",
    "registrar_busca",
    "reportar_problema",
}


def faz(nome: str) -> str:
    return _DE_QUEM.sub("", FERRAMENTAS[nome].resumo)


def no_painel(nome: str) -> str:
    return f"no painel, em {NA_TELA[nome]}" if nome in NA_TELA else "pela API"


def nao_sai(nome: str) -> bool:
    return nome in _ROTINA or ESSENCIAL in FERRAMENTAS[nome].perfis


def _descricao(doc: str) -> str:
    """O que o agente carrega em toda conversa: sem o recuo e as quebras de linha do código, e sem
    dizer para quem é, porque a lista já vem filtrada pelo token."""
    texto = re.sub(r"(?<!\n)\n(?![\n-])", " ", inspect.cleandoc(doc))
    return _PARA_QUEM.sub("", texto)


def declarar(
    servidor: MCPServer,
    tipo: Tipo,
    *rotas: str,
    perfis: str = "",
    saida: dict[str, Any] | None = None,
    apaga: bool = False,
    longa: bool = False,
) -> Callable[[F], F]:
    """``perfis``: nomes separados por espaço. Quem está na consulta está na curadoria.
    ``apaga``: não decide nada, mas tem um argumento que desfaz o que foi gravado.
    ``longa``: leitura sem paginação própria, que pode sair em partes."""
    nomes = frozenset(perfis.split())
    if ruins := nomes - PERFIS.keys():
        raise ValueError(f"perfil desconhecido: {', '.join(sorted(ruins))}")
    if "consulta" in nomes:
        nomes |= {"curadoria"}

    def registrar(funcao: F) -> F:
        nome = funcao.__name__
        texto = " ".join((funcao.__doc__ or "").split())
        quem = _DE_QUEM.match(texto)
        quem_e = quem[0] if quem else ""  # “Curador.” sozinho não diz o que ela faz
        resumo = quem_e + texto[len(quem_e) :].split(". ")[0].rstrip(".") + "."
        FERRAMENTAS[nome] = Ferramenta(nome, tipo, rotas, nomes, resumo, saida, longa)
        servidor.tool(
            title=titulo(nome),
            description=_descricao(funcao.__doc__ or ""),
            annotations=_ANOTACOES["decisao" if apaga else tipo],
            structured_output=False,
        )(funcao)
        return funcao

    return registrar


# Do token (e do perfil) desta conexão: o que anunciar e o que dizer. Só esconde; quem autoriza
# continua sendo a rota da API que cada ferramenta chama.
VISIVEIS: ContextVar[frozenset[str] | None] = ContextVar("ferramentas_visiveis", default=None)
# O que o dono tirou do MCP desta instalação (D-351). Aqui não é só esconder: a chamada é recusada.
FORA: ContextVar[frozenset[str]] = ContextVar("ferramentas_fora", default=frozenset())
# Nesta conexão, de um agente da equipe: tudo o que o acesso dele alcança, apareça na lista ou não.
DO_AGENTE: ContextVar[frozenset[str] | None] = ContextVar("ferramentas_do_agente", default=None)


def onde_esta(nome: str) -> str:
    """Muito agente só chama o que está na lista dele: diz em que endereço a ferramenta aparece."""
    vistas = VISIVEIS.get()
    if vistas is None or nome in vistas or nome not in FERRAMENTAS:
        return ""
    if (pode := DO_AGENTE.get()) is not None and nome not in pode:
        return " (fora do seu acesso: deixe para o curador)"
    perfis = FERRAMENTAS[nome].perfis
    return f" (aparece em /mcp?perfil={next((p for p in PERFIS if p in perfis), COMPLETO)})"


def perfil_padrao(cliente: bool, papel: str, agente: Iterable[str] | None = None) -> str:
    """O que aparece para quem conecta em ``/mcp`` sem dizer o perfil (D-142, D-167). ``agente``: as
    permissões dele. Quem opera começa pelo dia a dia, como a IA da equipe (D-353). A lista de quem
    só captura, lê ou propõe já é curta, e a tarefa do fiscal usa todas: aparecem inteiras."""
    if agente is not None:
        return CURADORIA if "operar" in agente and "fiscalizar" not in agente else COMPLETO
    if cliente:
        return ESSENCIAL
    return CURADORIA if papel in ("ia", "curador") else COMPLETO


def do_perfil(perfil: str) -> frozenset[str]:
    if perfil == COMPLETO:
        return frozenset(FERRAMENTAS)
    return frozenset(f.nome for f in FERRAMENTAS.values() if perfil in f.perfis)


def objeto(**campos: str | dict[str, Any]) -> dict[str, Any]:
    """Esquema de saída curto: os campos do topo e o tipo de cada um."""
    return {
        "type": "object",
        "properties": {k: {"type": v} if isinstance(v, str) else v for k, v in campos.items()},
    }


def com_dados(texto: str, conteudo: Any) -> CallToolResult:
    """Texto para o modelo ler e o mesmo dado estruturado para o programa (D-143)."""
    return CallToolResult(
        content=[TextContent(type="text", text=texto)],
        structured_content=conteudo if isinstance(conteudo, dict) else {"itens": conteudo},
    )


REPOSITORIO = "https://github.com/nailtongomes/mcp-datalake-processos"
COMO_USAR = f"""\
Código de um: consultar_script(nome="...").
Para ler na máquina da pessoa, sem mandar nem gravar nada aqui: ela liga a pasta com o /datalake.py
deste serviço (uv run ENDEREÇO/datalake.py ligar) e roda uv run .datalake/datalake.py parsers ler
ARQUIVO_OU_PASTA; no Jupyter, com .datalake no sys.path, from parsers import Parsers;
Parsers().ler("pagina.html"). Melhorou? parsers comparar e parsers propor.
Passo a passo e caderno pronto: {REPOSITORIO}/tree/main/examples/parsers"""


def scripts_locais(itens: list[dict[str, Any]]) -> str:
    """Os parsers que só existem nesta instalação e o que acontece ao arquivar cada um (D-134)."""
    linhas = []
    for s in itens:
        depois = s["passa_a_valer"]
        if s["situacao"] == "ignorado":
            texto = f"parado: a imagem já usa {depois}. Pode arquivar"
        elif s["situacao"] == DEFEITO:
            texto = f"com defeito, fora de uso ({depois}). Arquive, ou aprove uma versão nova"
        elif s["situacao"] == "substitui":
            texto = f"em uso no lugar de {depois}. Arquivar volta ao da imagem"
        else:
            texto = "só existe aqui. Arquivar deixa este formato sem ele"
        if s["disputa"]:
            texto += f"; disputa o layout com {', '.join(s['disputa'])}"
        linhas.append(f"- {s['script']}@{s['versao']}: {texto}")
    return "\n".join(linhas) or "Nenhum script local."


def parsers_por_sistema(d: dict[str, Any]) -> str:
    """Que parser serve a cada sistema e como rodá-lo na máquina de quem pede (D-262)."""
    linhas = []
    for s in d["sistemas"]:
        if not s["tem_parser"]:
            continue
        linhas.append(f"{s['nome']}:")
        linhas += [_do_parser(p, d["dias"]) for p in d["parsers"] if p["sistema"] == s["sistema"]]
    if outros := [_do_parser(p, d["dias"]) for p in d["parsers"] if p["sistema"] is None]:
        linhas += ["De nenhum sistema em especial:", *outros]
    if faltam := [s for s in d["sistemas"] if not s["tem_parser"]]:
        nomes = ", ".join(f"{s['nome']} ({s['tribunais']} tribunais)" for s in faltam)
        linhas.append(f"Sem parser ainda: {nomes}. Escreva um e devolva pelo mesmo caminho.")
    return "\n".join([*linhas, "", COMO_USAR])


def _do_parser(p: dict[str, Any], dias: int) -> str:
    acerto = (
        f"acertou {p['sucesso_pct']}% de {p['leituras']} em {dias} dias"
        if p["leituras"]
        else f"sem leitura em {dias} dias"
    )
    formatos = ", ".join(p["formatos"]) or "qualquer formato"
    return f"- {p['nome']} v{p['versao']} ({formatos}; {acerto}): {p['descricao']}"


def em_markdown() -> str:
    """``docs/ferramentas.md``: a tabela sai da declaração, e um teste confere se está em dia."""
    linhas = [
        "# Ferramentas do MCP",
        "",
        "Gerado por `uv run datalake ferramentas > docs/ferramentas.md`. Não edite à mão: cada",
        "ferramenta é declarada em cima da própria função, em `src/datalake/api/`.",
        "",
        "O token decide o que se pode usar. O perfil, no endereço, decide o que aparece:",
        "",
        "| Endereço | Para |",
        "| --- | --- |",
        *(f"| `/mcp?perfil={nome}` | {texto} |" for nome, texto in PERFIS.items()),
        "",
        "Sem perfil, o cliente recebe o essencial, e a IA da equipe, o agente que opera e o",
        "curador, a curadoria. O agente que só captura, lê ou propõe vê tudo o que pode.",
        "Ferramenta que não aparece continua respondendo a quem tem permissão.",
        "",
        "| Ferramenta | Faz | Perfis | O que é |",
        "| --- | --- | --- | --- |",
    ]
    faz = {"leitura": "lê", "registro": "grava", "decisao": "decide"}
    for f in sorted(FERRAMENTAS.values(), key=lambda f: (ESSENCIAL not in f.perfis, f.nome)):
        perfis = ", ".join(p for p in PERFIS if p in f.perfis) or COMPLETO
        resumo = f.resumo.replace("``", "`").replace("|", "/")
        linhas.append(f"| `{f.nome}` | {faz[f.tipo]} | {perfis} | {resumo} |")
    return "\n".join(linhas) + "\n"
