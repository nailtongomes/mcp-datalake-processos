"""Checagens de Go Live (D-77): configuração arriscada e teste de fumaça do serviço no ar.

``verificar_config`` só lê as configurações (nada de rede ou banco): roda antes de subir, no
log da subida e no comando ``datalake verificar-config``. ``smoke`` chama o serviço no ar como
um cliente faria, sem gravar nada, e é o que o ``deploy/atualizar.sh`` usa para decidir se a
versão nova fica ou volta.
"""

from __future__ import annotations

import ipaddress
import time
from dataclasses import asdict, dataclass
from typing import Any

import httpx

from . import remoto, webhooks
from .config import Settings, problema_token

ERRO, ALERTA, INFO = "erro", "alerta", "info"


@dataclass
class Aviso:
    nivel: str
    codigo: str
    mensagem: str
    correcao: str = ""  # o que pôr no .env


def _padrao(campo: str) -> str:
    return f"DATALAKE_{campo.upper()}={Settings.model_fields[campo].default}"


def interno(ip: str) -> bool:
    """Endereço da rede interna, ou o que nem endereço é."""
    try:
        return not ipaddress.ip_address(ip).is_global
    except ValueError:
        return True


def a_avisar(s: Settings, endereco_errado: str = "") -> list[Aviso]:
    """O que pede ação (D-204). Alerta que o dono aceitou sai; erro não se aceita."""
    return [
        a
        for a in verificar_config(s, endereco_errado)
        if a.nivel == ERRO or (a.nivel == ALERTA and a.codigo not in s.avisos_aceitos)
    ]


def verificar_config(s: Settings, endereco_errado: str = "") -> list[Aviso]:
    """``endereco_errado``: visto no ar, pelo ``Medidor``; antes de subir não dá para saber."""
    avisos: list[Aviso] = []

    def add(nivel: str, codigo: str, mensagem: str, correcao: str = "") -> None:
        avisos.append(Aviso(nivel, codigo, mensagem, correcao))

    papeis = [t.partition(":")[0].split("@", 1)[0] for t in s.tokens]
    if not s.tokens and s.tokens_arquivo is None:
        add(ERRO, "sem_tokens", "nenhum token: defina DATALAKE_TOKENS")
    # Com arquivo de tokens, o curador pode estar lá.
    if "curador" not in papeis and s.tokens_arquivo is None:
        add(
            ALERTA,
            "sem_curador",
            "nenhum token de curador no ambiente: ninguém aprova nada",
            "acrescente curador:<token> em DATALAKE_TOKENS",
        )
    for entrada in s.tokens:  # validar_tokens já barra na subida; aqui só por garantia
        papel, _, token = entrada.partition(":")
        if motivo := problema_token(token):
            add(ERRO, "token_fraco", f"{papel}: {motivo}")
    if s.tokens_arquivo is not None and not s.tokens_arquivo.exists():
        add(
            ALERTA,
            "arquivo_tokens",
            "DATALAKE_TOKENS_ARQUIVO aponta para arquivo inexistente",
            "crie o arquivo ou tire DATALAKE_TOKENS_ARQUIVO",
        )
    if s.limite_por_minuto == 0:
        add(
            ALERTA,
            "sem_teto",
            "DATALAKE_LIMITE_POR_MINUTO=0: um robô em laço enche a fila",
            _padrao("limite_por_minuto"),
        )
    if s.processos_por_dia == 0:
        add(
            ALERTA,
            "sem_trava",
            "DATALAKE_PROCESSOS_POR_DIA=0: um cliente com visão geral pode copiar a base inteira",
            _padrao("processos_por_dia"),
        )
    if endereco_errado:
        add(
            ALERTA,
            "endereco_do_visitante",
            f"o proxy entrega {endereco_errado} no lugar do endereço de quem chama"
            + (
                "; o serviço está usando o que a Cloudflare diz"
                if interno(endereco_errado)
                else ", e o limite por endereço junta todos ou aceita endereço inventado"
            ),
            "no Caddyfile, copie de deploy/Caddyfile o bloco servers (no topo) e, no site do "
            "datalake, header_up X-Forwarded-For {client_ip}; depois reinicie o Caddy",
        )
    if "leitor@*" in s.consulta_sql:
        add(
            ALERTA,
            "sql_todo_leitor",
            "DATALAKE_CONSULTA_SQL tem leitor@*: todo cliente consulta SQL (na carteira dele)",
            "DATALAKE_CONSULTA_SQL=" + ",".join(x for x in s.consulta_sql if x != "leitor@*"),
        )
    if s.consulta_sql and s.consulta_sql_por_dia == 0:
        add(
            ALERTA,
            "sql_sem_cota",
            "DATALAKE_CONSULTA_SQL_POR_DIA=0: consulta SQL sem teto",
            _padrao("consulta_sql_por_dia"),
        )
    if not s.backup_diario:
        add(
            ALERTA,
            "sem_backup",
            "DATALAKE_BACKUP_DIARIO=false: nenhuma cópia local do banco",
            "DATALAKE_BACKUP_DIARIO=true",
        )
    if not remoto.ligado(s):
        add(
            ALERTA,
            "sem_backup_remoto",
            "sem DATALAKE_BACKUP_S3_*: se o servidor se perder, o backup vai junto (D-138)",
            "preencha as quatro DATALAKE_BACKUP_S3_* e DATALAKE_BACKUP_SENHA",
        )
    elif motivo := remoto.problema(s):
        add(
            ERRO,
            "backup_remoto",
            f"a cópia fora do servidor não vai sair: {motivo}",
            "complete ou apague as DATALAKE_BACKUP_S3_*",
        )
    if motivo := webhooks.problema_do_mensageiro(s):
        add(
            ERRO,
            "mensageiro",
            f"nenhum webhook vai sair: {motivo}",
            "complete ou apague as DATALAKE_MENSAGEIRO_*",
        )
    if s.aviso_url:
        motivo = webhooks.problema_da_url(s.aviso_url)
        if not motivo and not webhooks.ligado(s):
            motivo = "falta o mensageiro (DATALAKE_MENSAGEIRO_URL e DATALAKE_MENSAGEIRO_TOKEN)"
        if motivo:
            add(
                ERRO,
                "aviso_ao_dono",
                f"o aviso de que o serviço parou não vai sair: {motivo}",
                "corrija ou apague DATALAKE_AVISO_URL",
            )
    if s.arquivo_frio is None:
        add(
            INFO,
            "sem_arquivo_frio",
            "sem DATALAKE_ARQUIVO_FRIO: replay só alcança a retenção dos brutos (D-68)",
        )
    if s.telemetria_publica:
        add(INFO, "telemetria_publica", "telemetria pública ligada (o Pages lê; só agregados)")
    if s.proxies_confiaveis == "127.0.0.1":
        add(INFO, "proxies", "atrás do Caddy, DATALAKE_PROXIES_CONFIAVEIS=* mostra o IP real")
    return avisos


@dataclass
class Passo:
    passo: str
    ok: bool
    detalhe: str
    ms: int


def token_padrao(s: Settings) -> str | None:
    """O primeiro token de curador do ambiente: o smoke roda dentro do contêiner."""
    for entrada in s.tokens:
        papel, _, token = entrada.partition(":")
        if papel.partition("@")[0] == "curador":
            return token
    return None


def smoke(
    url: str, token: str, timeout: float = 10.0, cliente: httpx.Client | None = None
) -> list[Passo]:
    """Fumaça sem gravar: saúde, prontidão, autenticação, painel, SQL, MCP e receitas."""
    passos: list[Passo] = []
    cab = {"Authorization": f"Bearer {token}"}

    def passo(nome: str, fn: Any) -> None:
        inicio = time.perf_counter()
        try:
            detalhe = fn()
            ok = True
        except Exception as exc:  # o smoke relata qualquer falha
            detalhe, ok = f"{type(exc).__name__}: {str(exc)[:200]}", False
        passos.append(Passo(nome, ok, str(detalhe), int((time.perf_counter() - inicio) * 1000)))

    http_proprio = cliente is None
    http = cliente or httpx.Client(base_url=url.rstrip("/"), timeout=timeout)
    try:

        def exigir(r: httpx.Response, status: int = 200) -> httpx.Response:
            if r.status_code != status:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:150]}")
            return r

        def saude() -> str:
            v = exigir(http.get("/health")).json()
            return f"{v.get('versao')} · {v.get('imagem')} · {v.get('commit')}"

        def pronto() -> str:
            return str(exigir(http.get("/ready")).json().get("migracao"))

        def quem() -> str:
            v = exigir(http.get("/v1/quem-sou", headers=cab)).json()
            return f"papel {v['papel']}"

        def telemetria() -> str:
            return str(exigir(http.get("/v1/telemetria", headers=cab)).json()["estado"])

        def painel() -> str:
            r = exigir(http.get("/ui"))
            if "nonce-" not in r.headers.get("content-security-policy", ""):
                raise RuntimeError("painel sem CSP")
            return "CSP ok"

        def sql() -> str:
            r = http.post(
                "/v1/consultas:sql",
                headers=cab,
                json={"sql": "SELECT count(*) FROM processos"},
            )
            if r.status_code == 403:
                return "sem permissão (pulado)"
            return f"{exigir(r).json()['linhas'][0][0]} processos"

        def mcp() -> str:
            corpo = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            r = exigir(
                http.post(
                    "/mcp",
                    json=corpo,
                    headers={**cab, "Accept": "application/json, text/event-stream"},
                )
            )
            return f"{len(r.json()['result']['tools'])} ferramentas"

        def receitas() -> str:
            exigir(http.get("/v1/receitas", headers=cab))
            return "ok"

        for nome, fn in [
            ("saude", saude),
            ("pronto", pronto),
            ("autenticacao", quem),
            ("telemetria", telemetria),
            ("painel", painel),
            ("consulta_sql", sql),
            ("mcp", mcp),
            ("receitas", receitas),
        ]:
            passo(nome, fn)
    finally:
        if http_proprio:
            http.close()
    return passos


def como_dict(itens: list[Aviso] | list[Passo]) -> list[dict[str, Any]]:
    return [asdict(i) for i in itens]
