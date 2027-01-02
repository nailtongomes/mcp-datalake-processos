"""O ``deploy/atualizar.sh`` com um Docker de mentira: o que ele decide em cada situação (D-295)."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from .conftest import RAIZ

# Cada chamada fica no registro. ``pronta`` e ``anda`` contam quantas voltas faltam.
DOCKER = r"""#!/usr/bin/env bash
aqui=$(dirname "$0")
echo "$*" >>"$aqui/registro"
ler() { cat "$aqui/$1" 2>/dev/null || echo "$2"; }
gastar() { local n; n=$(ler "$1" 0); echo $((n - 1)) >"$aqui/$1"; [ "$n" -gt 0 ]; }
no_ar() { ler no_ar velha; }
case "$*" in
  *" ps -q "*|*" ps -aq "*) echo conteiner ;;
  "inspect -f {{.Image}} "*) echo sha256:velha0000000 ;;
  "inspect -f {{.RestartCount}} "*) ler reinicios 0 ;;
  "image inspect "*":0.54.0") echo sha256:antiga000000 ;;
  "image inspect "*) echo sha256:nova00000000 ;;
  "pull -q "*) exit "$(ler sem_imagem 0)" ;;
  *" voltar "*"--conferir") exit "$(ler cabe 0)" ;;
  *" voltar "*"--sim") exit "$(ler volta 0)" ;;
  "tag sha256:antiga000000 "*) echo antiga >"$aqui/etiqueta" ;;
  *" backup --motivo "*) echo /data/backups/x-atualizacao.db.gz ;;
  *" datalake ensaiar") echo "Não atualize ainda."; exit "$(ler ensaio 0)" ;;
  *"migrate --andamento") [ "$(no_ar)" = nova ] && gastar anda && echo "mudando a cópia" ;;
  *"migrate --conferir") ler banco em-dia; exit "$(ler cabe 0)" ;;
  "tag sha256:velha0000000 datalake:anterior") echo nova >"$aqui/etiqueta" ;;
  "tag datalake:anterior "*|"tag sha256:velha0000000 ghcr"*) echo velha >"$aqui/etiqueta" ;;
  *" up -d "*) ler etiqueta velha >"$aqui/no_ar.x"; mv "$aqui/no_ar.x" "$aqui/no_ar" ;;
  *"datalake smoke") [ "$(no_ar)" = velha ] || exit "$(ler smoke 0)" ;;
esac
"""
CURL = r"""#!/usr/bin/env bash
aqui=$(dirname "$0")
[ "$(cat "$aqui/no_ar")" = velha ] && exit 0
[ -f "$aqui/antiga_nao_sobe" ] && [ "$(cat "$aqui/no_ar")" = antiga ] && exit 22
if [ "$(cat "$aqui/no_ar")" = antiga ]; then
  n=$(cat "$aqui/refazendo" 2>/dev/null || echo 0)
  echo $((n - 1)) >"$aqui/refazendo"
  [ "$n" -le 0 ]
  exit
fi
[ -f "$aqui/nunca" ] && exit 22
n=$(cat "$aqui/anda" 2>/dev/null || echo 0)
[ "$n" -le 0 ]
"""


Terminou = subprocess.CompletedProcess[str]


@dataclass
class Vps:
    pasta: Path
    voltas: int = 0
    registro: list[str] = field(default_factory=list)

    def rodar(self, *args: str, roteiro: str = "atualizar.sh", **estado: object) -> Terminou:
        bin_ = self.pasta / "bin"
        for nome, valor in estado.items():
            (bin_ / nome).write_text(f"{valor}\n")
        env = os.environ | {"PATH": f"{bin_}:{os.environ['PATH']}"}
        p = subprocess.run(
            ["bash", str(self.pasta / "deploy" / roteiro), *args],
            stdin=subprocess.DEVNULL,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.registro = (bin_ / "registro").read_text().splitlines()
        esperas = bin_ / "esperas"
        self.voltas = len(esperas.read_text().splitlines()) if esperas.exists() else 0
        return p

    def fez(self, trecho: str) -> bool:
        return any(trecho in linha for linha in self.registro)


@pytest.fixture
def vps(tmp_path: Path) -> Vps:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "bin").mkdir()
    trava = tmp_path / "trava"  # a do servidor é uma só por máquina: os testes rodam em paralelo
    for nome in ("atualizar.sh", "voltar.sh", "comum.sh"):
        script = (RAIZ / "deploy" / nome).read_text(encoding="utf-8")
        (tmp_path / "deploy" / nome).write_text(
            script.replace("/tmp/datalake-atualizar.lock", str(trava))
        )
    esperar = f'#!/usr/bin/env bash\necho 5 >>"{tmp_path}/bin/esperas"\n'
    for nome, codigo in (("docker", DOCKER), ("curl", CURL), ("sleep", esperar)):
        arquivo = tmp_path / "bin" / nome
        arquivo.write_text(codigo)
        arquivo.chmod(0o755)
    return Vps(tmp_path)


def test_espera_enquanto_a_mudanca_anda(vps: Vps) -> None:
    """Antes ele desistia em 3 minutos (36 voltas), no meio de uma mudança que ia bem."""
    p = vps.rodar(banco="muda", anda=100)
    assert p.returncode == 0 and "versão nova pronta" in p.stdout, p.stdout + p.stderr
    assert vps.voltas == 100 and not vps.fez("restaurar") and not vps.fez("stop")
    assert p.stdout.count("banco: mudando a cópia") == 1, "diz a etapa uma vez só"


def test_sem_espaco_nao_troca_nada(vps: Vps) -> None:
    p = vps.rodar(banco="muda", cabe=3)
    assert p.returncode == 1 and "nada foi trocado" in p.stdout
    assert not vps.fez("up -d") and not vps.fez("stop")
    assert vps.fez("tag sha256:velha0000000 ghcr.io/"), "um up à mão não sobe a nova sem querer"
    assert not (vps.pasta / "deploy" / ".imagem-recusada").exists()


def test_ensaio_ruim_nao_troca_nada(vps: Vps) -> None:
    for saida in (1, 2):  # perdeu dado, ou não coube
        p = vps.rodar("--ensaiar", ensaio=saida)
        assert p.returncode == 1 and "nada foi trocado" in p.stdout, p.stdout + p.stderr
        assert not vps.fez("up -d") and not vps.fez("stop")
        assert vps.fez("tag sha256:velha0000000 ghcr.io/")
        assert not (vps.pasta / "deploy" / ".imagem-recusada").exists()


def test_ensaio_bom_troca(vps: Vps) -> None:
    p = vps.rodar("--ensaiar", ensaio=0)
    assert p.returncode == 0 and "versão nova pronta" in p.stdout, p.stdout + p.stderr
    ordem = [
        next(i for i, x in enumerate(vps.registro) if y in x)
        for y in ("backup --m", "ensaiar", "up -d")
    ]
    assert ordem == sorted(ordem), "o ensaio usa a cópia que acabou de sair, antes da troca"


def test_sem_pedir_nao_ensaia_e_opcao_errada_para(vps: Vps) -> None:
    assert vps.rodar().returncode == 0 and not vps.fez("ensaiar")
    p = vps.rodar("--ensaia")
    assert p.returncode == 2 and "--ensaiar" in p.stderr


def test_recusada_volta_so_a_imagem(vps: Vps) -> None:
    """O banco não mudou: restaurar o backup perderia o que chegou depois dele."""
    p = vps.rodar(banco="muda", nunca=1)
    assert p.returncode == 0 and "o banco não foi tocado" in p.stdout, p.stdout + p.stderr
    assert vps.voltas == 36 and vps.fez("stop") and not vps.fez("restaurar")
    recusada = vps.pasta / "deploy" / ".imagem-recusada"
    assert recusada.read_text().strip() == "sha256:nova00000000"


def test_quem_cai_ao_subir_volta_logo(vps: Vps) -> None:
    p = vps.rodar(banco="muda", nunca=1, reinicios=5)
    assert p.returncode == 0 and "caiu cinco vezes" in p.stdout and vps.voltas == 0


def test_banco_mudado_e_smoke_ruim_volta_sem_perder(vps: Vps) -> None:
    p = vps.rodar(banco="em-dia", smoke=1)
    assert p.returncode == 0 and "smoke falhou" in p.stdout, p.stdout + p.stderr
    assert "sem perder o que chegou" in p.stdout and not vps.fez("restaurar")
    desfez = next(i for i, x in enumerate(vps.registro) if "voltar --sim" in x)
    trocou = next(i for i, x in enumerate(vps.registro) if x.startswith("tag datalake:anterior"))
    assert desfez < trocou, "só a imagem nova sabe desfazer o que fez"


def test_so_restaura_o_backup_se_nao_der_para_desfazer(vps: Vps) -> None:
    p = vps.rodar(banco="em-dia", smoke=1, volta=3)
    assert p.returncode == 0 and "restaurando o backup" in p.stdout, p.stdout + p.stderr
    assert vps.fez("restaurar --sim /data/backups/x-atualizacao.db.gz")


# --- voltar.sh (D-297) --------------------------------------------------------------------------


def _voltar(vps: Vps, *args: str, **estado: object) -> Terminou:
    return vps.rodar(*args, roteiro="voltar.sh", **estado)


def test_volta_dias_depois(vps: Vps) -> None:
    p = _voltar(vps, "0.54.0", "--sim")
    assert p.returncode == 0 and "no ar com a 0.54.0" in p.stdout, p.stdout + p.stderr
    ordem = [
        next(i for i, x in enumerate(vps.registro) if t in x)
        for t in ("--conferir", " stop ", "voltar 0.54.0 --sim", "tag sha256:antiga", " up -d ")
    ]
    assert ordem == sorted(ordem), vps.registro
    recusada = vps.pasta / "deploy" / ".imagem-recusada"
    assert recusada.read_text().strip() == "sha256:velha0000000", "a que estava no ar"


def test_espera_a_versao_antiga_refazer_as_fichas(vps: Vps) -> None:
    """Até a 0.54.0, a versão refazia todas antes de ficar pronta."""
    p = _voltar(vps, "v0.54.0", "--sim", refazendo=300)
    assert p.returncode == 0 and vps.voltas == 300, p.stdout + p.stderr


@pytest.mark.parametrize(
    ("args", "estado", "dito"),
    [
        ((), {}, "diga para que versão voltar"),
        (("latest",), {}, "diga para que versão voltar"),
        (("0.54.0", "--sim"), {"sem_imagem": 1}, "não achei a imagem"),
        (("0.54.0", "--sim"), {"cabe": 3}, "nada foi trocado: resolva"),
        (("0.54.0",), {}, "nada foi trocado"),  # sem ninguém para digitar VOLTAR
    ],
)
def test_nao_para_o_servico_a_toa(
    vps: Vps, args: tuple[str, ...], estado: dict[str, object], dito: str
) -> None:
    (vps.pasta / "bin" / "registro").touch()
    p = _voltar(vps, *args, **estado)
    assert p.returncode != 0 and dito in p.stdout, p.stdout + p.stderr
    assert not vps.fez(" stop ") and not vps.fez(" up -d ")


@pytest.mark.parametrize("estado", [{"volta": 3}, {"antiga_nao_sobe": 1, "reinicios": 5}])
def test_nao_deu_certo_e_a_de_agora_sobe_de_novo(vps: Vps, estado: dict[str, object]) -> None:
    p = _voltar(vps, "0.54.0", "--sim", **estado)
    assert p.returncode == 1 and vps.fez(" up -d "), p.stdout + p.stderr
    assert (vps.pasta / "bin" / "no_ar").read_text().strip() == "velha"
    assert not (vps.pasta / "deploy" / ".imagem-recusada").exists()
