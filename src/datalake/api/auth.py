"""Tokens por papel (D-10), recarregáveis de um arquivo (D-55)."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import ipaddress
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.dependencies.models import Dependant
from fastapi.security import HTTPBearer
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from .. import agentes_ia
from ..agentes_ia import CAPTURAR, ENVIAR, FISCALIZAR, LER, OPERAR, PROPOR, SAUDE, Agente
from ..chaves import parse_chave
from ..conexoes import ACESSO
from ..config import Settings, validar_tokens
from ..conhecimento import GERAL, Carteira
from ..db import Database
from ..schema import compartilhamentos, conexoes, visoes
from ..telemetria import VENCE_EM_DIAS
from ..verificacao import interno
from .mensagens import parecido

bearer = Depends(HTTPBearer(auto_error=False))
log = logging.getLogger(__name__)

# Como a coluna ``compartilhamentos.solicitar`` guarda o modo (D-104): 0 e 1 são os da 0.5.0.
PEDIDOS = ("nao", "revisar", "direto")
AVISAR_DIAS = VENCE_EM_DIAS  # quando o cliente começa a ser avisado do vencimento (D-112)

# D-103. Uma nova rota de leitor não passa a expor dados a credenciais externas
# até ser verificada quanto ao escopo de carteira.
LEITURAS_COMPARTILHADAS = frozenset(
    {
        "quem_sou",
        "minhas_capacidades",
        "ver_carteira",
        "listar_entidades",
        "entidade",
        "ficha_ab2l",
        "ver_caso",
        "documentos",
        "andamentos",
        "varias_fichas",
        "o_que_falta",
        "ver_eventos",
        "resumo_do_dia",
        "o_que_chegou",
        "buscar_nos_textos",
        "intimacoes",
        "audiencias",
        "contagem",
        "relatorio_da_carteira",
        "colunas",
        "tabela",
        "exportar_fichas",
        "buscar_pessoas",
        "ver_pessoa",
        "processos_da_pessoa",
        "listar_solicitacoes",
        "listar_arquivos",
        "baixar_arquivo",
        "ler_arquivo",
        "ver_modelo",
        "ver_webhook",
        "historico_sinal",
        "ver_receitas",
        "ver_receita",
        "listar_vigias",
        "ver_acervo",
    }
)
# O que o cliente grava: o próprio formato (D-105), o próprio webhook (D-212) e o aviso de dado
# errado (D-107).
# ``obter_processos`` entrega a ficha a todos; só pede captura quem pode pedir (D-115).
ESCRITAS_COMPARTILHADAS = frozenset(
    {
        "definir_modelo",
        "remover_modelo",
        "definir_webhook",
        "remover_webhook",
        "testar_webhook",
        "registrar_sinal",
        "obter_processos",
    }
)
SOLICITAR_COMPARTILHADO = frozenset(
    {"solicitar_captura", "solicitar_lote", "vigiar", "parar_de_vigiar"}
)

# O software do cliente que manda dados e desfaz o que mandou (D-232).
CONTRIBUIR_COMPARTILHADO = frozenset(
    {
        "contribuir",
        "receber_publicacoes",
        "corrigir_publicacao",
        "listar_correcoes",
        "listar_contribuicoes",
        "ver_contribuicao",
        "desfazer_contribuicao",
    }
)

# O que cada permissão de um agente da equipe abre (D-176). Rota nova não entra sozinha, e nenhuma
# destas é decisão do curador.
DO_AGENTE = frozenset(
    {
        "quem_sou",
        "minhas_capacidades",
        "ver_receitas",
        "ver_receita",
        "registrar_sinal",
        "historico_sinal",
        "proxima_tarefa",
        "devolver_tarefa",
    }
)
_OFICINA = {
    "listar_coletores",
    "ver_coletor",
    "baixar_coletor",
    "comparar_coletor",
    "listar_roteiros",
    "ver_roteiro",
    "testar_captura",
}
_ENTREGA = {
    "enviar",
    "enviar_cru",
    "enviar_lote",
    "anexar_arquivo",
    "acompanhar_lote",
    "testar_captura",
    "abrir_envio",
    "listar_envios",
    "ver_envio",
    "desfazer_envio",
}
_CONSULTA = {
    "obter_processos",
    "listar_entidades",
    "buscar_nos_textos",
    "entidade",
    "ver_caso",
    "varias_fichas",
    "andamentos",
    "documentos",
    "listar_arquivos",
    "ler_arquivo",
    "buscar_pessoas",
    "ver_pessoa",
    "processos_da_pessoa",
    "ver_eventos",
    "resumo_do_dia",
    "audiencias",
    "intimacoes",
}
ROTAS_DO_AGENTE = {
    CAPTURAR: frozenset(
        {
            "reservar_pedidos",
            "responder_pedido",
            "resumo_pedidos",
            "o_que_capturar",
            "a_consultar",
            # A rotina de vigilância: o que vence, o que se achou e o que chegou (D-347).
            "listar_vigias",
            "ver_acervo",
            "achados",
            "consultar_fonte",
            "o_que_chegou",
            *_ENTREGA,
            *_OFICINA,
        }
    ),
    # Dados que a pessoa já tem, numa pasta ou planilha (D-188). Só desfaz a própria remessa.
    ENVIAR: frozenset(
        {"enviar_relacao", "publicar_classificados", "biblioteca", "schema_tipo", *_ENTREGA}
    ),
    PROPOR: frozenset(
        {
            "biblioteca",
            "schema_tipo",
            "parsers_por_sistema",
            "script_atual",
            "historico_script",
            "grupos",
            "preparar_reparo",
            "pacote_reparo",
            "kit_de_reparo",
            "listar_referencias",
            "consultar_referencia",
            "testar_script",
            "propor",
            "listar_propostas",
            "ver_proposta",
            "notas_das_fontes",
            "salvar_coletor",
            "salvar_roteiro",
            *_OFICINA,
        }
    ),
    LER: frozenset(
        {
            "listar_entidades",
            "entidade",
            "andamentos",
            "documentos",
            "listar_arquivos",
            "ler_arquivo",
            "buscar_nos_textos",
            "rota_pendentes",
            "classificar_leituras",
        }
    ),
    # Compara a ficha com o original, mede na base e propõe (D-324). Decidir fica fora.
    FISCALIZAR: frozenset(
        {
            "listar_entidades",
            "buscar_nos_textos",
            "entidade",
            "varias_fichas",
            "andamentos",
            "colunas",
            "contagem",
            "o_que_falta",
            "frescor",
            "inspecionar_captura",
            "listar_sinais",
            "andamento_sinal",
            "biblioteca",
            "parsers_por_sistema",
            "script_atual",
            "historico_script",
            "testar_script",
            "propor",
            "listar_propostas",
            "ver_proposta",
            "listar_regras",
            "ver_regras",
            "andamentos_sem_regra",
            "testar_regras",
            "propor_regras",
        }
    ),
    # Cuida do serviço sem ver dado de ninguém (D-367). Rota com processo, pessoa ou texto de
    # terceiros não entra aqui.
    SAUDE: frozenset({"ver_saude", "pedir_copia"}),
    # O braço direito do curador (D-215): vê tudo, organiza, pede e anota. Decidir fica fora.
    OPERAR: frozenset(
        {
            *_CONSULTA,
            "fazer_hoje",
            "listar_conflitos",
            "listar_vigias",
            "ver_acervo",
            "o_que_chegou",
            "frescor",
            "o_que_falta",
            "colunas",
            "contagem",
            "listar_solicitacoes",
            "pedir",
            "etiquetar",
            "anotar",
            "corrigir_ligacoes",
            "listar_sinais",
            "andamento_sinal",
            "listar_trabalhos",
            "salvar_trabalho",
            "ver_trabalho",
            "o_que_falta_no_trabalho",
            "responder_trabalho",
            "planilha_do_trabalho",
            "entregar_trabalho",
        }
    ),
}


def _dia(instante: float | None) -> str:
    return time.strftime("%d/%m/%Y", time.gmtime(instante or 0))


@dataclass(frozen=True)
class Identidade:
    papel: str
    cliente: str | None  # só para leitor: escopo de leitura
    impressao: str  # "token:" + 10 hex do SHA-256, nunca o token

    dono_sinais: str
    expira_em: int | None = None

    compartilhado: bool = False
    pedidos: str = "revisar"  # nao | revisar | direto (D-104)
    geral: bool = False  # visão geral do cliente (D-104)
    contribui: bool = False  # o software do cliente também manda dados (D-232)
    agente: Agente | None = None  # acesso de um agente da equipe (D-176)
    etiqueta: str | None = None  # marca o que entra por este acesso (D-234)

    @property
    def dias_restantes(self) -> int | None:
        """Dias inteiros até o token compartilhado vencer (0: vence hoje)."""
        if not (self.compartilhado or self.agente) or self.expira_em is None:
            return None
        return max(0, int((self.expira_em - time.time()) // 86_400))

    @property
    def aviso_validade(self) -> str | None:
        """Para o cliente renovar antes de parar (D-112)."""
        dias = self.dias_restantes
        if dias is None or dias > AVISAR_DIAS:
            return None
        quando = "hoje" if dias == 0 else "amanhã" if dias == 1 else f"em {dias} dias"
        return (
            f"Este token vence {quando} ({_dia(self.expira_em)}). Peça a renovação a quem o "
            "forneceu: o token continua o mesmo, sem mexer na sua integração."
        )

    @property
    def solicitar(self) -> bool:
        return self.pedidos != "nao"

    @property
    def escopo(self) -> Carteira | None:
        """Cliente para filtrar leituras; ``None`` quando vê tudo (ia, curador)."""
        if self.papel != "leitor" or self.cliente is None:
            return None
        return Carteira(self.cliente, self.geral)

    @property
    def conta(self) -> str:
        """De quem é o limite por minuto: do cliente, somando os acessos dele, ou do token."""
        return str(self.cliente) if self.escopo is not None else self.impressao

    @property
    def quem(self) -> str:
        """Quem pegou um pedido ou uma tarefa. Cada token é um; um agente é o nome dele."""
        return self.agente.quem if self.agente else self.impressao

    def pode(self, permissao: str) -> bool:
        """Permissão de trabalho, também para os tokens de papel fixo."""
        if self.agente:
            return self.agente.pode(permissao)
        return self.papel in ("ia", "curador") or (self.papel, permissao) == ("robo", CAPTURAR)

    @property
    def ve_problemas(self) -> bool:
        """A lista de problemas inteira, e não só os que ele anotou."""
        return self.pode(OPERAR) or self.pode(FISCALIZAR)

    @property
    def rotas(self) -> frozenset[str]:
        """As rotas de um agente: o básico e o das permissões dele."""
        assert self.agente is not None
        return DO_AGENTE.union(*(ROTAS_DO_AGENTE[p] for p in self.agente.permissoes))

    @property
    def rotulo(self) -> str:
        if self.agente:
            return self.agente.quem
        return f"{self.papel}@{self.cliente}" if self.cliente else self.papel


def impressao(token: str) -> str:
    return "token:" + hashlib.sha256(token.encode()).hexdigest()[:10]


def ler_arquivo_tokens(caminho: Path) -> list[str]:
    """Uma entrada por linha; linha vazia e ``#`` são ignoradas."""
    linhas = caminho.read_text(encoding="utf-8").splitlines()
    return [x.strip() for x in linhas if x.strip() and not x.strip().startswith("#")]


def _montar(entradas: list[str]) -> list[tuple[bytes, Identidade]]:
    tokens = []
    for entrada in entradas:
        papel, _, token = entrada.partition(":")
        nome, _, cliente = papel.partition("@")
        tokens.append(
            (
                token.encode(),
                Identidade(
                    nome,
                    cliente or None,
                    impressao(token),
                    hashlib.sha256(entrada.encode()).hexdigest(),
                ),
            )
        )
    return tokens


def ate_virar() -> dict[str, str]:
    """As contas são por minuto cheio: quem foi barrado no segundo 50 espera 10, e não 60."""
    return {"Retry-After": str(61 - int(time.time() % 60))}


class PorMinuto:
    """Quanto cada um gastou no minuto cheio de agora. Só memória, com teto de chaves."""

    MAXIMO = 10_000

    def __init__(self) -> None:
        self._minuto = 0
        self._usos: Counter[Any] = Counter()

    @staticmethod
    def agora() -> int:
        return int(time.time() // 60)

    def n(self, chave: Any) -> int:
        if (minuto := self.agora()) != self._minuto:
            self._minuto = minuto
            self._usos.clear()
        return self._usos.get(chave, 0)

    def somar(self, chave: Any, n: int = 1) -> int:
        total = self.n(chave) + n
        if chave in self._usos or len(self._usos) < self.MAXIMO:
            self._usos[chave] = total
        return total


def rede(ip: str) -> str:
    return ":".join(ip.split(":")[:4]) if ":" in ip else ip  # IPv6: a rede, não o aparelho


class Freio:
    """Códigos errados por endereço e por minuto (D-196). Quem já entrou com um código bom continua
    entrando, mesmo do mesmo endereço: escritório e aplicativos de IA dividem a saída."""

    def __init__(self, por_minuto: int) -> None:
        self.por_minuto = por_minuto
        self.erros = PorMinuto()
        self._bons: set[bytes] = set()

    def conferir(self, ip: str, token: str) -> None:
        if not self.por_minuto or self.erros.n(rede(ip)) < self.por_minuto:
            return
        if hashlib.sha256(token.encode()).digest() not in self._bons:
            raise HTTPException(
                429,
                "muitas tentativas com código errado deste endereço; tente no próximo minuto",
                headers=ate_virar(),
            )

    def errou(self, ip: str) -> None:
        self.erros.somar(rede(ip))

    def entrou(self, token: str) -> None:
        if len(self._bons) >= 5_000:
            self._bons.clear()
        self._bons.add(hashlib.sha256(token.encode()).digest())


class Autenticador:
    """Tokens do ambiente mais os do arquivo, relido quando a data de modificação muda.

    Arquivo inválido (formato, token repetido, ilegível) não derruba ninguém: fica a lista
    anterior e o erro vai para o log e para ``erro_arquivo`` (telemetria de quem opera).
    """

    def __init__(self, settings: Settings, db: Database | None = None) -> None:
        self.db = db
        self.freio = Freio(settings.falhas_por_minuto)
        self._ambiente = list(settings.tokens)
        self._arquivo = settings.tokens_arquivo
        self._marca: tuple[int, int] | None = None
        self.erro_arquivo: str | None = None
        self._tokens = _montar(self._ambiente)
        self.recarregar()

    def recarregar(self) -> None:
        if self._arquivo is None:
            return
        try:
            info = self._arquivo.stat()
        except OSError:
            if self._marca is not None or self.erro_arquivo is None:
                self.erro_arquivo = "arquivo de tokens não encontrado"
                log.warning("arquivo de tokens não encontrado: %s", self._arquivo)
            return
        marca = (info.st_mtime_ns, info.st_size)
        if marca == self._marca:
            return
        self._marca = marca
        try:
            entradas = self._ambiente + ler_arquivo_tokens(self._arquivo)
            validar_tokens(entradas)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            # A mensagem de validar_tokens não traz o token, só o formato esperado.
            self.erro_arquivo = str(exc) if isinstance(exc, ValueError) else "arquivo ilegível"
            log.warning(
                "arquivo de tokens recusado, mantida a lista anterior: %s", self.erro_arquivo
            )
            return
        self._tokens = _montar(entradas)
        self.erro_arquivo = None
        log.info("tokens recarregados: %d", len(self._tokens))

    def clientes_fixos(self) -> set[str]:
        """Clientes com token no ambiente ou no arquivo."""
        self.recarregar()
        return {i.cliente for _, i in self._tokens if i.papel == "leitor" and i.cliente}

    async def nomes(self, conn: AsyncConnection) -> dict[str, str]:
        """Impressão -> de quem é o acesso. É a impressão que fica na auditoria e nas capturas."""
        self.recarregar()
        fixos = {i.impressao: i.rotulo for _, i in self._tokens}
        t = compartilhamentos.c
        feitos = {
            f"token:{r.digest[:10]}": r.cliente if r.agente else f"leitor@{r.cliente}"
            for r in await conn.execute(select(t.digest, t.cliente, t.agente))
        }
        return fixos | feitos

    async def entrar(self, token: str, ip: str) -> Identidade | None:
        """``autenticar`` com o freio: é por aqui que toda porta de fora confere o código."""
        self.freio.conferir(ip, token)
        ident = await self.autenticar(token)
        if ident is None:
            self.freio.errou(ip)
        else:
            self.freio.entrou(token)
        return ident

    async def da_chamada(self, scope: Any) -> Identidade | None:
        """Quem está chamando. Confere uma vez por requisição: porteiro, rota e MCP perguntam."""
        if "datalake.acesso" not in scope:
            token = token_de(scope)
            scope["datalake.acesso"] = await self.entrar(token, ip_de(scope)) if token else None
        ident: Identidade | None = scope["datalake.acesso"]
        return ident

    async def autenticar(self, token: str) -> Identidade | None:
        fixa = self.identificar(token)
        v = visoes.c
        if self.db and fixa and fixa.papel == "leitor":
            q = select(v.cliente).where(v.cliente == fixa.cliente, v.etiqueta == GERAL)
            geral = await self.db.num_passo(lambda conn: conn.scalar(q))
            return replace(fixa, geral=True) if geral else fixa
        if fixa or not self.db or not token.startswith(("dlr_", ACESSO)) or len(token) != 47:
            return fixa
        digest = hashlib.sha256(token.encode()).hexdigest()
        t, k = compartilhamentos.c, conexoes.c
        # O aplicativo conectado (D-140) é o próprio código de acesso, com outro segredo: mesmos
        # limites, mesma impressão na auditoria, e para junto com ele.
        dono: Any = t.digest == digest
        if token.startswith(ACESSO):
            dono = t.id == (
                select(k.compartilhamento_id)
                .where(k.acesso == digest, k.acesso_expira > time.time())
                .scalar_subquery()
            )
        q = (
            select(
                t.id,
                t.digest,
                t.cliente,
                t.expira,
                t.solicitar,
                t.agente,
                t.contribuir,
                t.etiqueta,
                v.etiqueta.label("geral"),
            )
            .select_from(
                compartilhamentos.outerjoin(
                    visoes, and_(v.cliente == t.cliente, v.etiqueta == GERAL)
                )
            )
            .where(dono, t.revogado == 0, t.expira > time.time())
        )

        async def ler(conn: AsyncConnection) -> Any:
            return (await conn.execute(q)).first()

        r = await self.db.num_passo(ler)
        if not r or not r.cliente:
            return None
        if r.agente:
            return Identidade(
                "ia",
                None,
                f"token:{r.digest[:10]}",
                r.digest,
                r.expira,
                agente=agentes_ia.montar(r.id, r.cliente, r.agente),
                etiqueta=r.etiqueta,
            )
        return Identidade(
            "leitor",
            r.cliente,
            f"token:{r.digest[:10]}",
            r.digest,
            r.expira,
            True,
            PEDIDOS[r.solicitar],
            r.geral is not None,
            contribui=bool(r.contribuir),
            etiqueta=r.etiqueta,
        )

    async def motivo_recusa(self, token: str) -> str:
        """Por que o token não entrou. "Vencido" só para quem tem o segredo de um token que já
        valeu: quem chuta recebe "token inválido"."""
        if self.db and token.startswith("dlr_") and len(token) == 47:
            t = compartilhamentos.c
            digest = hashlib.sha256(token.encode()).hexdigest()
            async with self.db.leitura() as conn:
                expira = await conn.scalar(
                    select(t.expira).where(t.digest == digest, t.revogado == 0)
                )
            if expira is not None and expira <= time.time():
                return f"token vencido em {_dia(expira)}: peça a renovação a quem o forneceu"
        return "token inválido"

    def identificar(self, token: str) -> Identidade | None:
        self.recarregar()  # um stat por requisição: microssegundos
        recebido = token.encode()
        achado = None
        for valor, ident in self._tokens:  # percorre todos: tempo constante
            if hmac.compare_digest(valor, recebido):
                achado = ident
        if achado and achado.expira_em is not None and time.time() >= achado.expira_em:
            return None
        return achado


def _de_consulta(dep: Dependant) -> list[str]:
    """Nomes que a rota lê do endereço, os dela e os das dependências."""
    return [p.alias for p in dep.query_params] + [
        nome for sub in dep.dependencies for nome in _de_consulta(sub)
    ]


def _recusar_desconhecidos(request: Request) -> None:
    """Filtro com o nome errado, ignorado em silêncio, devolvia a base inteira como se fosse a
    resposta (D-142), também à equipe (D-285)."""
    rota = request.scope["route"]
    aceitos = list(dict.fromkeys(_de_consulta(rota.dependant)))
    if sobram := [a for a in request.query_params if a not in aceitos]:
        trechos = [
            f"{a[:40]} não existe" + (f" (seria {p}?)" if (p := parecido(a, aceitos)) else "")
            for a in sobram[:5]
        ]
        raise HTTPException(422, f"{'; '.join(trechos)}. Aceitos: {', '.join(aceitos) or 'nenhum'}")


def pela_cloudflare(scope: Any) -> str:
    """O endereço de quem chamou, como a Cloudflare disse. Vazio, se ela não está no caminho."""
    dito = dict(scope["headers"]).get(b"cf-connecting-ip", b"").decode("latin-1").strip()
    try:
        return str(ipaddress.ip_address(dito))
    except ValueError:
        return ""


def ip_de(scope: Any) -> str:
    """O endereço de quem chama. Se chega um da rede interna, é o do túnel ou o do proxy, e vale o
    que a Cloudflare disse (D-286). De fora, o cabeçalho não conta: qualquer um o escreve."""
    ip = str((scope.get("client") or ("?",))[0])
    return (pela_cloudflare(scope) or ip) if interno(ip) else ip


def token_de(scope: Any) -> str:
    """O código que veio em ``Authorization: Bearer``, ou vazio."""
    cabecalho = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
    esquema, _, token = cabecalho.partition(" ")
    return token.strip() if esquema.lower() == "bearer" else ""


def _processo(request: Request) -> str | None:
    """O processo de que a rota trata: se estiver na base auxiliar, volta para o banco (D-304)."""
    if nome := request.path_params.get("entidade") or request.query_params.get("entidade"):
        return str(nome)
    chave = request.path_params.get("chave")
    if chave and request.scope["route"].path.startswith("/v1/chaves/"):
        with contextlib.suppress(ValueError):  # chave mal escrita: quem diz é a rota
            return parse_chave(chave).entidade
    return None


def exigir(*papeis: str) -> Callable[[Request], Awaitable[Identidade]]:
    """Dependência FastAPI. O curador passa em tudo."""

    autorizados = frozenset((*papeis, "curador"))

    async def dependencia(request: Request, _credencial: object = bearer) -> Identidade:
        if not (token := token_de(request.scope)):
            raise HTTPException(401, "envie Authorization: Bearer <token>")
        autenticador: Autenticador = request.app.state.autenticador
        ident = await autenticador.da_chamada(request.scope)
        if ident is None:
            request.app.state.medidor.falha_autenticacao(ip_de(request.scope))
            raise HTTPException(401, await autenticador.motivo_recusa(token))
        request.state.ident = ident  # para contar o uso, inclusive o que for recusado (D-241)
        if ident.aviso_validade:
            request.state.token_dias = ident.dias_restantes
        if ident.compartilhado:
            rota = request.scope["endpoint"].__name__
            leitura = request.method in ("GET", "HEAD") and rota in LEITURAS_COMPARTILHADAS
            pedido = ident.solicitar and rota in SOLICITAR_COMPARTILHADO
            if rota in CONTRIBUIR_COMPARTILHADO and not ident.contribui:
                raise HTTPException(
                    403, "este acesso só lê: peça a permissão de contribuir a quem o forneceu"
                )
            contribuicao = rota in CONTRIBUIR_COMPARTILHADO
            if not (leitura or pedido or contribuicao or rota in ESCRITAS_COMPARTILHADAS):
                raise HTTPException(403, "fora do compartilhamento")
        if ident.agente:
            if request.scope["endpoint"].__name__ not in ident.rotas:
                pode = ", ".join(sorted(ident.agente.permissoes)) or "nada"
                raise HTTPException(403, f"fora do acesso deste agente, que pode: {pode}")
        elif ident.papel not in autorizados:
            raise HTTPException(403, f"o papel {ident.papel} não pode fazer isto")
        if request.method == "GET" and request.query_params:
            _recusar_desconhecidos(request)
        if alvo := _processo(request):
            await request.app.state.servicos.trazer(alvo, ident.escopo)
        return ident

    dependencia.__dict__["perfis_autorizados"] = autorizados
    return dependencia
