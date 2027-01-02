from __future__ import annotations

import contextlib
import copy
import shutil
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.tools.base import Tool
from sqlalchemy.engine import make_url

from datalake import db, troca
from datalake.api import auth
from datalake.api.app import create_app
from datalake.config import Settings
from datalake.db import migrate
from datalake.servicos import Servicos

db.SINCRONIA = "NORMAL"  # a suíte não precisa sobreviver a queda de energia

RAIZ = Path(__file__).resolve().parent.parent
PACOTE = RAIZ / "pacotes" / "juridico"
FIXTURES = PACOTE / "fixtures"

TOKENS = {
    "supervisor": "supervisor-teste-0123456789abcdef",
    "robo": "robo-token-0123456789abcdef",
    "leitor_a": "leitor-a-token-0123456789ab",
    "leitor_b": "leitor-b-token-0123456789ab",
    "ia": "ia-token-0123456789abcdefgh",
    "curador": "curador-token-0123456789abcd",
}


# --- Preparo mais barato (D-164). Só o preparo: cada teste continua com banco, pacote e app dele.


@pytest.fixture(scope="session")
def banco_pronto(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Um banco vazio já na última migration, montado uma vez por execução."""
    destino = tmp_path_factory.mktemp("banco") / "pronto.db"
    migrate(Settings(database_url=f"sqlite+aiosqlite:///{destino}", tokens=[]))
    with contextlib.closing(sqlite3.connect(destino)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # o arquivo sozinho tem tudo
    return destino


@pytest.fixture(autouse=True)
def _migrar_por_copia(banco_pronto: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Banco novo nasce da cópia; o que já existe passa pelas migrations de verdade. Quem testa
    migration chama ``datalake.db.migrate`` ou ``datalake.troca``, que não mudam aqui."""
    atualizar = troca.atualizar

    def migrar(settings: Settings, **kw: Any) -> str | None:
        caminho = make_url(settings.database_url).database if settings.is_sqlite else None
        if not caminho or caminho == ":memory:" or Path(caminho).exists():
            return atualizar(settings, **kw)
        Path(caminho).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(banco_pronto, caminho)
        return None

    monkeypatch.setattr("datalake.servicos.troca.atualizar", migrar)


@pytest.fixture(autouse=True)
def _minuto_parado(monkeypatch: pytest.MonkeyPatch) -> None:
    """Os limites contam por minuto cheio do relógio: o teste que faz 40 chamadas na virada via a
    conta recomeçar no meio."""
    monkeypatch.setattr(auth.PorMinuto, "agora", staticmethod(lambda: 1_000))


@pytest.fixture(scope="session", autouse=True)
def _ferramentas_uma_vez() -> Iterator[None]:
    """O esquema dos argumentos de cada ferramenta do MCP sai da assinatura, que não muda entre um
    app e outro: monta na primeira vez e depois só troca a função (que é a do app do teste)."""
    original = Tool.from_function.__func__  # type: ignore[attr-defined]
    prontas: dict[Any, Tool] = {}

    def from_function(cls: type[Tool], fn: Any, *args: Any, **kw: Any) -> Tool:
        chave = (fn.__code__, repr(fn.__defaults__), repr(fn.__kwdefaults__), repr((args, kw)))
        if (pronta := prontas.get(chave)) is None:
            pronta = prontas[chave] = original(cls, fn, *args, **kw)
        novos = {"fn": fn, "parameters": copy.deepcopy(pronta.parameters)}
        return pronta.model_copy(update=novos)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Tool, "from_function", classmethod(from_function))
        yield


def cabecalho(papel: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[papel]}"}


@pytest.fixture
def pacote(tmp_path: Path) -> Path:
    """Cópia do pacote jurídico, para os testes poderem acrescentar scripts."""
    destino = tmp_path / "pacotes" / "juridico"
    shutil.copytree(PACOTE, destino)
    return destino


@pytest.fixture
def settings(tmp_path: Path, pacote: Path) -> Settings:
    return Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'datalake.db'}",
        data_dir=tmp_path,
        pacotes=[pacote],
        tokens=[
            f"supervisor@plantao:{TOKENS['supervisor']}",
            f"robo:{TOKENS['robo']}",
            f"leitor@a:{TOKENS['leitor_a']}",
            f"leitor@b:{TOKENS['leitor_b']}",
            f"ia:{TOKENS['ia']}",
            f"curador:{TOKENS['curador']}",
        ],
        executor_processos=1,
        script_timeout_seconds=5,
        avisos_aceitos=["sem_backup_remoto"],
        reler_fichas=False,  # os testes que olham a releitura ligam (D-149)
    )


class Cliente:
    """TestClient com atalhos: ``processar()`` roda o worker até esvaziar a fila."""

    def __init__(self, client: TestClient, servicos: Servicos) -> None:
        self.http = client
        self.servicos = servicos

    def processar(self) -> int:
        n: int = self.http.portal.call(self.servicos.pipeline.processar_tudo)  # type: ignore[union-attr]
        return n

    def enviar(self, chave: str, conteudo: Any, **extra: Any) -> dict[str, Any]:
        r = self.http.post(
            "/v1/brutos",
            json={"chave": chave, "conteudo": conteudo, **extra},
            headers=cabecalho("robo"),
        )
        assert r.status_code == 202, r.text
        resultado: dict[str, Any] = r.json()
        return resultado

    def get(self, url: str, papel: str = "curador", **kw: Any) -> Any:
        return self.http.get(url, headers=cabecalho(papel), **kw)

    def post(self, url: str, papel: str = "curador", **kw: Any) -> Any:
        return self.http.post(url, headers=cabecalho(papel), **kw)


@pytest.fixture
def cliente(settings: Settings) -> Iterator[Cliente]:
    servicos = Servicos(settings)
    app = create_app(settings, servicos, tarefas=False)
    with TestClient(app) as client:
        yield Cliente(client, servicos)


# Casos aprovados antigos com CNJ de dígito verificador errado. O id das publicações deles é
# hash do texto (que contém o número), então trocar no arquivo mudaria o esperado sem o script
# mudar. Nos testes que passam pelo pipeline (que recusa DV errado, D-52), troca ao carregar.
_DV_CORRIGIDO = {
    "1000001-11.2026.8.19.0001": "1000001-52.2026.8.19.0001",
    "1000003-33.2020.8.20.0001": "1000003-05.2020.8.20.0001",
}


# A migration mais nova: os testes que conferem a revisão do banco não mudam a cada uma.
ULTIMA = max(
    p.name[:4]
    for p in (Path(__file__).parents[1] / "src/datalake/migrations/versions").glob("0*.py")
)


def desfazer_ate_0027(conn: sqlite3.Connection) -> None:
    """O banco de antes da 0028, para um teste que finge um mais antigo."""
    for tabela in ("retirados", "trabalhos", "perguntas", "respostas", "entregas"):  # 0036, 0035
        conn.execute(f"DROP TABLE {tabela}")
    # 0045, 0043, 0041 a 0038
    for tabela in (
        "cotas",
        "fora_do_mcp",
        "aceitos",
        "conferencias",
        "cadernos",
        "sais",
        "correcoes",
        "guardados",
        "leituras",
        "tamanhos",
        "acervo",
    ):
        conn.execute(f"DROP TABLE {tabela}")
    for coluna in (
        "papel",
        "entrega",
        "fontes",
        "ate",
        "empresa",
        "mantida",
        "unica_em",
    ):  # 0044 a 0049
        conn.execute(f"ALTER TABLE vigias DROP COLUMN {coluna}")
    conn.execute("DROP INDEX ix_limpos_bruto")
    conn.execute("ALTER TABLE brutos DROP COLUMN visto_em")  # 0037
    conn.execute("DROP TABLE etiquetas_retiradas")  # 0034
    conn.execute("DROP TABLE travas")  # 0033
    conn.execute("DROP TABLE usos")  # criada pela 0032, que apaga a relatorios
    conn.execute("CREATE TABLE relatorios (destino, fim, dados, PRIMARY KEY (destino, fim))")
    conn.execute("ALTER TABLE compartilhamentos DROP COLUMN contribuir")
    conn.execute("ALTER TABLE compartilhamentos DROP COLUMN etiqueta")
    conn.execute("ALTER TABLE solicitacoes DROP COLUMN etiqueta")
    conn.execute("DROP TABLE ligacoes_decididas")
    for nome in ("com_conflito", "audiencia", "tribunal", "novidade", "uf", "so_numero"):
        conn.execute(f"DROP INDEX ix_entidades_{nome}")
    conn.execute("CREATE INDEX ix_entidades_conflitos ON entidades (conflitos)")


def fixture_texto(caminho: str) -> str:
    texto = (FIXTURES / caminho).read_text(encoding="utf-8")
    for velho, novo in _DV_CORRIGIDO.items():
        texto = texto.replace(velho, novo)
        texto = texto.replace(
            velho.replace("-", "").replace(".", ""), novo.replace("-", "").replace(".", "")
        )
    return texto


def sem_o_original(cliente: Cliente) -> None:
    """O corpo da captura já não existe: a base é de antes do arquivo frio, ou a pasta se perdeu."""
    cliente.servicos.settings.retencao_bruto_seconds = 0
    assert cliente.post("/v1/manutencao").status_code == 200
    shutil.rmtree(cliente.servicos.settings.arquivo_frio)
