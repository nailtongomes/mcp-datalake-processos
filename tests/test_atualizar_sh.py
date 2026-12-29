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
  "image inspect "*) echo sha256:nova00000000 ;;
  *" backup --motivo "*) echo /data/backups/x-atualizacao.db.gz ;;
  *"migrate --andamento") [ "$(no_ar)" = nova ] && gastar anda && echo "mudando a cópia" ;;
  *"migrate --conferir") ler banco em-dia; exit "$(ler cabe 0)" ;;
  "tag sha256:velha0000000 datalake:anterior") echo nova >"$aqui/etiqueta" ;;
  "tag datalake:anterior "*) echo velha >"$aqui/etiqueta" ;;
  *" up -d "*) ler etiqueta velha >"$aqui/no_ar.x"; mv "$aqui/no_ar.x" "$aqui/no_ar" ;;
  *"datalake smoke") [ "$(no_ar)" = velha ] || exit "$(ler smoke 0)" ;;
esac
"""
CURL = r"""#!/usr/bin/env bash
aqui=$(dirname "$0")
[ "$(cat "$aqui/no_ar")" = velha ] && exit 0
[ -f "$aqui/nunca" ] && exit 22
n=$(cat "$aqui/anda" 2>/dev/null || echo 0)
[ "$n" -le 0 ]
"""


@dataclass
class Vps:
    pasta: Path
    voltas: int = 0
    registro: list[str] = field(default_factory=list)

    def rodar(self, **estado: object) -> subprocess.CompletedProcess[str]:
        bin_ = self.pasta / "bin"
        for nome, valor in estado.items():
            (bin_ / nome).write_text(f"{valor}\n")
        env = os.environ | {"PATH": f"{bin_}:{os.environ['PATH']}"}
        p = subprocess.run(
            ["bash", str(self.pasta / "deploy" / "atualizar.sh")],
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
    script = (RAIZ / "deploy" / "atualizar.sh").read_text(encoding="utf-8")
    trava = tmp_path / "trava"  # a do servidor é uma só por máquina: os testes rodam em paralelo
    (tmp_path / "deploy" / "atualizar.sh").write_text(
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


def test_banco_mudado_e_smoke_ruim_restaura(vps: Vps) -> None:
    p = vps.rodar(banco="em-dia", smoke=1)
    assert p.returncode == 0 and "smoke falhou" in p.stdout, p.stdout + p.stderr
    assert vps.fez("restaurar --sim /data/backups/x-atualizacao.db.gz")
