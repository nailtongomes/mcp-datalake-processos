"""Configuração via variáveis de ambiente (prefixo ``DATALAKE_``). Entra aqui só o que alguém
ajusta, e tudo o que entra está no ``deploy/.env.example``; o resto é constante no módulo que usa
(D-240)."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from .auxiliar import ao_lado

DIA = 86_400

PAPEIS = ("robo", "leitor", "ia", "curador", "supervisor")


TOKEN_MINIMO = 24  # secrets.token_urlsafe(32) dá 43
_PLACEHOLDERS = ("troque", "change", "exemplo", "example", "senha", "password", "token")


def problema_token(token: str) -> str | None:
    """Por que o token não serve (D-77), sem nunca citar o token na mensagem."""
    if len(token) < TOKEN_MINIMO:
        return f"token curto: use {TOKEN_MINIMO}+ caracteres (secrets.token_urlsafe(32))"
    minusculo = token.lower()
    if any(p in minusculo for p in _PLACEHOLDERS) and len(set(minusculo)) < 12:
        return "token parece placeholder do exemplo: gere um aleatório"
    if len(set(token)) < 8:
        return "token com pouca variedade de caracteres: gere um aleatório"
    return None


def validar_tokens(entradas: list[str]) -> None:
    """Formato ``papel:token`` ou ``leitor@cliente:token``; o mesmo token não se repete e não
    pode ser fraco (D-77)."""
    nomeados: set[str] = set()
    vistos: set[str] = set()
    for entrada in entradas:
        papel, _, token = entrada.partition(":")
        nome = papel.split("@", 1)[0]
        if nome == "amostras":  # papel aposentado (D-238): não abre nada e não impede a subida
            continue
        if nome not in PAPEIS or not token:
            raise ValueError(f"token inválido: use papel:token com papel em {', '.join(PAPEIS)}")
        # Uma pessoa por token: dá para saber quem fez e cortar uma sem derrubar a outra (D-254).
        if nome == "supervisor" or papel.startswith("curador@"):
            if not re.fullmatch(rf"{nome}@[a-z0-9_-]{{1,30}}", papel):
                raise ValueError(f"use {nome}@nome com letras minúsculas, números, _ ou -")
            if papel in nomeados:
                raise ValueError(f"{nome} repetido")
            nomeados.add(papel)
        if nome == "leitor" and "@" not in papel:
            raise ValueError("token de leitor precisa do cliente: leitor@cliente:token")
        if motivo := problema_token(token):
            raise ValueError(f"{papel}: {motivo}")
        if token in vistos:
            raise ValueError("o mesmo token aparece duas vezes")
        vistos.add(token)


_PRAZOS_MINIMOS = (  # D-255
    ("retencao_bruto_seconds", 7 * DIA, "7 dias, em segundos"),
    ("retencao_eventos_dias", 30, "dias"),
    ("backup_manter", 1, "cópias"),
    ("backup_remoto_manter", 1, "cópias"),
)


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DATALAKE_",
        extra="ignore",
        hide_input_in_errors=True,  # o erro vai para o log, e o .env tem os tokens
    )

    # --- Banco -----------------------------------------------------------
    database_url: str = "sqlite+aiosqlite:///./data/datalake.db"
    data_dir: Path = Path("./data")

    # --- Biblioteca (schemas e scripts) ------------------------------------
    # Pastas de pacotes, cada uma com schemas/, scripts/ e fixtures/ (D-07).
    pacotes: Annotated[list[Path], NoDecode] = Field(
        default_factory=lambda: [Path("./pacotes/juridico")]
    )

    # Parser novo: as fichas já publicadas são relidas em segundo plano, e o que tiraria dado
    # espera o curador (D-149). false: só com reanalisar(defasadas=true).
    reler_fichas: bool = True

    # --- Acesso ---------------------------------------------------------
    # Lista "papel:token" ou "leitor@cliente:token", separada por vírgula (D-10).
    tokens: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Arquivo com uma entrada por linha (mesmo formato; # comenta). Relido quando muda, sem
    # reiniciar (D-55): somado aos tokens do ambiente. Arquivo inválido mantém a lista anterior.
    tokens_arquivo: Path | None = None
    # Chamadas por minuto (D-246): de cada cliente, somando os acessos dele, e de cada token da
    # equipe. Passou, é atendido devagar; o triplo é recusado (D-299). 0 = só observar.
    limite_por_minuto: int = Field(default=1200, ge=0)
    # Chamadas do mesmo cliente atendidas ao mesmo tempo; as outras esperam a vez (D-246).
    chamadas_juntas: int = Field(default=8, ge=0)
    # Processos diferentes que saem da base para um cliente em 24 h antes de ele ser travado, até
    # o curador liberar (D-247). O que já é da carteira dele não conta. 0 = sem trava.
    processos_por_dia: int = Field(default=3000, ge=0)
    # Sem código de acesso: chamadas por minuto de cada endereço (D-246). 0 = sem limite.
    sem_codigo_por_minuto: int = Field(default=60, ge=0)
    # Tentativas com código errado, por endereço e por minuto (D-196). 0 = sem freio.
    falhas_por_minuto: int = 30
    # Corpo de requisição parado há tantos segundos: a conexão é fechada (D-196).
    corpo_parado_seconds: float = 30

    # --- Ingestão --------------------------------------------------------
    # Texto/HTML acima disso é cortado (o começo fica); JSON acima disso é recusado (D-46).
    max_bruto_bytes: int = 5 * 1024 * 1024
    # Corpo da requisição inteira (lote incluído): acima disso, 413 antes de ler.
    max_requisicao_bytes: int = 64 * 1024 * 1024

    # --- Classificação ---------------------------------------------------
    executor_processos: int = 2
    script_timeout_seconds: float = 10.0
    # Reserva de um bloco de pendências para tratamento externo (IA, n8n): D-12.
    reserva_externa_seconds: int = 30 * 60

    # --- Clientes (D-104, D-106) --------------------------------------------
    # Solicitações diretas por cliente em 24 h; o que passar disso vai para a revisão.
    solicitacoes_diretas_por_dia: int = Field(default=100, ge=0)
    # Quantos pedidos de um cliente podem esperar decisão ao mesmo tempo; o próximo é recusado.
    solicitacoes_esperando_por_cliente: int = Field(default=300, ge=1)
    # Itens por minuto que o software de um cliente manda (D-232): por usuário dele e ao todo.
    # 0 = sem limite.
    contribuicao_por_usuario: int = Field(default=90, ge=0)
    contribuicao_por_software: int = Field(default=900, ge=0)
    # Megabytes que ele manda em 24 h (D-246): o que protege o disco. 0 = sem limite.
    contribuicao_mb_por_dia: int = Field(default=2000, ge=0)
    # Vigias que o cliente cria sem aprovação, e quantos processos novos cada uma pode trazer
    # assim. O que passar espera o curador (D-144).
    vigias_por_cliente: int = Field(default=5, ge=0)
    vigia_processos_sem_aprovacao: int = Field(default=300, ge=0)

    # --- Retenção --------------------------------------------------------
    # Depois deste prazo o corpo de um bruto incorporado é descartado; ficam hash e trecho (D-05).
    retencao_bruto_seconds: int = 180 * DIA  # corpo guardado para reanálise e backtest (D-39)
    # D-68: antes de sair do banco, o corpo vai para esta pasta (disco, volume do MinIO/S3
    # montado). Com ela, a reanálise alcança o passado inteiro e a retenção no banco pode
    # ser curta (ex.: 14 dias). Vazio: <data_dir>/frio, porque nada se apaga por idade (D-305).
    arquivo_frio: Path | None = None
    # D-69: versões limpas mantidas por chave (0: todas). Só poda com o arquivo frio ligado:
    # sem o corpo, a versão é a única prova do que entrou. A trilha de eventos fica.
    versoes_por_chave: int = 0
    retencao_eventos_dias: int = 730  # D-66: depois, a trilha sai do banco e fica na auxiliar
    # D-303: processo sem leitura nem novidade há tantos dias, que ninguém acompanha nem pediu, vai
    # para a base auxiliar e volta quando faz falta. 0: nunca.
    auxiliar_dias: int = Field(default=180, ge=0)
    # D-269: ficha sem mudança há tantos dias fica compactada no banco (0: nunca). Quem lê não
    # vê diferença, e a que mudar volta ao normal sozinha.
    compactar_fichas_dias: int = 14

    # --- Backup local (D-43) ------------------------------------------------
    # Cópia consistente diária (VACUUM INTO) em <data_dir>/backups; guarda as últimas N. As feitas
    # antes de atualizar ou de ação grande ficam à parte (D-255).
    backup_diario: bool = True
    backup_manter: int = 7
    # --- Backup fora da VPS (D-138) ------------------------------------------
    # Cloudflare R2 ou outro armazenamento compatível com S3. Vazio: nada sai daqui. A senha
    # cifra o pacote antes do envio; sem ela ninguém abre, nem você: guarde fora da VPS.
    backup_s3_endpoint: str | None = None
    backup_s3_bucket: str | None = None
    backup_s3_chave_id: str | None = None
    backup_s3_chave_secreta: SecretStr | None = None
    backup_s3_regiao: str = "auto"  # o R2 aceita auto; a AWS pede a dela
    backup_senha: SecretStr | None = None
    backup_remoto_manter: int = 14  # diárias; além delas, a última de cada mês por um ano
    backup_remoto_frio: bool = True  # inclui o arquivo frio (D-68), só o que é novo

    # --- Webhook por cliente (D-212) ------------------------------------------
    # O serviço mensageiro, que entrega e repete. Sem os dois, nenhum webhook sai. O token é o de
    # publicador da aplicação criada para o Datalake.
    mensageiro_url: str = ""
    mensageiro_token: SecretStr | None = None
    # Onde o dono é avisado quando a leitura para, o backup atrasa ou o disco enche (D-260).
    aviso_url: str = ""

    # --- Telemetria (D-41) ---------------------------------------------------
    # Pública: só agregados (contagens, tempos, nomes de fonte/tipo/script), nunca conteúdo,
    # CNJ, nome de parte ou texto de sinal. False: exige token ia.
    telemetria_publica: bool = True
    # Robôs só em dias úteis: "robô parado" não acusa no sábado e no domingo.
    robos_dias_uteis: bool = False

    # --- HTTP ------------------------------------------------------------
    host: str = "0.0.0.0"  # noqa: S104 - serviço em contêiner
    # IPs do proxy reverso cujo X-Forwarded-For vale (uvicorn). "*" no compose de produção,
    # onde a porta só abre para 127.0.0.1 e para o Caddy.
    proxies_confiaveis: str = "127.0.0.1"
    port: int = 8080
    # https://endereco do serviço, para a conexão dos aplicativos (D-140). Vazio: o endereço pelo
    # qual a chamada chegou, que atrás do Caddy já é o certo.
    url_publica: str = ""

    # Riscos de configuração que o dono aceitou: o código sai de Hoje e do log (D-204).
    avisos_aceitos: Annotated[list[str], NoDecode] = Field(default_factory=list)

    # --- Consulta SQL (D-75) -------------------------------------------------
    # Quem pode: rótulos de token (``ia``, ``leitor@cliente``, ``leitor@*``); curador sempre.
    consulta_sql: Annotated[list[str], NoDecode] = Field(default_factory=list)
    consulta_sql_segundos: float = 5.0
    consulta_sql_linhas: int = 5000
    consulta_sql_por_dia: int = 1000  # por token; 0 = sem teto; curador sem cota (D-77)

    @field_validator(
        "tokens",
        "pacotes",
        "consulta_sql",
        "avisos_aceitos",
        mode="before",
    )
    @classmethod
    def _csv(cls, value: object) -> object:
        return _split_csv(value)

    @model_validator(mode="after")
    def _validar_configuracao(self) -> Settings:
        validar_tokens(self.tokens)
        # Prazo curto por engano (dias no lugar de segundos) apagaria a base na primeira limpeza.
        for campo, minimo, unidade in _PRAZOS_MINIMOS:
            if (valor := getattr(self, campo)) < minimo:
                raise ValueError(
                    f"DATALAKE_{campo.upper()}={valor} apagaria dados cedo demais: o mínimo é "
                    f"{minimo} ({unidade})"
                )
        if 0 < self.auxiliar_dias < 30:
            raise ValueError("DATALAKE_AUXILIAR_DIAS: use 0 (nunca) ou de 30 dias em diante")
        if self.arquivo_frio is None and self.arquivo_banco is not None:
            self.arquivo_frio = self.data_dir / "frio"
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def pacote_local(self) -> Path:
        """Scripts aprovados pela API (D-48): ficam no volume, valem sem build nem deploy."""
        return self.data_dir / "pacote-local"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def arquivo_banco(self) -> Path | None:
        """Caminho do arquivo SQLite (``None`` fora do SQLite ou em memória)."""
        from sqlalchemy.engine import make_url

        if not self.is_sqlite:
            return None
        banco = make_url(self.database_url).database
        return Path(banco) if banco and banco != ":memory:" else None

    @property
    def arquivo_auxiliar(self) -> Path | None:
        """Para onde vai o processo que ninguém usa (D-303)."""
        banco = self.arquivo_banco
        return banco and ao_lado(banco)


@lru_cache
def get_settings() -> Settings:
    return Settings()
