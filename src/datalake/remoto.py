"""Cópia do backup fora da VPS, cifrada e testada (D-138).

Vai para um armazenamento compatível com S3 (Cloudflare R2, Backblaze B2, MinIO). O que sai
daqui já sai cifrado com a senha de quem opera: nem o provedor lê. Dois tipos de pacote:

- ``datalake-<data>.cif``: o banco conferido e os scripts aprovados na produção, inteiros;
- ``frio-<data>.cif``: as capturas que foram para o arquivo frio (D-68) desde o envio anterior.

Uma vez por semana o pacote mais novo é baixado, decifrado e aberto: backup que nunca voltou não
é backup. Só acessa a rede se estiver configurado, e só o endereço configurado.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import html
import io
import json
import logging
import os
import re
import shutil
import struct
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import IO, Any
from urllib.parse import quote, urlsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import __version__, backup
from .auxiliar import Auxiliar, conferir_arquivo
from .config import Settings

log = logging.getLogger(__name__)

DIA = 86_400
ENVIAR_A_CADA = 20 * 3_600
TESTAR_A_CADA = 7 * DIA
MESES = 12
SENHA_MINIMA = 16
BLOCO = 1024 * 1024
FRIO_POR_PACOTE = 1024**3  # um objeto aceita até 5 GB num envio só
TENTATIVAS = 4
MARCA = b"DLCIF1\n"
NOME = re.compile(r"(datalake|frio|auxiliar)-(\d{8})-(\d{6})(?:-\d+)?\.cif")
VAZIO = hashlib.sha256(b"").hexdigest()


class RemotoInvalido(RuntimeError):
    pass


# --- Cifra ----------------------------------------------------------------------------------
#
# AES-256-GCM em blocos, com o número do bloco e a marca de último dentro da autenticação:
# trocar, repetir ou cortar um pedaço do arquivo é percebido. Chave por scrypt, sal no cabeçalho.


@lru_cache(maxsize=8)
def _chave(senha: str, sal: bytes) -> AESGCM:
    return AESGCM(Scrypt(salt=sal, length=32, n=2**15, r=8, p=1).derive(senha.encode()))


def _nonce(prefixo: bytes, n: int) -> bytes:
    return prefixo + struct.pack(">I", n)


class Cifrador(io.RawIOBase):
    """Arquivo só de escrita: o que entra sai cifrado em ``destino``."""

    def __init__(
        self, destino: IO[bytes], senha: str, a_cada_bloco: Callable[[], Any] = lambda: None
    ) -> None:
        self.a_cada_bloco = a_cada_bloco
        self.destino, self.resumo, self.bytes = destino, hashlib.sha256(), 0
        sal, self.prefixo = os.urandom(16), os.urandom(8)
        self.cabeca = MARCA + sal + self.prefixo
        self.chave, self.n, self.resto = _chave(senha, sal), 0, bytearray()
        self._por(self.cabeca)

    def _por(self, dados: bytes) -> None:
        self.destino.write(dados)
        self.resumo.update(dados)
        self.bytes += len(dados)

    def _bloco(self, dados: bytes, ultimo: bool) -> None:
        extra = self.cabeca + bytes([ultimo])
        cifrado = self.chave.encrypt(_nonce(self.prefixo, self.n), dados, extra)
        self._por(struct.pack(">I?", len(cifrado), ultimo) + cifrado)
        self.n += 1
        self.a_cada_bloco()

    def writable(self) -> bool:
        return True

    def write(self, dados: Any) -> int:
        self.resto += dados
        while len(self.resto) > BLOCO:
            self._bloco(bytes(self.resto[:BLOCO]), False)
            del self.resto[:BLOCO]
        return len(dados)

    def fechar(self) -> None:
        self._bloco(bytes(self.resto), True)
        self.resto.clear()


class Decifrador(io.RawIOBase):
    """Arquivo só de leitura: o contrário do ``Cifrador``."""

    def __init__(self, origem: IO[bytes], senha: str) -> None:
        self.origem = origem
        self.cabeca = origem.read(len(MARCA) + 24)
        if not self.cabeca.startswith(MARCA) or len(self.cabeca) != len(MARCA) + 24:
            raise RemotoInvalido("não é um pacote de backup do Datalake")
        sal, self.prefixo = self.cabeca[len(MARCA) : -8], self.cabeca[-8:]
        self.chave, self.n, self.fim, self.resto = _chave(senha, sal), 0, False, b""

    def readable(self) -> bool:
        return True

    def _proximo(self) -> None:
        medida = self.origem.read(5)
        if len(medida) != 5:
            raise RemotoInvalido("pacote cortado: baixe de novo ou use um anterior")
        tamanho, ultimo = struct.unpack(">I?", medida)
        if tamanho > BLOCO + 16:
            raise RemotoInvalido("pacote corrompido")
        try:
            self.resto = self.chave.decrypt(
                _nonce(self.prefixo, self.n),
                self.origem.read(tamanho),
                self.cabeca + bytes([ultimo]),
            )
        except InvalidTag as exc:
            motivo = "senha errada" if self.n == 0 else "pacote corrompido"
            raise RemotoInvalido(f"não consegui decifrar: {motivo}") from exc
        self.n, self.fim = self.n + 1, ultimo

    def readinto(self, destino: Any) -> int:
        while not self.resto and not self.fim:
            self._proximo()
        n = min(len(destino), len(self.resto))
        destino[:n], self.resto = self.resto[:n], self.resto[n:]
        return n


# --- Armazenamento (S3) ---------------------------------------------------------------------


def _hmac(chave: bytes, texto: str) -> bytes:
    return hmac.new(chave, texto.encode(), hashlib.sha256).digest()


def assinar(
    metodo: str,
    url: str,
    consulta: dict[str, str],
    resumo: str,
    *,
    chave_id: str,
    segredo: str,
    regiao: str,
    agora: datetime,
) -> dict[str, str]:
    """Cabeçalhos da assinatura AWS v4, a que R2, B2 e MinIO aceitam."""
    partes = urlsplit(url)
    data, instante = agora.strftime("%Y%m%d"), agora.strftime("%Y%m%dT%H%M%SZ")
    cabecalhos = {"host": partes.netloc, "x-amz-content-sha256": resumo, "x-amz-date": instante}
    nomes = ";".join(sorted(cabecalhos))
    canonico = "\n".join(
        [
            metodo,
            partes.path or "/",
            _consulta(consulta),
            *(f"{k}:{cabecalhos[k]}" for k in sorted(cabecalhos)),
            "",
            nomes,
            resumo,
        ]
    )
    escopo = f"{data}/{regiao}/s3/aws4_request"
    texto = "\n".join(
        ["AWS4-HMAC-SHA256", instante, escopo, hashlib.sha256(canonico.encode()).hexdigest()]
    )
    chave = f"AWS4{segredo}".encode()
    for parte in (data, regiao, "s3", "aws4_request"):
        chave = _hmac(chave, parte)
    credencial = f"Credential={chave_id}/{escopo}"
    assinatura = _hmac(chave, texto).hex()
    cabecalhos["authorization"] = (
        f"AWS4-HMAC-SHA256 {credencial}, SignedHeaders={nomes}, Signature={assinatura}"
    )
    return cabecalhos


def _consulta(consulta: dict[str, str]) -> str:
    return "&".join(f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(consulta.items()))


PASTA = "datalake"


class Deposito:
    def __init__(self, s: Settings, http: httpx.Client | None = None) -> None:
        if motivo := problema(s):
            raise RemotoInvalido(motivo)
        assert s.backup_s3_endpoint and s.backup_s3_bucket and s.backup_s3_chave_id
        assert s.backup_s3_chave_secreta
        self.base = f"{s.backup_s3_endpoint.rstrip('/')}/{quote(s.backup_s3_bucket)}"
        self.credencial = {
            "chave_id": s.backup_s3_chave_id,
            "segredo": s.backup_s3_chave_secreta.get_secret_value(),
            "regiao": s.backup_s3_regiao,
        }
        self.http = http or httpx.Client(timeout=httpx.Timeout(300, connect=20))

    def _chamar(
        self,
        metodo: str,
        nome: str = "",
        consulta: dict[str, str] | None = None,
        arquivo: Path | None = None,
        resumo: str = VAZIO,
        receber: Path | None = None,
    ) -> str:
        url = self.base + (f"/{quote(PASTA)}/{quote(nome)}" if nome else "")
        consulta = consulta or {}
        completa = f"{url}?{_consulta(consulta)}" if consulta else url
        motivo = ""
        for tentativa in range(1, TENTATIVAS + 1):
            cabecalhos = assinar(
                metodo, url, consulta, resumo, agora=datetime.now(UTC), **self.credencial
            )
            corpo = arquivo.open("rb") if arquivo else None
            try:
                with self.http.stream(metodo, completa, headers=cabecalhos, content=corpo) as r:
                    if r.is_success:
                        if receber is None:
                            return r.read().decode("utf-8", "replace")
                        with receber.open("wb") as f:
                            for pedaco in r.iter_bytes(BLOCO):
                                f.write(pedaco)
                        return ""
                    texto = r.read().decode("utf-8", "replace")
                    codigo = re.search(r"<Code>([^<]{1,80})</Code>", texto)
                    motivo = f"{r.status_code} {codigo[1] if codigo else ''}".strip()
                    if r.status_code != 429 and r.status_code < 500:
                        break
            except httpx.TransportError as exc:
                motivo = type(exc).__name__
            finally:
                if corpo:
                    corpo.close()
            if tentativa < TENTATIVAS:
                time.sleep(2**tentativa)
        dica = {
            "403": ": confira as chaves e se elas podem ler e gravar no bucket",
            "404": ": confira o nome do bucket e o endereço",
        }.get(motivo[:3], "")
        raise RemotoInvalido(f"o armazenamento respondeu {motivo}{dica}")

    def enviar(self, nome: str, arquivo: Path, resumo: str) -> None:
        self._chamar("PUT", nome, arquivo=arquivo, resumo=resumo)

    def baixar(self, nome: str, destino: Path) -> None:
        self._chamar("GET", nome, receber=destino)

    def apagar(self, nome: str) -> None:
        self._chamar("DELETE", nome)

    def listar(self) -> list[dict[str, Any]]:
        """Os pacotes, do mais novo para o mais velho. O que não for nosso não aparece."""
        saida, continua = [], ""
        while True:
            consulta = {"list-type": "2", "prefix": f"{PASTA}/"}
            if continua:
                consulta["continuation-token"] = continua
            xml = self._chamar("GET", consulta=consulta)
            for item in re.findall(r"<Contents>(.*?)</Contents>", xml, re.S):
                chave = re.search(r"<Key>([^<]*)</Key>", item)
                nome = html.unescape(chave[1]).rpartition("/")[2] if chave else ""
                if m := NOME.fullmatch(nome):
                    tamanho = re.search(r"<Size>(\d+)</Size>", item)
                    quando = datetime.strptime(m[2] + m[3], "%Y%m%d%H%M%S").replace(tzinfo=UTC)
                    saida.append(
                        {
                            "nome": nome,
                            "tipo": m[1],
                            "criado_em": quando.timestamp(),
                            "bytes": int(tamanho[1]) if tamanho else 0,
                        }
                    )
            proximo = re.search(r"<NextContinuationToken>([^<]+)<", xml)
            if not proximo:
                break
            continua = html.unescape(proximo[1])
        return sorted(saida, key=lambda p: str(p["nome"]), reverse=True)


# --- Configuração e situação ----------------------------------------------------------------


def _campos(s: Settings) -> dict[str, Any]:
    return {
        "DATALAKE_BACKUP_S3_ENDPOINT": s.backup_s3_endpoint,
        "DATALAKE_BACKUP_S3_BUCKET": s.backup_s3_bucket,
        "DATALAKE_BACKUP_S3_CHAVE_ID": s.backup_s3_chave_id,
        "DATALAKE_BACKUP_S3_CHAVE_SECRETA": s.backup_s3_chave_secreta,
        "DATALAKE_BACKUP_SENHA": s.backup_senha,
    }


def ligado(s: Settings) -> bool:
    """Alguém começou a configurar. Configuração pela metade conta: o erro precisa aparecer."""
    return any(_campos(s).values())


def problema(s: Settings) -> str | None:
    """O que impede a cópia de sair, ou ``None``."""
    if faltam := [nome for nome, valor in _campos(s).items() if not valor]:
        return f"falta {', '.join(faltam)}"
    assert s.backup_s3_endpoint and s.backup_senha
    partes = urlsplit(s.backup_s3_endpoint)
    local = partes.hostname in ("localhost", "127.0.0.1", "minio")
    if not partes.hostname or (
        partes.scheme != "https" and not (local and partes.scheme == "http")
    ):
        return "DATALAKE_BACKUP_S3_ENDPOINT precisa começar com https://"
    if partes.path.strip("/"):
        return "DATALAKE_BACKUP_S3_ENDPOINT é só o endereço da conta, sem o nome do bucket"
    if len(s.backup_senha.get_secret_value()) < SENHA_MINIMA:
        return f"DATALAKE_BACKUP_SENHA precisa de {SENHA_MINIMA} caracteres ou mais"
    if s.arquivo_banco is None:
        return "backup só para SQLite em arquivo"
    return None


def _registro(s: Settings) -> Path:
    return s.backup_dir / "remoto.json"


def ler_situacao(s: Settings) -> dict[str, Any]:
    try:
        dados = json.loads(_registro(s).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def _anotar(s: Settings, **mudou: Any) -> None:
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    provisorio = _registro(s).with_suffix(".parcial")
    provisorio.write_text(json.dumps({**ler_situacao(s), **mudou}), encoding="utf-8")
    provisorio.replace(_registro(s))


def _ja_enviado(s: Settings) -> dict[str, float]:
    d = ler_situacao(s)
    return {c: float(d[c]) for c in ("frio_ate", "auxiliar_ate") if d.get(c)}


def situacao(s: Settings, agora: float | None = None) -> dict[str, Any]:
    """Para a telemetria, que é pública: idades e sim ou não, sem endereço nem mensagem."""
    if not ligado(s):
        return {"ativo": False}
    agora = agora or time.time()
    d = ler_situacao(s)

    def idade(campo: str) -> int | None:
        return round(agora - d[campo]) if d.get(campo) else None

    return {
        "ativo": True,
        "enviado_ha_seconds": idade("enviado_em"),
        "testado_ha_seconds": idade("testado_em"),
        "falhou": bool(problema(s) or d.get("erro_envio") or d.get("erro_teste")),
    }


# --- Enviar ---------------------------------------------------------------------------------


def _empacotar(
    s: Settings, destino: Path, encher: Callable[[tarfile.TarFile], None]
) -> tuple[str, int]:
    assert s.backup_senha
    with destino.open("wb") as f:
        cifra = Cifrador(f, s.backup_senha.get_secret_value(), backup.AosPoucos(destino))
        with tarfile.open(fileobj=cifra, mode="w|gz", compresslevel=6) as tar:
            encher(tar)
        cifra.fechar()
        f.flush()
        os.fsync(f.fileno())
    return cifra.resumo.hexdigest(), cifra.bytes


def _juntar_texto(tar: tarfile.TarFile, nome: str, texto: str) -> None:
    info = tarfile.TarInfo(nome)
    corpo = texto.encode()
    info.size, info.mtime = len(corpo), int(time.time())
    tar.addfile(info, io.BytesIO(corpo))


def _arquivos_frios(base: Path, desde: float) -> Iterator[tuple[Path, int]]:
    for pasta in sorted(p for p in base.iterdir() if p.is_dir()):
        for arquivo in sorted(pasta.iterdir()):
            if arquivo.suffix != ".tmp" and arquivo.is_file():
                info = arquivo.stat()
                if info.st_mtime > desde:
                    yield arquivo, info.st_size


def _lotes_frios(base: Path, desde: float) -> Iterator[list[Path]]:
    lote: list[Path] = []
    tamanho = 0
    for arquivo, bytes_ in _arquivos_frios(base, desde):
        if lote and tamanho + bytes_ > FRIO_POR_PACOTE:
            yield lote
            lote, tamanho = [], 0
        lote.append(arquivo)
        tamanho += bytes_
    if lote:
        yield lote


def _excedentes(pacotes: list[dict[str, Any]], manter: int) -> list[str]:
    """Ficam o último de cada dia, por ``manter`` dias com cópia, e o de cada mês, por um ano.
    Contar por dia impede que muitos envios num dia só empurrem os anteriores para fora."""
    bancos = [p["nome"] for p in pacotes if p["tipo"] == "datalake"]  # do mais novo ao mais velho
    ficam: set[str] = set()
    for letras, quantos in ((8, max(manter, 1)), (6, MESES)):
        por_periodo: dict[str, str] = {}
        for nome in bancos:
            por_periodo.setdefault(nome.split("-")[1][:letras], nome)
        ficam |= set(list(por_periodo.values())[:quantos])
    return [n for n in bancos if n not in ficam]


def enviar(s: Settings, deposito: Deposito | None = None, so_frio: bool = False) -> dict[str, Any]:
    """Manda o backup local mais novo (faz um, se não houver) e o que entrou no arquivo frio e na
    base auxiliar.
    ``so_frio``: o banco de hoje já foi, falta o resto."""
    inicio = time.time()
    deposito = deposito or Deposito(s)
    ultimo = backup.ultimo(s)
    if ultimo is None or ultimo["idade_seconds"] > ENVIAR_A_CADA:
        backup.fazer(s, "remoto")
    copia = backup.listar(s)[0]
    carimbo = time.strftime("%Y%m%d-%H%M%S", time.gmtime(inicio))
    enviados = []
    # O banco em uso mora no mesmo disco: melhor não enviar do que deixá-lo sem onde gravar.
    if shutil.disk_usage(s.backup_dir).free < 2 * backup.tamanho(copia):
        raise RemotoInvalido("pouco espaço em disco para montar o pacote")
    with (
        tempfile.TemporaryDirectory(dir=s.backup_dir, prefix="enviando-") as pasta,
        backup.aberto(copia, Path(pasta)) as banco,
    ):
        info = backup.verificar(banco)
        provisorio = Path(pasta) / "pacote.cif"

        def encher(tar: tarfile.TarFile) -> None:
            manifesto = {"versao": __version__, "criado_em": inicio, "banco": copia.name, **info}
            _juntar_texto(tar, "manifesto.json", json.dumps(manifesto))
            tar.add(banco, "datalake.db")
            if s.pacote_local.is_dir():
                tar.add(s.pacote_local, "pacote-local")

        if not so_frio:
            resumo, tamanho = _empacotar(s, provisorio, encher)
            nome = f"datalake-{carimbo}.cif"
            deposito.enviar(nome, provisorio, resumo)
            enviados.append({"nome": nome, "bytes": tamanho})
            _anotar(s, enviado_em=time.time(), nome=nome, bytes=tamanho)
        base = s.arquivo_frio
        if s.backup_remoto_frio and base is not None and base.is_dir():
            desde = float(ler_situacao(s).get("frio_ate") or 0)
            for n, lote in enumerate(_lotes_frios(base, desde)):

                def frios(tar: tarfile.TarFile, lote: list[Path] = lote) -> None:
                    for arquivo in lote:
                        tar.add(arquivo, f"frio/{arquivo.parent.name}/{arquivo.name}")

                resumo, tamanho = _empacotar(s, provisorio, frios)
                nome_frio = f"frio-{carimbo}-{n:03}.cif"
                deposito.enviar(nome_frio, provisorio, resumo)
                enviados.append({"nome": nome_frio, "bytes": tamanho, "capturas": len(lote)})
            # Folga: arquivo gravado durante o envio vai de novo, em vez de ficar de fora.
            _anotar(s, frio_ate=inicio - 300)
        with contextlib.closing(Auxiliar(s.arquivo_auxiliar)) as auxiliar:
            desde = float(ler_situacao(s).get("auxiliar_ate") or 0)
            for n, parte in enumerate(auxiliar.exportar(Path(pasta), desde)):

                def antiga(tar: tarfile.TarFile, parte: Path = parte) -> None:
                    tar.add(parte, "auxiliar.db")

                resumo, tamanho = _empacotar(s, provisorio, antiga)
                nome_dela = f"auxiliar-{carimbo}-{n:03}.cif"
                deposito.enviar(nome_dela, provisorio, resumo)
                enviados.append({"nome": nome_dela, "bytes": tamanho})
            _anotar(s, auxiliar_ate=inicio - 300)
    _anotar(s, erro_envio=None)
    apagados = []
    try:
        for velho in _excedentes(deposito.listar(), s.backup_remoto_manter):
            deposito.apagar(velho)
            apagados.append(velho)
    except RemotoInvalido as exc:  # bucket com trava de exclusão: a cópia de hoje já está lá
        log.warning("backup remoto: não apaguei os antigos: %s", exc)
    return {"enviados": enviados, "apagados": apagados, "segundos": round(time.time() - inicio, 1)}


# --- Voltar ---------------------------------------------------------------------------------


def _abrir(s: Settings, pacote: Path, destino: Path) -> None:
    assert s.backup_senha
    with pacote.open("rb") as f:
        claro = io.BufferedReader(Decifrador(f, s.backup_senha.get_secret_value()), BLOCO)
        try:
            with tarfile.open(fileobj=claro, mode="r|gz") as tar:
                tar.extractall(destino, filter="data")
            while claro.read(BLOCO):  # até o último bloco: é ele que prova que não foi cortado
                pass
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise RemotoInvalido(f"pacote corrompido: {type(exc).__name__}") from exc


def _abrir_auxiliar(s: Settings, deposito: Deposito, nome: str, pasta: Path) -> Path:
    deposito.baixar(nome, pasta / "auxiliar.cif")
    _abrir(s, pasta / "auxiliar.cif", pasta / "antigos")
    (pasta / "auxiliar.cif").unlink()
    parte = pasta / "antigos/auxiliar.db"
    conferir_arquivo(parte)
    return parte


def _escolher(deposito: Deposito, nome: str | None) -> dict[str, Any]:
    pacotes = [p for p in deposito.listar() if p["tipo"] == "datalake"]
    if nome:
        pacotes = [p for p in pacotes if p["nome"] == nome]
    if not pacotes:
        raise RemotoInvalido(f"não há {nome or 'nenhum pacote'} no armazenamento")
    return pacotes[0]


def _trazer(s: Settings, deposito: Deposito, pacote: dict[str, Any], pasta: Path) -> dict[str, Any]:
    if shutil.disk_usage(pasta).free < 6 * pacote["bytes"]:  # texto comprime umas cinco vezes
        raise RemotoInvalido("pouco espaço em disco para baixar e abrir o pacote")
    baixado = pasta / "pacote.cif"
    deposito.baixar(pacote["nome"], baixado)
    _abrir(s, baixado, pasta / "aberto")
    baixado.unlink()
    manifesto: dict[str, Any] = json.loads((pasta / "aberto/manifesto.json").read_text("utf-8"))
    achado = backup.verificar(pasta / "aberto/datalake.db")
    if achado["brutos"] != manifesto["brutos"] or achado["revisao"] != manifesto["revisao"]:
        raise RemotoInvalido("o banco do pacote não confere com o que foi enviado")
    return manifesto


def testar(
    s: Settings, nome: str | None = None, deposito: Deposito | None = None
) -> dict[str, Any]:
    """Baixa, decifra e abre um pacote (o mais novo), sem tocar no banco em uso."""
    inicio = time.time()
    deposito = deposito or Deposito(s)
    pacote = _escolher(deposito, nome)
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=s.backup_dir, prefix="testando-") as pasta:
        manifesto = _trazer(s, deposito, pacote, Path(pasta))
        if antigas := [p["nome"] for p in deposito.listar() if p["tipo"] == "auxiliar"]:
            _abrir_auxiliar(s, deposito, antigas[0], Path(pasta))
    _anotar(s, testado_em=time.time(), testado=pacote["nome"], erro_teste=None)
    return {"nome": pacote["nome"], **manifesto, "segundos": round(time.time() - inicio, 1)}


def testar_e_anotar(s: Settings, deposito: Deposito | None = None) -> dict[str, Any]:
    """O teste, com a falha guardada para a telemetria."""
    _anotar(s, teste_tentado_em=time.time())
    try:
        return testar(s, deposito=deposito)
    except Exception as exc:
        _anotar(s, erro_teste=f"{type(exc).__name__}: {exc}"[:300])
        raise


def restaurar(
    s: Settings, nome: str | None = None, deposito: Deposito | None = None
) -> dict[str, Any]:
    """Põe tudo de volta: banco, scripts aprovados e arquivo frio. Só com o serviço parado."""
    deposito = deposito or Deposito(s)
    if s.arquivo_banco is not None:
        backup.parado(s.arquivo_banco)  # antes de baixar e de trocar os scripts
    pacote = _escolher(deposito, nome)
    s.backup_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=s.backup_dir, prefix="restaurando-") as nome_pasta:
        pasta = Path(nome_pasta)
        manifesto = _trazer(s, deposito, pacote, pasta)
        frios, frio_ate = 0, 0.0
        if s.arquivo_frio is not None:  # antes do banco: se faltar rede, nada mudou ainda
            for p in deposito.listar():
                if p["tipo"] != "frio":
                    continue
                frio_ate = max(frio_ate, p["criado_em"])
                deposito.baixar(p["nome"], pasta / "frio.cif")
                _abrir(s, pasta / "frio.cif", pasta / "frios")
                for arquivo in (pasta / "frios/frio").rglob("*"):
                    if arquivo.is_file():
                        destino = s.arquivo_frio / arquivo.parent.name / arquivo.name
                        if not destino.exists():
                            destino.parent.mkdir(parents=True, exist_ok=True)
                            # Pode ser outro disco: só ganha o nome certo depois de inteiro.
                            shutil.move(arquivo, destino.with_suffix(".tmp"))
                            destino.with_suffix(".tmp").replace(destino)
                            frios += 1
                shutil.rmtree(pasta / "frios")
        antigos, auxiliar_ate = 0, 0.0
        with contextlib.closing(Auxiliar(s.arquivo_auxiliar)) as auxiliar:
            for p in deposito.listar():
                if p["tipo"] == "auxiliar":
                    antigos += auxiliar.juntar(_abrir_auxiliar(s, deposito, p["nome"], pasta))
                    auxiliar_ate = max(auxiliar_ate, p["criado_em"])
                    shutil.rmtree(pasta / "antigos")
        if (scripts := pasta / "aberto/pacote-local").is_dir():
            if s.pacote_local.exists():
                s.pacote_local.rename(backup.livre(s.pacote_local, "antes"))
            shutil.move(scripts, s.pacote_local)
        feito = backup.restaurar(s, pasta / "aberto/datalake.db")
    # Servidor novo: tudo o que está aqui veio de lá. No mesmo servidor, pode haver o que não foi.
    ate = {"frio_ate": frio_ate, "auxiliar_ate": auxiliar_ate, **_ja_enviado(s)}
    _anotar(s, erro_envio=None, erro_teste=None, **ate)
    return {
        **feito,
        "restaurado": pacote["nome"],
        "capturas_frias": frios,
        "processos_antigos": antigos,
        "de": manifesto,
    }


# --- Rotina diária --------------------------------------------------------------------------


def rotina(s: Settings, deposito: Deposito | None = None) -> dict[str, Any] | None:
    """Uma vez por dia envia; uma vez por semana testa. ``None``: nada a fazer agora."""
    if not ligado(s):
        return None
    agora = time.time()
    d = ler_situacao(s)
    saida: dict[str, Any] = {}
    etapa = "erro_envio"
    try:
        deposito = deposito or Deposito(s)
        venceu = agora - (d.get("enviado_em") or 0) > ENVIAR_A_CADA
        if venceu or d.get("erro_envio"):
            saida["envio"] = enviar(s, deposito, so_frio=not venceu)
        etapa = "erro_teste"
        esperou = agora - (d.get("teste_tentado_em") or 0) > ENVIAR_A_CADA  # é um download inteiro
        if agora - (d.get("testado_em") or 0) > TESTAR_A_CADA and esperou:
            _anotar(s, teste_tentado_em=agora)
            saida["teste"] = testar(s, deposito=deposito)
    except Exception as exc:
        _anotar(s, **{etapa: f"{type(exc).__name__}: {exc}"[:300]})
        raise
    return saida or None
