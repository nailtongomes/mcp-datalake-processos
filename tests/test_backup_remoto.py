"""Backup fora do servidor (D-138): cifrado, com volta testada, contra um S3 de mentira."""

from __future__ import annotations

import io
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from datalake import backup, cli, remoto, telemetria
from datalake.auxiliar import Auxiliar
from datalake.config import Settings
from datalake.db import migrate
from datalake.verificacao import verificar_config

from .conftest import ULTIMA

SENHA = "uma senha bem comprida"
SEGREDO = "segredo-que-nao-pode-vazar"


class Balde:
    """Guarda em memória e responde como o S3 do que usamos: PUT, GET, DELETE e a listagem."""

    def __init__(self) -> None:
        self.objetos: dict[str, bytes] = {}
        self.falhas: list[int] = []
        self.pedidos: list[tuple[str, str]] = []
        self.http = httpx.Client(transport=httpx.MockTransport(self._responder))

    def _responder(self, r: httpx.Request) -> httpx.Response:
        corpo = r.read()
        assert r.url.host == "conta.r2.cloudflarestorage.com"
        assert re.fullmatch(
            r"AWS4-HMAC-SHA256 Credential=id/\d{8}/auto/s3/aws4_request, "
            r"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature=[0-9a-f]{64}",
            r.headers["authorization"],
        )
        assert SEGREDO not in str(r.headers) + str(r.url)
        nome = r.url.path.removeprefix("/meu-balde").lstrip("/")
        self.pedidos.append((r.method, nome))
        if self.falhas:
            return httpx.Response(self.falhas.pop(0), text="<Error><Code>Falhou</Code></Error>")
        if r.method == "PUT":
            assert "content-length" in r.headers  # o R2 não aceita envio sem tamanho
            import hashlib

            assert hashlib.sha256(corpo).hexdigest() == r.headers["x-amz-content-sha256"]
            self.objetos[nome] = corpo
            return httpx.Response(200)
        if r.method == "DELETE":
            self.objetos.pop(nome, None)
            return httpx.Response(204)
        if nome:
            achado = self.objetos.get(nome)
            return httpx.Response(200, content=achado) if achado else httpx.Response(404)
        # Duas por página: a listagem de verdade também vem em pedaços.
        chaves = sorted(self.objetos)
        inicio = int(r.url.params.get("continuation-token", 0))
        pagina = "".join(
            f"<Contents><Key>{k}</Key><Size>{len(self.objetos[k])}</Size></Contents>"
            for k in chaves[inicio : inicio + 2]
        )
        if inicio + 2 < len(chaves):
            pagina += f"<NextContinuationToken>{inicio + 2}</NextContinuationToken>"
        return httpx.Response(200, text=f"<ListBucketResult>{pagina}</ListBucketResult>")

    def nomes(self, tipo: str = "") -> list[str]:
        return sorted(n.removeprefix("datalake/") for n in self.objetos if f"/{tipo}" in n)


@pytest.fixture
def balde(monkeypatch: pytest.MonkeyPatch) -> Balde:
    b = Balde()
    monkeypatch.setattr(remoto.time, "sleep", lambda _: None)
    original = remoto.Deposito.__init__
    monkeypatch.setattr(
        remoto.Deposito, "__init__", lambda self, s, http=None: original(self, s, http or b.http)
    )
    return b


@pytest.fixture
def s(settings: Settings, tmp_path: Path) -> Settings:
    settings.backup_s3_endpoint = "https://conta.r2.cloudflarestorage.com"
    settings.backup_s3_bucket = "meu-balde"
    settings.backup_s3_chave_id = "id"
    settings.backup_s3_chave_secreta = SecretStr(SEGREDO)
    settings.backup_senha = SecretStr(SENHA)
    settings.arquivo_frio = tmp_path / "frio"
    migrate(settings)
    _marcar(settings, "primeiro")
    (settings.pacote_local / "scripts").mkdir(parents=True)
    (settings.pacote_local / "scripts" / "meu.py").write_text("VERSAO = 1\n")
    ha_uma_hora = time.time() - 3_600
    os.utime(_frio(settings, "a" * 64, b"captura antiga"), (ha_uma_hora, ha_uma_hora))
    return settings


def _marcar(s: Settings, texto: str) -> None:
    with closing(sqlite3.connect(str(s.arquivo_banco))) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS marca (t TEXT)")
        c.execute("DELETE FROM marca")
        c.execute("INSERT INTO marca VALUES (?)", (texto,))


def _marca(s: Settings) -> str:
    with closing(sqlite3.connect(str(s.arquivo_banco))) as c:
        return str(c.execute("SELECT t FROM marca").fetchone()[0])


def _frio(s: Settings, hash_: str, corpo: bytes) -> Path:
    assert s.arquivo_frio is not None
    caminho = s.arquivo_frio / hash_[:2] / f"{hash_}.zlib"
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(corpo)
    return caminho


# --- Cifra e assinatura ---------------------------------------------------------------------


@pytest.mark.parametrize("tamanho", [0, 1, remoto.BLOCO, remoto.BLOCO + 1, 3 * remoto.BLOCO])
def test_o_que_entra_na_cifra_e_o_que_sai(tamanho: int) -> None:
    claro = os.urandom(tamanho)
    cifrado = _cifrar(claro)
    assert claro[:64] not in cifrado or not tamanho > 8
    assert io.BufferedReader(remoto.Decifrador(io.BytesIO(cifrado), SENHA)).read() == claro


def _cifrar(claro: bytes) -> bytes:
    destino = io.BytesIO()
    c = remoto.Cifrador(destino, SENHA)
    for i in range(0, len(claro), 700_001):
        c.write(claro[i : i + 700_001])
    c.fechar()
    assert c.bytes == len(destino.getvalue())
    return destino.getvalue()


def test_adulterado_cortado_ou_com_outra_senha_nao_abre() -> None:
    bom = _cifrar(os.urandom(2 * remoto.BLOCO + 10))
    cabeca = len(remoto.MARCA) + 24
    bloco = 5 + remoto.BLOCO + 16
    trocado = bom[:cabeca] + bom[cabeca + bloco : cabeca + 2 * bloco] + bom[cabeca:]
    virado = bytearray(bom)
    virado[-3] ^= 1
    for ruim, senha, motivo in (
        (bom, "outra senha comprida", "senha errada"),
        (bom[: cabeca + bloco], SENHA, "cortado"),
        (bytes(virado), SENHA, "corrompido"),
        (trocado, SENHA, "decifrar"),
        (b"PK\x03\x04", SENHA, "não é um pacote"),
    ):
        with pytest.raises(remoto.RemotoInvalido, match=motivo):
            io.BufferedReader(remoto.Decifrador(io.BytesIO(ruim), senha)).read()


@pytest.mark.parametrize(
    ("consulta", "assinatura"),
    [
        (
            {"lifecycle": ""},
            "fea454ca298b7da1c68078a5d1bdbfbbe0d65c699e0f91ac7a200a0136783543",
        ),
        (
            {"max-keys": "2", "prefix": "J"},
            "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7",
        ),
    ],
)
def test_assina_como_nos_exemplos_da_documentacao(
    consulta: dict[str, str], assinatura: str
) -> None:
    """Exemplos publicados pela AWS ("Signature Calculations for the Authorization Header")."""
    c = remoto.assinar(
        "GET",
        "https://examplebucket.s3.amazonaws.com/",
        consulta,
        remoto.VAZIO,
        chave_id="AKIAIOSFODNN7EXAMPLE",
        segredo="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        regiao="us-east-1",
        agora=datetime(2013, 5, 24, tzinfo=UTC),
    )
    assert c["authorization"].endswith(f"Signature={assinatura}")


# --- Ida e volta ----------------------------------------------------------------------------


def test_envia_testa_e_restaura_num_servidor_novo(
    s: Settings, balde: Balde, tmp_path: Path
) -> None:
    r = remoto.enviar(s)
    assert len(balde.nomes("datalake-")) == 1 and len(balde.nomes("frio-")) == 1
    assert r["enviados"][1]["capturas"] == 1
    tudo = b"".join(balde.objetos.values())
    assert b"SQLite" not in tudo and b"captura antiga" not in tudo and b"VERSAO" not in tudo
    teste = remoto.testar(s)
    assert teste["nome"] == r["enviados"][0]["nome"] and teste["revisao"] == ULTIMA

    novo = s.model_copy(
        update={
            "data_dir": tmp_path / "novo",
            "database_url": f"sqlite+aiosqlite:///{tmp_path}/novo/d.db",
            "arquivo_frio": tmp_path / "novo/frio",
        }
    )
    volta = remoto.restaurar(novo)
    assert volta["capturas_frias"] == 1 and _marca(novo) == "primeiro"
    assert (novo.pacote_local / "scripts/meu.py").read_text() == "VERSAO = 1\n"
    assert (tmp_path / f"novo/frio/aa/{'a' * 64}.zlib").read_bytes() == b"captura antiga"
    remoto.enviar(novo)  # o que voltou já está lá: não vai de novo
    assert len(balde.nomes("frio-")) == 1
    assert not [p for p in novo.backup_dir.iterdir() if p.is_dir()]  # nada provisório sobra


PARADA, OUTRA = '{"brutos": [], "ficha": 1}', '{"brutos": [], "ficha": 2}'


def test_a_base_auxiliar_vai_e_volta(s: Settings, balde: Balde, tmp_path: Path) -> None:
    """Só o que mudou desde o último envio vai; no servidor novo, as partes se juntam (D-305)."""
    vazios = dict.fromkeys(("publicacoes", "andamentos", "arquivos"), "")
    um, dois = "0800001-10.2024.8.20.0001", "0800002-10.2024.8.20.0001"
    with closing(Auxiliar(s.arquivo_auxiliar)) as aux:
        aux.guardar({um: PARADA}, {um: vazios})
    remoto.enviar(s)
    assert len(balde.nomes("auxiliar-")) == 1
    threading.Event().wait(1.1)  # o nome do pacote vai até o segundo, e aqui o sleep é de mentira
    remoto.enviar(s)
    assert b"brutos" not in b"".join(balde.objetos.values())
    antes = len(balde.nomes("auxiliar-"))
    with closing(Auxiliar(s.arquivo_auxiliar)) as aux:
        aux.guardar({dois: OUTRA}, {dois: vazios})
    threading.Event().wait(1.1)
    remoto.enviar(s)
    assert len(balde.nomes("auxiliar-")) == antes + 1
    assert remoto.testar(s)["revisao"] == ULTIMA

    novo = s.model_copy(
        update={
            "data_dir": tmp_path / "novo",
            "database_url": f"sqlite+aiosqlite:///{tmp_path}/novo/d.db",
            "arquivo_frio": tmp_path / "novo/frio",
        }
    )
    assert remoto.restaurar(novo)["processos_antigos"] == 2
    with closing(Auxiliar(novo.arquivo_auxiliar)) as aux:
        assert (aux.texto(um), aux.texto(dois)) == (PARADA, OUTRA)
    quantos = len(balde.nomes("auxiliar-"))
    remoto.enviar(novo)  # o que voltou já está lá
    assert len(balde.nomes("auxiliar-")) == quantos


def test_restaurar_guarda_o_que_havia(s: Settings, balde: Balde) -> None:
    remoto.enviar(s)
    _marcar(s, "depois")
    (s.pacote_local / "scripts" / "meu.py").write_text("VERSAO = 2\n")
    remoto.restaurar(s)
    assert _marca(s) == "primeiro"
    [antes] = s.pacote_local.parent.glob("pacote-local.antes-*")
    assert (antes / "scripts/meu.py").read_text() == "VERSAO = 2\n"
    assert s.arquivo_banco is not None
    assert len([*s.arquivo_banco.parent.glob(f"{s.arquivo_banco.name}.antes-*")]) == 1


def test_restaurar_nao_esquece_a_captura_que_ainda_nao_foi(s: Settings, balde: Balde) -> None:
    remoto.enviar(s)
    remoto._anotar(s, frio_ate=time.time() - 60)
    ha_pouco = time.time() - 30
    os.utime(_frio(s, "e" * 64, b"depois do envio"), (ha_pouco, ha_pouco))
    remoto.restaurar(s)
    assert remoto.enviar(s)["enviados"][1]["capturas"] == 1


def test_disco_cheio_nao_atrapalha_o_banco(
    s: Settings, balde: Balde, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import namedtuple

    uso = namedtuple("uso", "total used free")
    monkeypatch.setattr(remoto.shutil, "disk_usage", lambda _: uso(10, 9, 1))
    with pytest.raises(remoto.RemotoInvalido, match="pouco espaço"):
        remoto.rotina(s)
    assert not balde.pedidos and _aviso(s)


def test_erro_sem_mensagem_tambem_conta(
    s: Settings, balde: Balde, monkeypatch: pytest.MonkeyPatch
) -> None:
    def falhar(*_: Any, **__: Any) -> None:
        raise MemoryError

    monkeypatch.setattr(remoto, "enviar", falhar)
    with pytest.raises(MemoryError):
        remoto.rotina(s)
    assert _aviso(s)


def test_o_arquivo_frio_vai_so_uma_vez(
    s: Settings, balde: Balde, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remoto, "FRIO_POR_PACOTE", 10)
    _frio(s, "b" * 64, b"outra captura")
    assert [e.get("capturas") for e in remoto.enviar(s)["enviados"]] == [None, 1, 1]
    monkeypatch.setattr(remoto, "FRIO_POR_PACOTE", 10**9)
    _frio(s, "c" * 64, b"nova")
    # "b" acabou de ser gravado e vai de novo, por folga; "a", antigo, não.
    assert remoto.enviar(s)["enviados"][1]["capturas"] == 2
    s.backup_remoto_frio = False
    assert len(remoto.enviar(s)["enviados"]) == 1


def test_guarda_os_dias_e_um_por_mes() -> None:
    nomes = [f"datalake-2026{m:02}{d:02}-030000.cif" for m in range(1, 13) for d in range(1, 29)]
    nomes += ["datalake-20261228-040000.cif", "frio-20260101-030000-000.cif"]
    pacotes = [{"nome": n, "tipo": n.split("-")[0]} for n in sorted(nomes, reverse=True)]
    ficam = {p["nome"] for p in pacotes} - set(remoto._excedentes(pacotes, 3))
    assert ficam == {
        "frio-20260101-030000-000.cif",
        *(f"datalake-2026{m:02}28-030000.cif" for m in range(1, 12)),
        *(f"datalake-202612{d}.cif" for d in ("26-030000", "27-030000", "28-040000")),
    }


# --- Rotina, avisos e segredo ---------------------------------------------------------------


def test_rotina_envia_por_dia_e_testa_por_semana(
    s: Settings, balde: Balde, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = remoto.rotina(s)
    assert r is not None and {"envio", "teste"} == set(r)
    assert remoto.rotina(s) is None
    agora = time.time()
    monkeypatch.setattr(remoto.time, "time", lambda: agora + 86_400)
    r = remoto.rotina(s)
    assert r is not None and set(r) == {"envio"}
    monkeypatch.setattr(remoto.time, "time", lambda: agora + 8 * 86_400)
    r = remoto.rotina(s)
    assert r is not None and set(r) == {"envio", "teste"}


def _aviso(s: Settings) -> bool:
    infra = telemetria._infra(s)
    assert SEGREDO not in str(infra) and SENHA not in str(infra) and "conta" not in str(infra)
    fora = infra["backup"]["remoto"]
    return bool(fora["falhou"])


def test_falha_aparece_e_some_quando_volta(s: Settings, balde: Balde) -> None:
    balde.falhas = [403]
    with pytest.raises(remoto.RemotoInvalido, match="403 Falhou: confira as chaves"):
        remoto.rotina(s)
    assert len(balde.pedidos) == 1  # chave errada não melhora insistindo
    assert _aviso(s)
    balde.falhas = [500, 429]  # passageiro: insiste sozinho
    assert remoto.rotina(s) and not _aviso(s)
    # Falhou só no arquivo frio: o banco do dia não vai outra vez.
    os.utime(_frio(s, "d" * 64, b"x"))
    remoto._anotar(s, erro_envio="x")
    remoto.rotina(s)
    assert len(balde.nomes("datalake-")) == 1 and not _aviso(s)


def test_teste_que_falha_avisa_e_nao_baixa_de_hora_em_hora(s: Settings, balde: Balde) -> None:
    remoto.enviar(s)
    [nome] = [n for n in balde.objetos if "/datalake-" in n]
    balde.objetos[nome] = balde.objetos[nome][:-1]
    with pytest.raises(remoto.RemotoInvalido):
        remoto.rotina(s)
    assert _aviso(s)
    assert remoto.rotina(s) is None and _aviso(s)


def test_nao_ligado_nao_acessa_a_rede(settings: Settings, balde: Balde) -> None:
    assert remoto.rotina(settings) is None and not balde.pedidos
    assert remoto.situacao(settings) == {"ativo": False}
    assert "sem_backup_remoto" in {a.codigo for a in verificar_config(settings)}


@pytest.mark.parametrize(
    ("campo", "valor", "motivo"),
    [
        ("backup_senha", None, "falta DATALAKE_BACKUP_SENHA"),
        ("backup_senha", SecretStr("curta"), "16 caracteres"),
        ("backup_s3_bucket", "", "falta DATALAKE_BACKUP_S3_BUCKET"),
        ("backup_s3_endpoint", "http://conta.r2.cloudflarestorage.com", "https://"),
        ("backup_s3_endpoint", "https://conta.r2.cloudflarestorage.com/meu-balde", "sem o nome"),
    ],
)
def test_configuracao_pela_metade_e_dita(
    s: Settings, balde: Balde, campo: str, valor: Any, motivo: str
) -> None:
    setattr(s, campo, valor)
    [aviso] = [a for a in verificar_config(s) if a.codigo == "backup_remoto"]
    assert aviso.nivel == "erro" and motivo in aviso.mensagem
    assert _aviso(s)
    with pytest.raises(remoto.RemotoInvalido, match=re.escape(motivo)):
        remoto.enviar(s)


def test_segredo_nao_aparece_na_configuracao_impressa(s: Settings) -> None:
    assert SEGREDO not in repr(s) and SENHA not in repr(s)


def test_pela_linha_de_comando(
    s: Settings,
    balde: Balde,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "get_settings", lambda: s)
    assert cli.main(["backup-remoto", "testar"]) == 1
    assert "nenhum pacote" in capsys.readouterr().err
    for acao in ("enviar", "listar", "testar"):
        assert cli.main(["backup-remoto", acao]) == 0
    assert "datalake-" in capsys.readouterr().out
    _marcar(s, "depois")
    [nome] = balde.nomes("datalake-")
    # Sem terminal para perguntar, só com --sim (D-255).
    assert cli.main(["backup-remoto", "restaurar", nome]) == 2 and _marca(s) == "depois"
    assert cli.main(["backup-remoto", "restaurar", nome, "--sim"]) == 0
    assert _marca(s) == "primeiro"
    s.backup_senha = SecretStr("não é esta a senha")
    assert cli.main(["backup-remoto", "testar"]) == 1
    assert "senha errada" in capsys.readouterr().err


def test_usa_o_backup_do_dia(s: Settings, balde: Balde) -> None:
    feito = backup.fazer(s)
    remoto.enviar(s)
    assert [str(p) for p in backup.listar(s)] == [feito["arquivo"]]
