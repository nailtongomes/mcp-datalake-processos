"""O processo que ninguém usa vai para a base auxiliar e volta quando faz falta (D-303 a D-305)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from datalake import backup, cli, conhecimento, copia, guardados, telemetria
from datalake.auxiliar import Auxiliar, AuxiliarFora
from datalake.config import DIA, Settings
from datalake.db import current_revision, migrate
from datalake.pipeline import TROPECOS
from datalake.textos import colunas

from .conftest import Cliente, cabecalho
from .test_compactacao import JUSBR, LEITURAS, A, _banco, _ler_tudo
from .test_compartilhamentos import emitir, headers
from .test_consumo_cliente import visao
from .test_descoberta import _capa
from .test_envios import _abrir, _desfazer, _mandar
from .test_esteira import CAPA, CNJ, HTML, _cnj

B = _cnj("0800003", "2024.8.20.0001")
VAZIAS = ("publicacoes", "andamentos", "arquivos")
FICA = ("entidades", "etiquetas", "vinculos", "enderecos", "ligacoes", "anotacoes", "pedidos")
SAI = ("brutos", "limpos", "eventos", "lacunas")


def envelhecer(settings: Settings, dias: float = 200) -> None:
    """Tudo o que há na base passa a ter ``dias`` a mais, e as leituras já eram contadas."""
    for tabela, datas in (
        ("brutos", ("recebido_em", "ultimo_recebimento", "visto_em", "processado_em")),
        ("etiquetas", ("criado_em",)),
        ("anotacoes", ("criado_em",)),
        ("entidades", ("mudou_em", "atualizado_em")),
    ):
        for c in datas:
            _banco(settings, f"UPDATE {tabela} SET {c} = {c} - ?", dias * DIA)
    _banco(settings, "DELETE FROM leituras")
    _banco(
        settings,
        "INSERT OR IGNORE INTO tamanhos (dia, banco, processos) VALUES (?, 1, 1)",
        time.strftime("%Y-%m-%d", time.gmtime(time.time() - 400 * DIA)),
    )


def rodar(c: Cliente, dias: float = 0) -> dict[str, int]:
    feito: dict[str, int] = c.http.portal.call(  # type: ignore[union-attr]
        guardados.rodar, c.servicos.db, time.time() + dias * DIA
    )
    assert c.servicos.db.auxiliar.defeito is None
    return feito


def na_auxiliar(settings: Settings) -> list[str]:
    return [n for (n,) in _banco(settings, "SELECT entidade FROM guardados ORDER BY 1")]


def linhas(settings: Settings, *tabelas: str) -> dict[str, Any]:
    return {t: sorted(_banco(settings, f"SELECT * FROM {t}"), key=repr) for t in tabelas}


def quantas(settings: Settings, nome: str) -> list[int]:
    return [
        _banco(settings, f"SELECT count(*) FROM {t} WHERE entidade = ?", nome)[0][0] for t in SAI
    ]


def buscar(c: Cliente, q: str, papel: str = "ia", **p: Any) -> dict[str, Any]:
    r = c.get("/v1/textos", papel, params={"q": q, **p})
    assert r.status_code == 200, r.text
    achados: dict[str, Any] = r.json()
    return achados


@pytest.fixture
def base(cliente: Cliente, settings: Settings) -> Cliente:
    """Dois processos parados há 200 dias."""
    cliente.enviar(CAPA, HTML)
    cliente.enviar(JUSBR, _capa(A))
    cliente.processar()
    envelhecer(settings)
    return cliente


# --- Ida ---------------------------------------------------------------------------------------


def test_vai_inteiro_e_se_le_igual(base: Cliente, settings: Settings) -> None:
    antes = _ler_tudo(base)
    envelhecer(settings, 0)  # a leitura de agora não conta
    ficou = linhas(settings, *FICA[1:])
    assert min(quantas(settings, A)[:3]) > 0
    assert rodar(base)["processos_guardados"] == 2 and na_auxiliar(settings) == [A, CNJ]
    assert quantas(settings, A) == quantas(settings, CNJ) == [0, 0, 0, 0]
    assert linhas(settings, *FICA[1:]) == ficou
    # Lista, exportação, busca por nome e consulta SQL leem o que está na auxiliar sem saber.
    for rota in ("/v1/entidades", "/v1/analises/itens?lista=partes&gzip=false", "/v1/conflitos"):
        assert base.get(rota).text == antes[rota]
    sql = "SELECT cnj, assunto, ficha FROM processos ORDER BY cnj"
    r = base.post("/v1/consultas:sql", json={"sql": sql}).json()
    assert json.dumps([r["colunas"], r["linhas"]]) == antes[sql]
    assert na_auxiliar(settings) == [A, CNJ]
    # Abrir traz de volta, e a ficha é a mesma de antes.
    assert {rota: base.get(rota).text for rota in LEITURAS} == {r: antes[r] for r in LEITURAS}
    assert na_auxiliar(settings) == []


def test_volta_como_estava(base: Cliente, settings: Settings) -> None:
    tudo = (*FICA, *SAI)
    antes = linhas(settings, *tudo)
    rodar(base)
    trouxe = base.http.portal.call(guardados.trazer, base.servicos.db, [A, CNJ])  # type: ignore[union-attr]
    assert trouxe == 2 and linhas(settings, *tudo) == antes
    assert buscar(base, "distribuído sorteio")["itens"][0]["numero"] == A


def test_numero_de_linha_que_o_banco_deu_a_outro(base: Cliente, settings: Settings) -> None:
    antes = base.get(f"/v1/entidades/{A}").json()
    envelhecer(settings, 0)
    rodar(base)
    novo = _capa(CNJ)
    base.enviar(f"jusbr:{CNJ}:captura", novo)  # ocupa os números que A usava
    base.processar()
    assert base.get(f"/v1/entidades/{A}").json()["consolidado"] == antes["consolidado"]
    pares = "SELECT count(*) FROM {} WHERE NOT EXISTS (SELECT 1 FROM {} WHERE {})"
    for a, b, onde in (
        ("limpos l", "brutos b", "b.id = l.bruto_id AND b.entidade = l.entidade"),
        (
            "brutos b",
            "limpos l",
            "b.limpo_id IS NULL OR (l.id = b.limpo_id AND l.entidade = b.entidade)",
        ),
    ):
        assert _banco(settings, pares.format(a, b, onde)) == [(0,)]


@pytest.mark.parametrize(
    "uso",
    [
        "INSERT INTO leituras (entidade, dia) VALUES (:e, date('now', '-20 days'))",
        "UPDATE brutos SET ultimo_recebimento = unixepoch() WHERE entidade = :e",
        "UPDATE brutos SET estado = 'falhou' WHERE entidade = :e",
        "INSERT INTO etiquetas (entidade, etiqueta, criado_em, autor) "
        "VALUES (:e, 'projeto_novo', unixepoch(), 'x')",
        "INSERT INTO acessos (cliente, chave, concedido_em) SELECT 'a', chave, 1 FROM limpos "
        "WHERE entidade = :e LIMIT 1",
    ],
)
def test_quem_e_usado_fica(base: Cliente, settings: Settings, uso: str) -> None:
    with closing(sqlite3.connect(str(settings.arquivo_banco))) as conn, conn:
        conn.execute(uso, {"e": A})
    rodar(base)
    assert na_auxiliar(settings) == [CNJ]


def test_acompanhado_ou_pedido_volta_e_fica(base: Cliente, settings: Settings) -> None:
    rodar(base)
    pedido = {"itens": [{"entidade": CNJ, "peca": "capa"}]}
    assert base.post("/v1/pedidos:lote", json=pedido).status_code == 200
    assert na_auxiliar(settings) == [A]
    _banco(settings, "INSERT INTO etiquetas VALUES (?, 'projeto_x', 'x', 1)", A)
    assert rodar(base)["processos_que_voltaram"] == 0
    manter = {"etiqueta": "projeto_x", "dias": 30}
    r = base.http.put("/v1/acompanhamentos", json=manter, headers=cabecalho("curador"))
    assert r.status_code == 200, r.text
    rodar(base)
    assert na_auxiliar(settings) == []
    envelhecer(settings)
    assert rodar(base, dias=8)["processos_guardados"] == 0  # os dois continuam em uso


def test_a_rotina_traz_quem_passou_a_ser_usado(base: Cliente, settings: Settings) -> None:
    rodar(base)
    _banco(settings, "INSERT INTO leituras VALUES (?, date('now', '+2 days'))", A)
    assert rodar(base) == {"processos_guardados": 0, "processos_que_voltaram": 1}
    assert na_auxiliar(settings) == [CNJ]


def test_so_depois_de_contar_as_leituras_o_prazo_inteiro(base: Cliente, settings: Settings) -> None:
    _banco(settings, "DELETE FROM tamanhos")
    assert rodar(base)["processos_guardados"] == 0
    _banco(settings, "INSERT INTO tamanhos (dia, banco, processos) VALUES (date('now'), 1, 1)")
    assert rodar(base)["processos_guardados"] == 0
    settings.auxiliar_dias = 0
    envelhecer(settings)
    assert rodar(base)["processos_guardados"] == 0  # desligado
    assert not base.servicos.db.auxiliar.existe  # e sem ninguém guardado nem o arquivo nasce


def test_uma_leva_por_semana(base: Cliente, settings: Settings) -> None:
    rodar(base)
    base.get(f"/v1/entidades/{A}")
    envelhecer(settings)
    assert na_auxiliar(settings) == [CNJ] and rodar(base)["processos_guardados"] == 0
    assert rodar(base, dias=8)["processos_guardados"] == 1


# --- Queda no meio -----------------------------------------------------------------------------


def test_cair_entre_a_copia_e_a_remocao_so_repete(
    base: Cliente, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    antes = linhas(settings, *FICA, *SAI)

    async def cai(*_: Any) -> None:
        raise RuntimeError("caiu a energia")

    with monkeypatch.context() as m:
        m.setattr(guardados, "_remover", cai)
        with pytest.raises(RuntimeError):
            rodar(base)
    assert linhas(settings, *FICA, *SAI) == antes and na_auxiliar(settings) == []
    assert base.servicos.db.auxiliar.sem_copia([A, CNJ]) == []  # copiou e não removeu
    assert rodar(base)["processos_guardados"] == 2


def test_duas_manutencoes_juntas_nao_estragam_a_copia(base: Cliente, settings: Settings) -> None:
    """A segunda lia o que já tinha ido, e a cópia vazia tomava o lugar da boa."""
    db = base.servicos.db
    base.http.portal.call(guardados.rodar, db, time.time())  # type: ignore[union-attr]
    assert na_auxiliar(settings) == [A, CNJ]
    boas = {n: db.auxiliar.texto(n) for n in (A, CNJ)}
    # A lista da segunda foi feita antes de a primeira terminar.
    velho = time.time() - 180 * DIA
    base.http.portal.call(guardados._guardar, db, [A, CNJ], velho)  # type: ignore[union-attr]
    assert {n: db.auxiliar.texto(n) for n in (A, CNJ)} == boas


def test_as_rodadas_vao_uma_de_cada_vez(base: Cliente, settings: Settings) -> None:
    async def juntas() -> list[dict[str, int]]:
        agora = time.time()
        return list(
            await asyncio.gather(
                guardados.rodar(base.servicos.db, agora), guardados.rodar(base.servicos.db, agora)
            )
        )

    feitas = base.http.portal.call(juntas)  # type: ignore[union-attr]
    assert sorted(f["processos_guardados"] for f in feitas) == [0, 2]
    ficha = base.get(f"/v1/entidades/{A}").json()
    assert ficha["consolidado"]["campos"] and ficha["registros"]


def test_quem_abre_no_meio_da_leva_nao_perde_o_processo(
    base: Cliente, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leitura só chega ao banco no minuto seguinte: até lá, a leva não o leva embora."""
    copiar = Auxiliar.guardar

    def abrir_no_meio(aux: Auxiliar, *args: Any) -> None:
        copiar(aux, *args)
        aux.lendo(A)

    monkeypatch.setattr(Auxiliar, "guardar", abrir_no_meio)
    assert rodar(base)["processos_guardados"] == 1 and na_auxiliar(settings) == [CNJ]


def test_o_que_muda_durante_a_copia_fica_no_banco(
    base: Cliente, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    guardar = Auxiliar.guardar

    def com_novidade(self: Auxiliar, *a: Any) -> None:
        guardar(self, *a)
        _banco(
            settings, "UPDATE entidades SET consolidado = '{\"campos\": {}}' WHERE entidade = ?", A
        )

    monkeypatch.setattr(Auxiliar, "guardar", com_novidade)
    assert rodar(base)["processos_guardados"] == 1 and na_auxiliar(settings) == [CNJ]


# --- Volta -------------------------------------------------------------------------------------


def test_captura_nova_traz_o_processo(base: Cliente, settings: Settings) -> None:
    rodar(base)
    base.enviar(JUSBR, {**_capa(A), "valor_acao": 2500})
    base.processar()
    assert na_auxiliar(settings) == [CNJ]
    assert len(base.get(f"/v1/chaves/jusbr:{A}:capa/versoes").json()["versoes"]) == 2
    campos = base.get(f"/v1/entidades/{A}").json()["consolidado"]["campos"]
    assert campos["valor_causa"]["valor"] == 2500 and "orgao_julgador" in campos


def test_a_trilha_do_processo_volta_com_ele(base: Cliente, settings: Settings) -> None:
    antes = base.get(f"/v1/eventos?entidade={A}").json()["itens"]
    rodar(base)
    assert antes and base.get("/v1/eventos").json()["itens"] == []
    assert base.get(f"/v1/eventos?entidade={A}").json()["itens"] == antes


def test_quem_nao_enxerga_nao_traz(base: Cliente, settings: Settings) -> None:
    visao(base, "a", "cliente_a")
    rodar(base)
    assert base.get(f"/v1/entidades/{A}", "leitor_a").status_code == 404
    assert base.http.get(f"/v1/entidades/{A}").status_code == 401
    assert na_auxiliar(settings) == [A, CNJ]


def test_mudou_a_regra_e_o_guardado_espera(base: Cliente, settings: Settings) -> None:
    rodar(base)
    _banco(settings, "UPDATE entidades SET regras_sha = 'antiga'")
    refeitas = base.http.portal.call(  # type: ignore[union-attr]
        conhecimento.reconsolidar, base.servicos.db, base.servicos.biblioteca
    )
    assert refeitas == 0
    assert base.get(f"/v1/entidades/{A}").status_code == 200
    [(sha,)] = _banco(settings, "SELECT regras_sha FROM entidades WHERE entidade = ?", A)
    assert sha == base.servicos.biblioteca.regras_sha  # quem volta é refeito com as de agora


def test_o_cliente_que_pede_recebe_o_que_a_base_ja_tem(base: Cliente, settings: Settings) -> None:
    rodar(base)
    corpo = {"numero": A, "pecas": ["capa"]}
    quem = headers(emitir(base, "a", solicitar=True))
    r = base.http.post("/v1/solicitacoes", json=corpo, headers=quem)
    assert r.status_code == 202 and na_auxiliar(settings) == [CNJ], r.text


# --- Busca nos textos --------------------------------------------------------------------------


def test_busca_nos_antigos_so_quando_pedem(base: Cliente, settings: Settings) -> None:
    perto = buscar(base, "distribuído sorteio")
    assert [i["numero"] for i in perto["itens"]] == [A] and not perto["antigos_fora"]
    rodar(base)
    longe = buscar(base, "distribuído sorteio")
    assert (longe["itens"], longe["antigos_fora"]) == ([], True)
    juntos = buscar(base, "distribuído sorteio", antigos=True)
    assert juntos["itens"] == perto["itens"] and not juntos["antigos_fora"]
    assert na_auxiliar(settings) == [A, CNJ]  # procurar não traz de volta
    visao(base, "a", "cliente_a")
    assert buscar(base, "distribuído sorteio", "leitor_a", antigos=True)["itens"] == []
    base.get(f"/v1/entidades/{A}")  # a cópia dele fica lá, e não aparece em dobro
    assert len(buscar(base, "distribuído sorteio", antigos=True)["itens"]) == 1


def test_palavra_comum_demais_nos_antigos(base: Cliente, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("datalake.auxiliar.DEMAIS", 0)
    rodar(base)
    r = base.get("/v1/textos?q=distribuído&antigos=true", "ia")
    assert r.status_code in (400, 422) and "acrescente uma palavra" in r.text


# --- Apagar de verdade -------------------------------------------------------------------------


def test_retirado_a_pedido_sai_tambem_da_auxiliar(base: Cliente, settings: Settings) -> None:
    rodar(base)
    corpo = {"motivo": "pedido do titular", "aplicar": True}
    r = base.post(f"/v1/entidades/{A}/retirar", json=corpo)
    assert r.status_code == 200, r.text
    aux = base.servicos.db.auxiliar
    assert aux.sem_copia([A, CNJ]) == [A] and aux.procurar('"sorteio"') == []


def test_desfazer_remessa_alcanca_o_guardado(cliente: Cliente, settings: Settings) -> None:
    quem = cabecalho("curador")
    envio = _abrir(cliente, quem)
    _mandar(cliente, quem, envio, {"chave": JUSBR, "conteudo": _capa(A)})
    cliente.processar()
    envelhecer(settings)
    assert rodar(cliente)["processos_guardados"] == 1
    assert cliente.servicos.db.auxiliar.da_remessa("outra") == []
    assert _desfazer(cliente, quem, envio).status_code == 200
    assert na_auxiliar(settings) == [] and quantas(settings, A)[:2] == [0, 0]


# --- Nada some por idade (D-305) -----------------------------------------------------------------


def test_a_trilha_velha_vai_para_a_auxiliar(base: Cliente, settings: Settings) -> None:
    antes = _banco(settings, "SELECT id FROM eventos WHERE entidade = ? ORDER BY id", A)
    _banco(settings, "UPDATE eventos SET quando = quando - ?", 800 * DIA)
    settings.auxiliar_dias = 0
    r = base.post("/v1/manutencao").json()
    assert r["eventos_arquivados"] >= len(antes) > 0
    assert _banco(settings, "SELECT count(*) FROM eventos") == [(0,)]
    assert [(e["id"],) for e in base.servicos.db.auxiliar.eventos(A)] == antes


def test_sem_pasta_configurada_o_corpo_vai_para_a_padrao(tmp_path: Path) -> None:
    s = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'x.db'}", data_dir=tmp_path)
    assert s.arquivo_frio == tmp_path / "frio"
    assert s.arquivo_auxiliar == tmp_path / "x-auxiliar.db"
    assert Settings(database_url="sqlite+aiosqlite://").arquivo_auxiliar is None
    with pytest.raises(ValueError, match="AUXILIAR_DIAS"):
        Settings(auxiliar_dias=5)


# --- O arquivo com problema ----------------------------------------------------------------------


@contextlib.contextmanager
def _sem_arquivo(c: Cliente) -> Any:
    aux = c.servicos.db.auxiliar
    aux.close()
    assert aux.caminho is not None
    fora = aux.caminho.with_name("fora")
    for sufixo in ("", "-wal", "-shm"):
        aux.caminho.with_name(aux.caminho.name + sufixo).exists() and shutil.move(
            aux.caminho.with_name(aux.caminho.name + sufixo), fora.with_name("fora" + sufixo)
        )
    yield aux.caminho
    shutil.move(fora, aux.caminho)


def test_sem_o_arquivo_diz_o_motivo_e_o_resto_funciona(base: Cliente, settings: Settings) -> None:
    rodar(base)
    with _sem_arquivo(base):
        r = base.get(f"/v1/entidades/{A}")
        assert r.status_code == 503 and "base auxiliar" in r.json()["detail"]
        assert base.get("/v1/entidades").status_code == 200  # a lista não precisa dela
        assert base.enviar(f"jusbr:{A}:captura", {**_capa(A), "valor_acao": 9})["status"] == "novo"
        for _ in range(TROPECOS):
            with pytest.raises(AuxiliarFora):
                base.processar()
        assert na_auxiliar(settings) == [A, CNJ] and base.processar() == 0
        avisos = {m["codigo"]: m for m in base.get("/v1/telemetria").json()["melhorias"]}
        assert avisos["base_auxiliar"]["gravidade"] == "alta"
    # Voltou o arquivo: a captura que esperava como pendência entra, junto do que já havia.
    [(grupo,)] = _banco(settings, "SELECT DISTINCT grupo_id FROM brutos WHERE grupo_id IS NOT NULL")
    assert base.post(f"/v1/grupos/{grupo}/reprocessar").json() == {"reprocessados": 1}
    base.processar()
    assert na_auxiliar(settings) == [CNJ]
    campos = base.get(f"/v1/entidades/{A}").json()["consolidado"]["campos"]
    assert campos["valor_causa"]["valor"] == 9 and "orgao_julgador" in campos


def test_o_arquivo_que_sumiu_volta_da_copia(base: Cliente, settings: Settings) -> None:
    rodar(base)
    aux = base.servicos.db.auxiliar
    feito = backup.fazer(settings)["auxiliar"]
    assert feito["feita"]["bytes"] > 0 and aux.copia is not None and aux.copia.is_file()
    assert backup.fazer(settings)["auxiliar"] == {"feita": None, "erro": None}  # nada mudou
    aux.close()
    assert aux.caminho is not None
    for p in aux.caminho.parent.glob(aux.caminho.name + "*"):
        if p != aux.copia:
            p.unlink()
    base.http.portal.call(guardados.conferir_arquivo, base.servicos.db)  # type: ignore[union-attr]
    assert aux.existe and base.get(f"/v1/entidades/{A}").status_code == 200


def test_copia_com_defeito_ou_sem_espaco_nao_derruba_o_backup(
    base: Cliente, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    rodar(base)

    def cheio(_: Auxiliar) -> None:
        raise OSError("faltam 9 MB livres")

    monkeypatch.setattr(Auxiliar, "copiar", cheio)
    r = backup.fazer(settings)
    assert Path(r["arquivo"]).is_file() and r["auxiliar"]["erro"] == "faltam 9 MB livres"
    infra = {"auxiliar": {"faltam": 0, "com_defeito": False, "copia_falhou": True}}
    aviso = telemetria._auxiliar(infra)
    assert aviso and aviso["codigo"] == "copia_da_auxiliar" and aviso["gravidade"] == "media"
    assert telemetria._auxiliar({"auxiliar": {"faltam": 3, "com_defeito": False}})
    assert telemetria._auxiliar({}) is None


# --- Banco de outra versão, ensaio e cópia de fora ------------------------------------------------


def test_voltar_de_versao_traz_todos_de_volta(base: Cliente, settings: Settings) -> None:
    antes = linhas(settings, *FICA, *SAI)
    rodar(base)
    base.http.portal.call(base.servicos.db.close)  # type: ignore[union-attr]
    migrate(settings, "0038", descer=True)
    assert current_revision(settings) == "0038" and linhas(settings, *FICA, *SAI) == antes


def test_o_ensaio_deixa_os_guardados_de_fora(
    base: Cliente, settings: Settings, tmp_path: Path
) -> None:
    base.enviar(f"jusbr:{B}:captura", _capa(B))
    base.processar()
    rodar(base)
    assert na_auxiliar(settings) == [A, CNJ]
    ensaio = tmp_path / "antes.db"
    copia._copiar(Path(str(settings.arquivo_banco)), ensaio)
    copia._so_o_que_esta_no_banco(ensaio)
    assert [n for n, _ in copia._fichas(ensaio)] == [B]


def test_as_partes_da_copia_de_fora_se_juntam(
    base: Cliente, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("datalake.auxiliar.POR_PARTE", 1)
    rodar(base)
    aux = base.servicos.db.auxiliar
    pasta = tmp_path / "partes"
    pasta.mkdir()
    longe = Auxiliar(tmp_path / "outro-auxiliar.db")
    assert sum(longe.juntar(p) for p in aux.exportar(pasta, 0)) == 2
    assert longe.texto(A) == aux.texto(A) and longe.procurar('"sorteio"') == []
    assert longe.indexar_atrasados(colunas) == 2 and longe.procurar('"sorteio"') == [A]
    assert sum(longe.juntar(p) for p in aux.exportar(pasta, 0)) == 0  # repetir não muda nada
    assert list(aux.exportar(pasta, time.time())) == []
    # A versão mais nova do mesmo processo toma o lugar da antiga; a mais velha, não.
    aux.guardar({A: aux.texto(A).replace("Natal", "Mossoró")}, {A: dict.fromkeys(VAZIAS, "")})
    assert [longe.juntar(p) for p in aux.exportar(pasta, 0)] == [0, 1]
    assert "Mossoró" in longe.texto(A)
    longe.close()


def test_pelo_terminal(
    base: Cliente,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rodar(base)
    monkeypatch.setattr("datalake.cli.get_settings", lambda: settings)
    assert cli.main(["auxiliar"]) == 0 and "2 processo(s)" in capsys.readouterr().out
    assert cli.main(["auxiliar", A]) == 0
    visto = json.loads(capsys.readouterr().out)
    assert visto["brutos"][0]["entidade"] == A and visto["eventos_antigos"] == []
    assert cli.main(["auxiliar", "0000001-00.2020.8.20.0001"]) == 1
    base.servicos.db.auxiliar.esquecer(A)
    assert cli.main(["auxiliar"]) == 1 and "1 sem cópia lá" in capsys.readouterr().err
    base.servicos.db.auxiliar.guardar({A: json.dumps(visto)}, {A: dict.fromkeys(VAZIAS, "")})
    assert cli.main(["auxiliar", "--voltar-tudo"]) == 0
    assert "voltaram para o banco: 2" in capsys.readouterr().out and na_auxiliar(settings) == []
