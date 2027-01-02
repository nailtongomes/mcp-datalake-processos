"""Os enganos de quem assume o serviço, e de um cliente, viram teste (D-252 a D-256).

Cada um destes já aconteceu numa simulação: com um clique ou uma chamada, um cliente viu a base
inteira ou dados sumiram sem aviso."""

from __future__ import annotations

import contextlib
import io
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import update

from datalake import backup, cli, envios, manutencao
from datalake.api.app import create_app
from datalake.api.rotas.administracao import SEM_VOLTA
from datalake.config import DIA, Settings, get_settings
from datalake.schema import auditoria, etiquetas_retiradas
from datalake.schema import envios as remessas
from datalake.servicos import Servicos
from datalake.verificacao import token_padrao

from .conftest import RAIZ, Cliente, cabecalho
from .test_compartilhamentos import headers
from .test_consumo_cliente import emitir, visao
from .test_contribuir import ROTA, contar, item, mandar, software
from .test_mcp import _ferramenta

ETIQUETA, FILTRO = "/v1/etiquetas", "/v1/etiquetas:filtro"


def _cnjs(n: int) -> list[str]:
    from .test_estresse import _numero

    return [_numero(i) for i in range(n)]


@pytest.fixture
def base(cliente: Cliente) -> list[str]:
    """Três processos, e o cliente ``a`` com a etiqueta dele, ainda sem nenhum."""
    numeros = _cnjs(3)
    linhas = [{"numero": n} for n in numeros]
    r = cliente.post("/v1/relacoes", json={"dados": linhas, "fonte": "planilha"})
    assert r.status_code == 200, r.text
    cliente.processar()
    visao(cliente, "a", "cliente_a")
    return numeros


def ve(c: Cliente, papel: str = "leitor_a") -> int:
    return len(c.get("/v1/entidades", papel).json()["itens"])


def tirar(c: Cliente, etiqueta: str, papel: str = "curador", forcar: bool = False) -> Any:
    url = f"{ETIQUETA}/{etiqueta}" + ("?forcar=true" if forcar else "")
    return c.http.delete(url, headers=cabecalho(papel))


def ultima(c: Cliente, acao: str) -> dict[str, Any]:
    itens = c.get(f"/v1/auditoria?acao={acao}").json()["itens"]
    achada: dict[str, Any] = itens[0]
    return achada


def desfazer(c: Cliente, acao: str, papel: str = "curador") -> Any:
    return c.post(f"/v1/auditoria/{ultima(c, acao)['id']}/desfazer", papel)


# --- Mostrar processo a cliente é sempre de propósito (D-252) -----------------------------------


def test_abrir_processo_a_cliente_pede_confirmacao(cliente: Cliente, base: list[str]) -> None:
    corpo: dict[str, Any] = {"entidades": base[:2], "etiquetas": ["cliente_a"]}
    r = cliente.post(ETIQUETA, json=corpo)
    assert r.status_code == 409 and "a passa a ver 2 processo(s) por cliente_a" in r.text
    assert "avisar_clientes=false" in r.text and ve(cliente) == 0
    assert cliente.post(ETIQUETA, json=corpo | {"avisar_clientes": False}).is_success
    assert ve(cliente) == 2
    # Repetir não abre nada de novo: não pergunta outra vez.
    assert cliente.post(ETIQUETA, json=corpo).json() == {"alteradas": 0}
    # Etiqueta que não é de cliente segue direto.
    r = cliente.post(ETIQUETA, "ia", json={"entidades": base, "etiquetas": ["projeto_x"]})
    assert r.json() == {"alteradas": 3}


def test_cadastrar_relacao_tambem_pergunta(cliente: Cliente, base: list[str]) -> None:
    for url, corpo in (
        ("/v1/listas", {"etiqueta": "cliente_a", "entidades": base}),
        ("/v1/relacoes", {"dados": [{"numero": n} for n in base], "etiquetas": "cliente_a"}),
    ):
        r = cliente.post(url, "ia", json=corpo)
        assert r.status_code == 409 and "3 processo(s)" in r.text, (url, r.text)
        assert ve(cliente) == 0
    # O robô manda o que foi configurado para mandar: não há a quem perguntar.
    r = cliente.post(
        "/v1/relacoes", "robo", json={"dados": [{"numero": base[0]}], "etiquetas": "cliente_a"}
    )
    assert r.status_code == 200 and ve(cliente) == 1, r.text


def test_filtro_vazio_nao_vale_para_todos(cliente: Cliente, base: list[str]) -> None:
    corpo: dict[str, Any] = {"filtro": {}, "etiquetas": ["projeto_x"]}
    r = cliente.post(FILTRO, "ia", json=corpo)
    assert r.status_code == 409 and "base inteira" in r.text and "confirmar=3" in r.text
    # O número confirma o que a pessoa viu: se mudou, pergunta de novo.
    assert cliente.post(FILTRO, "ia", json=corpo | {"confirmar": 2}).status_code == 409
    assert cliente.post(FILTRO, "ia", json=corpo | {"confirmar": 3}).json() == {"alteradas": 3}
    # Com filtro, só a etiqueta de cliente pergunta.
    recorte = {"filtro": {"etiqueta": "projeto_x"}, "etiquetas": ["projeto_y"]}
    assert cliente.post(FILTRO, "ia", json=recorte).json() == {"alteradas": 3}
    r = cliente.post(FILTRO, "ia", json=recorte | {"etiquetas": ["cliente_a"]})
    assert r.status_code == 409 and "a passa a ver 3" in r.text and ve(cliente) == 0


def test_so_o_curador_tira_etiqueta_de_cliente(cliente: Cliente, base: list[str]) -> None:
    corpo = {"entidades": base, "etiquetas": ["cliente_a"], "avisar_clientes": False}
    assert cliente.post(ETIQUETA, "ia", json=corpo).is_success
    r = cliente.post(ETIQUETA, "ia", json=corpo | {"remover": True})
    assert r.status_code == 403 and "a deixa de ver 3" in r.text
    r = cliente.post(
        FILTRO, "ia", json={"filtro": {"q": base[0]}, "etiquetas": ["cliente_a"], "remover": True}
    )
    assert r.status_code == 403
    r = tirar(cliente, "cliente_a", "ia", forcar=True)
    assert r.status_code == 422 and "só o curador" in r.text
    assert ve(cliente) == 3
    assert tirar(cliente, "cliente_a").status_code == 422
    assert tirar(cliente, "cliente_a", forcar=True).json()["removidas"] == 3
    assert ve(cliente) == 0


def test_o_agente_ve_quantos_antes_de_liberar(cliente: Cliente, base: list[str]) -> None:
    pedido = {"numeros": base, "etiquetas": ["cliente_a"]}
    texto = _ferramenta(cliente, "ia", "etiquetar_processos", **pedido)
    assert "a passa a ver 3 processo(s)" in texto and "liberar_cliente=true" in texto
    assert "avisar_clientes" not in texto and ve(cliente) == 0
    texto = _ferramenta(cliente, "ia", "etiquetar_processos", liberar_cliente=True, **pedido)
    assert "3 etiqueta(s) aplicada(s)" in texto and ve(cliente) == 3


def test_software_do_cliente_so_desfaz_o_recente(cliente: Cliente) -> None:
    a = software(cliente)
    velha, nova = mandar(cliente, a, item()), mandar(cliente, a, item("<p>outra</p>"))

    async def envelhecer() -> None:
        async with cliente.servicos.db.escrita() as conn:
            alvo = remessas.c.codigo == velha["contribuicao"]
            await conn.execute(update(remessas).where(alvo).values(criado_em=time.time() - 8 * DIA))

    cliente.http.portal.call(envelhecer)  # type: ignore[union-attr]
    url = f"{ROTA}/{velha['contribuicao']}/desfazer"
    for aplicar in (False, True):
        r = cliente.http.post(url, headers=headers(a), json={"aplicar": aplicar})
        assert r.status_code == 409 and "só o curador desfaz" in r.text
    ok = f"{ROTA}/{nova['contribuicao']}/desfazer"
    assert cliente.http.post(ok, headers=headers(a), json={"aplicar": True}).is_success
    assert cliente.post(url, json={"aplicar": True}).json()["restam"] == 0


# --- Desfazer pela auditoria (D-253) ------------------------------------------------------------


def test_desfaz_o_que_foi_posto_e_so_isso(cliente: Cliente, base: list[str]) -> None:
    um = {"entidades": base[:1], "etiquetas": ["cliente_a"], "avisar_clientes": False}
    cliente.post(ETIQUETA, json=um)
    corpo = {"filtro": {}, "etiquetas": ["cliente_a"], "confirmar": 3}
    assert cliente.post(FILTRO, json=corpo).json() == {"alteradas": 2}
    assert ve(cliente) == 3 and ultima(cliente, "etiquetar_filtro")["tem_volta"]
    assert desfazer(cliente, "etiquetar_filtro", "ia").status_code == 403
    assert desfazer(cliente, "etiquetar_filtro").json()["tiradas"] == 2
    assert ve(cliente) == 1  # o que já tinha a etiqueta continua com ela
    r = desfazer(cliente, "etiquetar_filtro")
    assert r.status_code == 409 and "já foi desfeita" in r.text
    assert not ultima(cliente, "etiquetar_filtro")["tem_volta"]


def test_devolve_a_etiqueta_tirada_da_base(cliente: Cliente, base: list[str]) -> None:
    corpo = {"entidades": base, "etiquetas": ["cliente_a"], "avisar_clientes": False}
    cliente.post(ETIQUETA, json=corpo)
    antes = cliente.get(f"{ETIQUETA}?so=cliente_a").json()
    tirar(cliente, "cliente_a", forcar=True)
    assert ve(cliente) == 0
    # Uma já voltou por outro caminho: não duplica.
    cliente.post(ETIQUETA, json=corpo | {"entidades": base[:1]})
    assert desfazer(cliente, "apagar_etiqueta").json()["devolvidas"] == 2
    assert ve(cliente) == 3 and cliente.get(f"{ETIQUETA}?so=Cliente_A").json() == antes
    assert contar(cliente, etiquetas_retiradas) == 0
    # Tirar de alguns também volta.
    cliente.post(ETIQUETA, json=corpo | {"remover": True})
    assert ve(cliente) == 0
    assert desfazer(cliente, "desetiquetar").json()["devolvidas"] == 3 and ve(cliente) == 3


def test_desfaz_visao_e_o_que_nao_mudou_nada_nao_tem_volta(
    cliente: Cliente, base: list[str]
) -> None:
    visao(cliente, "a", "*")
    assert ve(cliente) == 3
    visao(cliente, "a", "*")  # de novo: não mudou nada
    assert desfazer(cliente, "visao").status_code == 409
    certa = cliente.get("/v1/auditoria?acao=visao").json()["itens"][1]["id"]
    assert cliente.post(f"/v1/auditoria/{certa}/desfazer").json()["visoes"] == 1
    assert ve(cliente) == 0
    assert cliente.post("/v1/auditoria/999999/desfazer").status_code == 404


def test_a_volta_vence_em_30_dias(cliente: Cliente, base: list[str]) -> None:
    corpo = {"entidades": base, "etiquetas": ["projeto_x"]}
    cliente.post(ETIQUETA, json=corpo)
    tirar(cliente, "projeto_x")

    async def passar(dias: int) -> None:
        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(update(auditoria).values(quando=time.time() - dias * DIA))
        await manutencao.descartar_corpos(cliente.servicos.db)

    portal: Any = cliente.http.portal
    portal.call(passar, 29)
    assert contar(cliente, etiquetas_retiradas) == 3
    portal.call(passar, 31)
    assert contar(cliente, etiquetas_retiradas) == 0
    assert desfazer(cliente, "apagar_etiqueta").status_code == 409


# --- Quem fez (D-254) ---------------------------------------------------------------------------


def test_curador_com_nome(settings: Settings) -> None:
    maria, joao = "maria-token-0123456789abcdef", "joao-token-9876543210fedcba"
    entradas = [f"curador@maria:{maria}", f"curador@joao:{joao}"]
    dois = settings.model_copy(update={"tokens": entradas})
    assert token_padrao(dois) == maria  # o smoke da atualização entra com ele
    app = create_app(dois, Servicos(dois), tarefas=False)
    with TestClient(app) as http:
        cab = [{"Authorization": f"Bearer {t}"} for t in (maria, joao)]
        corpo = {"entidades": _cnjs(1), "etiquetas": ["projeto_x"]}
        assert http.post(ETIQUETA, json=corpo, headers=cab[1]).is_success
        feitas = http.get("/v1/auditoria?acao=etiquetar", headers=cab[0]).json()["itens"]
        quem = {i["nome"] for i in feitas}
        assert quem == {"curador@joao"}
        assert http.get("/v1/quem-sou", headers=cab[1]).json()["papel"] == "curador"
    for ruim in (["curador@Maria:" + maria], [entradas[0], "curador@maria:" + joao]):
        with pytest.raises(ValidationError):
            Settings(tokens=ruim)


def test_hoje_mostra_o_que_foi_apagado_de_vez(cliente: Cliente) -> None:
    resumo = "/v1/auditoria/resumo"
    assert cliente.get(resumo).json()["sem_volta"] == []
    a = software(cliente)
    r = mandar(cliente, a, item())
    cliente.post(f"{ROTA}/{r['contribuicao']}/desfazer", json={"aplicar": True})
    cliente.post(f"/v1/compartilhamentos/{emitir(cliente, 'b')['id']}/revogar")
    feitas = {(x["acao"], x["alvo"]) for x in cliente.get(resumo).json()["sem_volta"]}
    assert ("desfazer_envio", r["contribuicao"]) in feitas
    assert "revogar_compartilhamento" in {acao for acao, _ in feitas}


# --- Servidor (D-255) ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ruim",
    [
        {"retencao_bruto_seconds": 180},  # dias no lugar de segundos
        {"retencao_bruto_seconds": 0},
        {"retencao_eventos_dias": 1},
        {"backup_manter": 0},
    ],
)
def test_prazo_absurdo_impede_a_subida(ruim: dict[str, int]) -> None:
    with pytest.raises(ValidationError, match="apagaria dados cedo demais: o mínimo é"):
        Settings(tokens=[], **ruim)  # type: ignore[arg-type]


def test_erro_de_configuracao_diz_a_linha_sem_mostrar_segredo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    segredo = "segredo-0123456789abcdef-segredo"
    monkeypatch.setenv("DATALAKE_TOKENS", f"curador@maria:{segredo}")
    monkeypatch.setenv("DATALAKE_RETENCAO_BRUTO_SECONDS", "180")
    get_settings.cache_clear()
    try:
        assert cli.main(["verificar-config"]) == 2
        with pytest.raises(ValidationError) as erro:
            Settings()
    finally:
        get_settings.cache_clear()
    dito = capsys.readouterr().err
    assert "DATALAKE_RETENCAO_BRUTO_SECONDS=180" in dito and "604800 (7 dias" in dito
    assert "0123456789" not in dito + str(erro.value)


def test_copia_sem_a_base_nao_restaura(settings: Settings, tmp_path: Path) -> None:
    banco = _banco(settings, 1)
    vazia = tmp_path / "vazia.db"
    sqlite3.connect(vazia).close()
    with pytest.raises(backup.BackupInvalido, match="não tem a base"):
        backup.restaurar(settings, vazia)
    assert backup.verificar(banco)["brutos"] == 1


def _banco(settings: Settings, capturas: int) -> Path:
    from datalake.db import migrate

    banco = settings.arquivo_banco
    assert banco is not None
    if not banco.exists():
        migrate(settings)
    with contextlib.closing(sqlite3.connect(banco)) as conn:
        obrigatorias = {
            nome: 0 if "INT" in tipo or tipo == "FLOAT" else "x"
            for _, nome, tipo, preciso, padrao, chave in conn.execute("PRAGMA table_info(brutos)")
            if preciso and padrao is None and not chave
        }
        ja = conn.execute("SELECT count(*) FROM brutos").fetchone()[0]
        for n in range(ja, capturas):
            linha = obrigatorias | {"recebido_em": 1_800_000_000 + n * 60, "chave": f"f:e{n}:t"}
            campos = ", ".join(linha)
            marcas = ", ".join("?" * len(linha))
            conn.execute(f"INSERT INTO brutos ({campos}) VALUES ({marcas})", [*linha.values()])
        conn.commit()
    return banco


def _rodar(monkeypatch: pytest.MonkeyPatch, s: Settings, *args: str, digita: str = "") -> int:
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return bool(digita)

    monkeypatch.setattr(cli, "get_settings", lambda: s)
    monkeypatch.setattr("sys.stdin", Terminal(digita))
    return cli.main(["restaurar", *args])


def test_restaurar_mostra_o_que_se_perde_e_pergunta(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    banco = _banco(settings, 2)
    copia = str(backup.fazer(settings)["arquivo"])
    _banco(settings, 5)
    assert _rodar(monkeypatch, settings, copia) == 2
    dito = capsys.readouterr().err
    assert "tira 3 captura(s) que chegaram depois" in dito and "--sim" in dito
    assert _rodar(monkeypatch, settings, copia, digita="sim\n") == 2
    assert backup.verificar(banco)["brutos"] == 5
    assert _rodar(monkeypatch, settings, copia, digita="RESTAURAR\n") == 0
    assert backup.verificar(banco)["brutos"] == 2
    # Restaurar de novo não apaga o que a primeira guardou.
    assert _rodar(monkeypatch, settings, copia, "--sim") == 0
    guardados = sorted(banco.parent.glob(f"{banco.name}.antes-*"))
    assert sorted(backup.verificar(g)["brutos"] for g in guardados) == [2, 5]


def test_restaurar_recusa_servico_no_ar(cliente: Cliente, base: list[str]) -> None:
    s = cliente.servicos.settings
    copia = Path(backup.fazer(s)["arquivo"])
    with pytest.raises(backup.BackupInvalido, match="no ar"):
        backup.restaurar(s, copia)
    assert len(cliente.get("/v1/entidades").json()["itens"]) == 3


def test_restaurar_vale_com_o_banco_estragado(settings: Settings) -> None:
    banco = _banco(settings, 1)
    copia = Path(backup.fazer(settings)["arquivo"])
    banco.write_bytes(b"isto nao e um banco" * 500)
    assert backup.o_que_se_perde(settings, copia)["depois"] is None
    assert backup.restaurar(settings, copia)["brutos"] == 1


def test_copia_de_antes_nao_disputa_com_as_diarias(settings: Settings) -> None:
    _banco(settings, 1)
    settings.backup_manter = 2
    nomes = [f"datalake-2026010{d}-000000-diario.db.gz" for d in range(1, 5)]
    nomes += [f"datalake-2026010{d}-000000-antes.db.gz" for d in range(1, 6)]
    settings.backup_dir.mkdir(parents=True)
    for nome in nomes:
        (settings.backup_dir / nome).touch()
    backup.fazer(settings)
    ficam = [p.name for p in backup.listar(settings)]
    assert sum("-diario" in n for n in ficam) == 2
    assert sorted(n for n in ficam if "-antes" in n) == nomes[-3:]


def test_desfazer_remessa_grande_guarda_uma_copia(
    cliente: Cliente, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(envios, "COPIA_ANTES", 2)
    codigo = cliente.post("/v1/envios", json={"nome": "acervo"}).json()["codigo"]
    linhas = [{"numero": n} for n in _cnjs(3)]
    r = cliente.post("/v1/relacoes", json={"dados": linhas, "fonte": "x1", "envio": codigo})
    assert r.is_success, r.text
    cliente.processar()
    url = f"/v1/envios/{codigo}/desfazer"
    assert "copia" not in cliente.post(url, json={}).json()
    feito = cliente.post(url, json={"aplicar": True}).json()
    copia = cliente.servicos.settings.backup_dir / feito["copia"]
    assert "-antes" in copia.name and backup.verificar(copia)["brutos"] == 3


def test_o_volume_da_base_sobrevive_ao_down_v() -> None:
    texto = (RAIZ / "deploy/compose.producao.yaml").read_text(encoding="utf-8")
    volume = texto.split("\nvolumes:\n")[1]
    assert re.search(r"datalake-data:\n\s+external: true\n\s+name: datalake_datalake-data", volume)


# --- Toda rota que grava diz se tem volta (D-256) -----------------------------------------------

# soma: só acrescenta, ou lê. volta: há como desfazer. sem_volta: apaga de vez, e a chamada ou o
# painel pergunta antes. fim: encerra um acesso ou uma espera; refaz-se do zero.
ROTAS = {
    "soma": """
        POST /v1/brutos  POST /v1/brutos/{fonte}/{entidade}/{tipo}
        POST /v1/brutos:lote  POST /v1/classificacoes  POST /v1/classificados:lote
        POST /v1/consultas:sql  POST /v1/contatos:lote  POST /v1/contribuicoes
        POST /v1/publicacoes  POST /v1/correcoes
        POST /v1/curadoria/hoje:visto  POST /v1/descobertas:lote  POST /v1/entidades:frescor
        POST /v1/entidades/{entidade}/arquivos  POST /v1/envios  POST /v1/processos
        POST /v1/propostas  POST /v1/referencias/{bruto_id}  POST /v1/sinais
        POST /v1/sinais/{sinal_id}/andamentos  POST /v1/solicitacoes  POST /v1/solicitacoes:lote
        POST /v1/testes/captura  POST /v1/testes/script
        POST /v1/indicadores/regras/{indicador}  POST /v1/indicadores/regras/{indicador}/testar
        POST /v1/pedidos:lote  POST /v1/pedidos:reservar  POST /v1/pedidos/{pedido_id}/responder
        POST /v1/tarefas:proxima  POST /v1/tarefas:devolver  POST /v1/vigias/{codigo}/achados
        POST /v1/coletores/{nome}/consultas
        POST /v1/grupos/{grupo_id}/reservar  POST /v1/pendencias/devolver
        POST /v1/biblioteca/recarregar  POST /v1/webhook:testar
        POST /v1/trabalhos/{nome}/entregas  POST /v1/operacao/copia
    """,
    "volta": """
        POST /v1/etiquetas  POST /v1/etiquetas:filtro  DELETE /v1/etiquetas/{etiqueta}
        PUT /v1/visoes  POST /v1/auditoria/{numero}/desfazer  PUT /v1/travas/{cliente}
        PUT /v1/ferramentas  PUT /v1/curadoria/aceitos
        POST /v1/listas  POST /v1/relacoes  POST /v1/anotacoes:lote  POST /v1/ligacoes
        POST /v1/compartilhamentos  PATCH /v1/compartilhamentos/{codigo}  POST /v1/amostras/links
        POST /v1/solicitacoes/{codigo}/decidir  POST /v1/solicitacoes:decidir
        POST /v1/conflitos:resolver  POST /v1/entidades/{entidade}/resolucoes
        DELETE /v1/entidades/{entidade}/resolucoes/{campo}  POST /v1/sinais/{sinal_id}/resolver
        POST /v1/propostas/{proposta_id}/aprovar  POST /v1/propostas/{proposta_id}/reverter
        POST /v1/propostas/{proposta_id}/recusar  PUT /v1/trocas/automaticas/{script}
        PUT /v1/esteira  PUT /v1/compartilhamentos/{codigo}/caderno
        POST /v1/indicadores/propostas/{codigo}/decidir
        POST /v1/indicadores/regras/{indicador}/voltar-ao-pacote
        POST /v1/biblioteca/locais/{nome}/arquivar  POST /v1/referencias/{id}/arquivar
        PUT /v1/coletores/{nome}  POST /v1/coletores/{nome}/aprovar
        POST /v1/coletores/{nome}/usar  POST /v1/coletores/{nome}/recusar
        POST /v1/coletores/{nome}/arquivar  PUT /v1/roteiros/{nome}
        POST /v1/roteiros/{nome}/usar  POST /v1/roteiros/{nome}/recusar
        POST /v1/roteiros/{nome}/arquivar  PUT /v1/controles  DELETE /v1/controles/{fonte}
        PUT /v1/acompanhamentos  DELETE /v1/acompanhamentos/{codigo}  PUT /v1/vigias
        DELETE /v1/vigias/{codigo}  POST /v1/vigias/{codigo}/decidir  PUT /v1/webhook
        PATCH /v1/vigias/{codigo}  PUT /v1/coletores/{nome}/cota
        POST /v1/entidades/{entidade}/reanalisar  POST /v1/reanalises:lote
        POST /v1/reanalises/em-espera  POST /v1/grupos/{grupo_id}/reprocessar
        POST /v1/grupos/{grupo_id}/manter
        POST /v1/grupos/{grupo_id}/descartar  POST /v1/brutos/{bruto_id}/descartar
        POST /v1/correcoes:decidir
        PUT /v1/modelo  POST /v1/trabalhos  POST /v1/trabalhos/{nome}/respostas
    """,
    "sem_volta": """
        POST /v1/brutos/{bruto_id}/tirar  POST /v1/entidades/{entidade}/retirar
        POST /v1/envios/{codigo}/desfazer  POST /v1/contribuicoes/{codigo}/desfazer
        DELETE /v1/anotacoes/{anotacao_id}  DELETE /v1/contatos/{contato_id}
        DELETE /v1/pessoas/{chave}/contatos  DELETE /v1/modelo  DELETE /v1/webhook
        POST /v1/compartilhamentos/{codigo}/revogar  POST /v1/manutencao
    """,
    "fim": """
        DELETE /v1/conexoes/{codigo}  POST /v1/amostras/links/{codigo}/revogar
        POST /v1/pedidos:cancelar
    """,
}


def test_toda_rota_que_grava_diz_se_tem_volta(cliente: Cliente) -> None:
    ditas = [r for texto in ROTAS.values() for r in re.findall(r"[A-Z]+ /\S+", texto)]
    assert len(ditas) == len(set(ditas)), "rota em dois grupos"
    ha = {
        f"{metodo.upper()} {caminho}"
        for caminho, metodos in cliente.http.get("/openapi.json").json()["paths"].items()
        for metodo in {"put", "patch", "post", "delete"} & metodos.keys()
        if caminho.startswith("/v1/")
    }
    assert sorted(ha - set(ditas)) == [], (
        "rota nova: ponha em ROTAS. Sem volta? Ela pergunta antes, e a ação entra em SEM_VOLTA"
    )
    assert sorted(set(ditas) - ha) == [], "rota que não existe mais"


def test_o_que_apaga_de_vez_aparece_em_hoje() -> None:
    """Cada rota sem volta tem a ação dela em Hoje. A manutenção já roda sozinha todo dia."""
    sem = re.findall(r"[A-Z]+ /\S+", ROTAS["sem_volta"])
    assert len(SEM_VOLTA) == len(sem) - 2  # as duas de desfazer são a mesma ação
