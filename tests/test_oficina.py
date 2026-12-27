"""Versões, comparação, ensaio, saúde e pedidos dos coletores; roteiros (D-127 a D-132)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from datalake import coletores, versionados

from .conftest import Cliente, cabecalho
from .test_coletores import CNJ, CODIGO, _modulo, _salvar, sem_env  # noqa: F401
from .test_mcp import _ferramenta

OUTRO = "0801235-94.2024.8.20.0001"
PUBLICACAO = {
    "id": 1,
    "numeroprocessocommascara": CNJ,
    "data_disponibilizacao": "2026-03-10",
    "siglaTribunal": "TJRN",
    "texto": "Ficam as partes intimadas para manifestação no prazo legal.",
}
CAPTURA_DJEN = {"status": "success", "count": 1, "items": [PUBLICACAO]}


def _ver(cliente: Cliente, nome: str = "empresa_x", papel: str = "ia") -> dict[str, Any]:
    saida: dict[str, Any] = cliente.get(f"/v1/coletores/{nome}", papel).json()
    return saida


def _publicar(cliente: Cliente, n: int) -> None:
    for i in range(1, n + 1):
        assert _salvar(cliente, "curador", codigo=f"{CODIGO}# v{i}\n").json()["versao"] == i


# --- Rollback (D-128) -----------------------------------------------------------------------


def test_voltar_a_uma_versao_e_avancar_de_novo(cliente: Cliente) -> None:
    _publicar(cliente, 3)
    rota = "/v1/coletores/empresa_x/usar"
    assert cliente.post(rota, "ia", json={"versao": 2}).status_code == 403
    r = cliente.post(rota, json={"versao": 2})
    assert r.json() == {"nome": "empresa_x", "versao": 2, "situacao": "aprovado", "antes": 3}
    c = _ver(cliente, papel="robo")
    assert (c["versao"], c["versao_em_uso"]) == (2, 2) and c["codigo"].endswith("# v2\n")
    assert [v["versao"] for v in c["versoes"] if v["em_uso"]] == [2]
    lista = cliente.get("/v1/coletores", "robo").json()["coletores"]
    assert next(x for x in lista if x["nome"] == "empresa_x")["versao"] == 2
    # Voltar não gasta número: a próxima é a 4, e o conteúdo da 3 de novo só a religa.
    assert _salvar(cliente, "curador", codigo=f"{CODIGO}# v3\n").json()["status"] == "sem_mudanca"
    assert _ver(cliente)["versao"] == 3
    assert cliente.post(rota, json={"versao": 9}).status_code == 404


def test_guarda_as_cinco_ultimas_e_a_que_esta_em_uso(cliente: Cliente) -> None:
    _publicar(cliente, 5)
    cliente.post("/v1/coletores/empresa_x/usar", json={"versao": 1})
    for i in range(6, 9):  # rascunhos da IA não empurram ninguém
        base = _salvar(cliente, "ia", codigo=f"{CODIGO}# v{i}\n").json()
        assert base["versao"] == i
    assert [v["versao"] for v in _ver(cliente)["versoes"]] == [8, 7, 6, 5, 4, 3, 2, 1]
    r = cliente.post("/v1/coletores/empresa_x/aprovar", json={"versao": 8})
    assert r.json()["antes"] == 1
    # Aprovadas: 8, 5, 4, 3, 2 ficam; a 1 saiu porque deixou de estar em uso.
    assert [v["versao"] for v in _ver(cliente)["versoes"]] == [8, 7, 6, 5, 4, 3, 2]
    cliente.post("/v1/coletores/empresa_x/usar", json={"versao": 2})
    for i in range(9, 12):
        _salvar(cliente, "ia", codigo=f"{CODIGO}# v{i}\n")
    assert 2 in [v["versao"] for v in _ver(cliente)["versoes"]]
    assert versionados.MANTER == 5


def test_a_em_uso_nunca_e_apagada(cliente: Cliente) -> None:
    _publicar(cliente, 5)

    async def podar_com_a_velha_em_uso() -> list[int]:
        from sqlalchemy import select, update

        from datalake.schema import coletores as t

        async with cliente.servicos.db.escrita() as conn:
            await conn.execute(t.insert().values(**{**await _copia(conn), "versao": 6}))
            await conn.execute(update(t).values(em_uso=0))
            await conn.execute(update(t).where(t.c.versao == 1).values(em_uso=1))
            await versionados.podar(conn, t, "empresa_x")
            return list((await conn.execute(select(t.c.versao).order_by(t.c.versao))).scalars())

    async def _copia(conn: Any) -> dict[str, Any]:
        from sqlalchemy import select

        from datalake.schema import coletores as t

        linha = (await conn.execute(select(t).where(t.c.versao == 5))).mappings().one()
        return {k: v for k, v in linha.items() if k != "id"}

    assert cliente.http.portal is not None
    assert cliente.http.portal.call(podar_com_a_velha_em_uso) == [1, 2, 3, 4, 5, 6]


def test_recusar_tira_da_fila_sem_apagar(cliente: Cliente) -> None:
    _salvar(cliente, "curador")
    _salvar(cliente, "ia", codigo=CODIGO + "# ruim\n")
    r = cliente.post("/v1/coletores/empresa_x/recusar", json={"versao": 2})
    assert r.json()["situacao"] == "recusado"
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert "coletores" not in {i["tipo"] for i in fila}
    v2 = next(v for v in _ver(cliente)["versoes"] if v["versao"] == 2)
    assert v2["recusado"] and _ver(cliente)["versao"] == 1
    assert cliente.post("/v1/coletores/empresa_x/recusar", json={"versao": 1}).status_code == 404


def test_o_seu_continua_a_contagem_do_padrao(cliente: Cliente) -> None:
    padrao = _ver(cliente, "djen")
    r = _salvar(cliente, "curador", nome="djen", codigo="# meu djen\n").json()
    assert r["versao"] == padrao["versao"] + 1
    meu = _ver(cliente, "djen")
    # O que não foi dito continua como no padrão: ele ainda atende os pedidos de publicação.
    assert meu["pecas"] == ["publicacoes"] and meu["comando"] == padrao["comando"]
    antigo = cliente.get(f"/v1/coletores/djen?versao={padrao['versao']}", "ia").json()
    assert antigo["origem"] == "padrao" and antigo["versao_em_uso"] == r["versao"]


# --- O que mudou e versão desatualizada (D-129) ---------------------------------------------


def test_o_que_mudou_lado_a_lado(cliente: Cliente) -> None:
    corpo = "\n".join(f"linha_{i} = {i}" for i in range(40))
    _salvar(cliente, "curador", codigo=corpo)
    novo = corpo.replace("linha_20 = 20", "linha_20 = 'nova'") + "\nfim = 1"
    _salvar(cliente, "ia", codigo=novo, descricao="Outra descrição")
    d = cliente.get("/v1/coletores/empresa_x/diferencas?versao=2", "curador").json()
    assert (d["de"], d["para"]) == (1, 2)
    assert d["ficha"] == [
        {"campo": "descricao", "antes": "API da empresa X", "depois": "Outra descrição"}
    ]
    tipos = [x["tipo"] for x in d["linhas"]]
    assert tipos.count("muda") == 1 and tipos.count("entra") == 1 and tipos.count("pulo") == 2
    muda = next(x for x in d["linhas"] if x["tipo"] == "muda")
    assert (muda["antes"], muda["depois"], muda["n_antes"]) == (
        "linha_20 = 20",
        "linha_20 = 'nova'",
        21,
    )
    assert "-linha_20 = 20" in d["texto"] and "+fim = 1" in d["texto"]
    texto = _ferramenta(cliente, "ia", "coletores", nome="empresa_x", versao=2, comparar_com=1)
    assert "+linha_20 = 'nova'" in texto and "Outra descrição" in texto
    assert cliente.get("/v1/coletores/empresa_x/diferencas?versao=2", "robo").status_code == 403


def test_lado_a_lado_iguais_e_do_zero() -> None:
    assert versionados.lado_a_lado("a\nb", "a\nb") == []
    assert [x["tipo"] for x in versionados.lado_a_lado("", "a\nb")] == ["entra", "entra"]
    assert [x["tipo"] for x in versionados.lado_a_lado("a\nb", "")] == ["sai", "sai"]


def test_quem_partiu_de_versao_velha_e_avisado(cliente: Cliente) -> None:
    _publicar(cliente, 2)
    r = _salvar(cliente, "ia", codigo=CODIGO + "# da ia\n", versao_base=1)
    assert r.status_code == 409 and "v2" in r.json()["detail"] and "Nada foi" in r.json()["detail"]
    assert len(_ver(cliente)["versoes"]) == 2
    assert _salvar(cliente, "ia", codigo=CODIGO + "# a\n", versao_base=2).json()["versao"] == 3
    # Agora há um rascunho v3 de outra IA: quem parte da 2 também precisa saber.
    assert _salvar(cliente, "ia", codigo=CODIGO + "# b\n", versao_base=2).status_code == 409
    assert _salvar(cliente, "ia", codigo=CODIGO + "# b\n", versao_base=3).status_code == 200
    # Sem dizer de onde partiu, grava (nada se perde) e avisa.
    assert "versao_base" in _salvar(cliente, "ia", codigo=CODIGO + "# c\n").json()["aviso"]


def test_depois_de_voltar_a_base_e_a_que_esta_em_uso(cliente: Cliente) -> None:
    _publicar(cliente, 3)
    cliente.post("/v1/coletores/empresa_x/usar", json={"versao": 2})
    assert _salvar(cliente, "ia", codigo=CODIGO + "# x\n", versao_base=2).json()["versao"] == 4


# --- Ensaio com a saída do script (D-132) ---------------------------------------------------


def _linhas(settings_db: Path) -> dict[str, int]:
    with sqlite3.connect(settings_db) as con:
        return {
            t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in ("brutos", "conteudos", "limpos", "entidades", "grupos")
        }


def test_ensaio_diz_o_que_entende_e_nao_grava(cliente: Cliente, tmp_path: Path) -> None:
    antes = _linhas(tmp_path / "datalake.db")
    itens = [
        {"fonte": "djen", "entidade": CNJ, "tipo": "publicacao", "conteudo": CAPTURA_DJEN},
        {"fonte": "x", "entidade": CNJ, "tipo": "publicacao", "conteudo": {"outra": "coisa"}},
        {"fonte": "djen", "entidade": OUTRO, "tipo": "publicacao", "conteudo": CAPTURA_DJEN},
        {"fonte": "djen", "entidade": CNJ, "tipo": "publicacao", "conteudo": "   "},
    ]
    r = cliente.post("/v1/testes/captura", "robo", json={"itens": itens}).json()
    assert (r["entendidas"], r["total"]) == (1, 4)
    bom, sem, trocado, vazio = r["itens"]
    assert bom["parser"].startswith("djen_publicacao_json@")
    assert bom["traz"]["publicacao"]["listas"] == {"publicacoes": 1}
    assert sem["motivo"] == "sem_script" and "propor_script" in sem["dica"]
    assert trocado["motivo"] == "entidade_divergente"
    assert vazio["motivo"] == "invalido"
    assert _linhas(tmp_path / "datalake.db") == antes
    texto = _ferramenta(cliente, "ia", "testar_captura", itens=itens[:2])
    assert "1 de 2" in texto and "Nada foi gravado" in texto
    assert cliente.post("/v1/testes/captura", "leitor_a", json={"itens": itens}).status_code == 403


def test_amostra_junto_com_o_script(cliente: Cliente, tmp_path: Path) -> None:
    amostra = [{"fonte": "djen", "entidade": CNJ, "tipo": "publicacao", "conteudo": CAPTURA_DJEN}]
    r = _salvar(cliente, "ia", amostra=amostra).json()
    assert r["teste"]["entendidas"] == 1
    c = cliente.get("/v1/coletores/empresa_x?versao=1", "curador").json()
    assert c["teste"]["entendidas"] == 1 and c["teste"]["parsers"][0].startswith("djen_")
    # Fica o resultado, nunca a amostra.
    assert "intimadas" not in json.dumps(c) and _linhas(tmp_path / "datalake.db")["brutos"] == 0
    texto = _ferramenta(
        cliente,
        "ia",
        "salvar_coletor",
        nome="outro",
        codigo=CODIGO,
        descricao="API da empresa Y",
        acesso="privada",
        amostra=[{**amostra[0], "conteudo": {"nada": 1}}],
    )
    assert "0 de 1" in texto and "falta o curador aprovar" in texto


# --- Do pedido ao comando (D-131) -----------------------------------------------------------


def _pedir(cliente: Cliente, *itens: tuple[str, str], **extra: Any) -> None:
    corpo = {"itens": [{"entidade": e, "peca": p, **extra} for e, p in itens]}
    r = cliente.post("/v1/pedidos:lote", "ia", json=corpo)
    assert r.status_code == 200, r.text


def test_o_que_falta_capturar_ja_vem_com_o_comando(cliente: Cliente) -> None:
    assert "Nenhum pedido" in _ferramenta(cliente, "ia", "capturas_pendentes")
    _pedir(cliente, (CNJ, "publicacoes"), (CNJ, "movimentos"), (OUTRO, "movimentos"))
    _pedir(cliente, (CNJ, "copia_integral"))
    d = cliente.get("/v1/pedidos/a-capturar", "robo").json()
    assert d["total"] == 4
    por_nome = {g["coletor"]["nome"]: g for g in d["grupos"]}
    assert por_nome["djen"]["comandos"] == [f"uv run djen.py --processo {CNJ}"]
    [comando] = por_nome["datajud"]["comandos"]  # os dois numa chamada só
    assert comando.startswith("uv run datajud.py ") and CNJ in comando and OUTRO in comando
    assert [(s["peca"], s["total"]) for s in d["sem_coletor"]] == [("copia_integral", 1)]
    texto = _ferramenta(cliente, "robo", "capturas_pendentes")
    assert comando in texto and "copia_integral" in texto and "Lê do .env" in texto
    assert cliente.get("/v1/pedidos/a-capturar", "leitor_a").status_code == 403


def test_o_coletor_do_sistema_vem_antes_do_generico(cliente: Cliente) -> None:
    _salvar(
        cliente,
        "curador",
        pecas=["movimentos", "documento"],
        sistemas=["tjrn-1g-pje"],
        comando="uv run empresa_x.py {numero} --doc {alvo} --enviar",
    )
    _pedir(cliente, (CNJ, "documento"), alvo="123.45", sistema="tjrn-1g-pje")
    _pedir(cliente, (OUTRO, "documento"), alvo="1; rm -rf ~", sistema="tjrn-1g-pje")
    _pedir(cliente, (OUTRO, "documento"), alvo="--saida", sistema="tjrn-1g-pje")
    [g] = cliente.get("/v1/pedidos/a-capturar?peca=documento", "ia").json()["grupos"]
    assert len(g["pedidos"]) == 3  # o alvo estranho aparece, mas não vira linha de comando
    assert g["comandos"] == [f"uv run empresa_x.py {CNJ} --doc 123.45 --enviar"]
    r = cliente.post(
        "/v1/pedidos:reservar", "robo", json={"sistema": "tjrn-1g-pje", "pecas": ["documento"]}
    )
    primeiro = next(p for p in r.json()["pedidos"] if p["entidade"] == CNJ)
    assert primeiro["coletor"] == {"nome": "empresa_x", "versao": 1, "comando": g["comandos"][0]}


@pytest.mark.parametrize(
    "extra",
    [
        {"pecas": ["movimentos"]},
        {"pecas": ["inventada"], "comando": "x {numero}"},
        {"comando": "uv run x.py"},
        {"comando": "uv run x.py {numero} {senha}"},
        {"comando": "TOKEN='a8f3k2j9d0s7x6' uv run x.py {numero}"},
    ],
)
def test_comando_que_nao_serve_e_recusado(cliente: Cliente, extra: dict[str, Any]) -> None:
    assert _salvar(cliente, "curador", **extra).status_code == 422


# --- Saúde por versão (D-130) ---------------------------------------------------------------


def _capturar(cliente: Cliente, coletor: str, n: int, bom: bool, desde: int = 0) -> None:
    for i in range(desde, desde + n):
        numero = f"08{i:05d}"
        base = int(f"{numero}20248200001")
        dv = 98 - (base * 100) % 97
        cnj = f"{numero}-{dv:02d}.2024.8.20.0001"
        item = {**PUBLICACAO, "numeroprocessocommascara": cnj}
        conteudo = {"items": [item], "count": 1} if bom else {"pagina": f"em manutenção {i}"}
        cliente.enviar(f"djen:{cnj}:publicacao", conteudo, coletor=coletor)
    cliente.processar()


def test_versao_que_comeca_a_falhar_aparece_em_hoje_e_volta(cliente: Cliente) -> None:
    _publicar(cliente, 2)
    _capturar(cliente, "empresa_x@1", 4, bom=True)
    _capturar(cliente, "empresa_x@2", 4, bom=False, desde=10)
    c = _ver(cliente)
    assert (c["saude"]["capturas"], c["saude"]["nao_entendidas"]) == (4, 4)
    por_versao = {v["versao"]: v["saude"]["taxa_de_falha"] for v in c["versoes"]}
    assert por_versao == {1: 0.0, 2: 1.0}
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    item = next(i for i in fila if i["tipo"] == "coletor_falhando")
    assert item["ferramenta"] == "decidir_versao" and "voltar à v1" in item["titulo"]
    assert item["argumentos"] == {"tipo": "coletor", "nome": "empresa_x", "versao": 1}
    assert "em uso" in _ferramenta(cliente, "curador", item["ferramenta"], **item["argumentos"])
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert "coletor_falhando" not in {i["tipo"] for i in fila}
    assert _ver(cliente)["versao"] == 1


def test_se_a_anterior_falha_igual_o_problema_e_a_fonte(cliente: Cliente) -> None:
    _publicar(cliente, 2)
    _capturar(cliente, "empresa_x@1", 3, bom=False)
    _capturar(cliente, "empresa_x@2", 3, bom=False, desde=10)
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    item = next(i for i in fila if i["tipo"] == "coletor_falhando")
    assert item["ferramenta"] == "coletores" and "fonte pode ter mudado" in item["titulo"]


def test_poucas_falhas_nao_alarmam(cliente: Cliente) -> None:
    _publicar(cliente, 1)
    _capturar(cliente, "empresa_x@1", 2, bom=False)
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    assert "coletor_falhando" not in {i["tipo"] for i in fila}


def test_captura_diz_quem_a_trouxe_e_ouve_se_ha_outra_versao(cliente: Cliente) -> None:
    _publicar(cliente, 2)
    chave = f"djen:{CNJ}:publicacao"
    v1 = coletores.digital(f"{CODIGO}# v1\n")
    r = cliente.enviar(chave, CAPTURA_DJEN, coletor=f"empresa_x#{v1}")
    assert "v2 está em uso e esta é a v1" in r["aviso"]
    # A mesma captura pela v2: repetida, e agora conta para a v2.
    v2 = coletores.digital(f"\r\n{CODIGO}# v2".replace("\n", "\r\n"))
    assert "aviso" not in cliente.enviar(chave, CAPTURA_DJEN, coletor=f"empresa_x#{v2}")
    assert [s["versao"] for s in _saude(cliente)["empresa_x"]] == [2]
    r = cliente.enviar(chave, CAPTURA_DJEN, coletor="empresa_x#000000000000")
    assert "nenhuma versão guardada" in r["aviso"]
    assert "aviso" not in cliente.enviar(chave, CAPTURA_DJEN, coletor="fluxo-do-n8n")
    r = cliente.http.post(
        "/v1/brutos",
        json={"chave": chave, "conteudo": "x", "coletor": "Nome Ruim"},
        headers=cabecalho("robo"),
    )
    assert r.status_code == 422
    r = cliente.http.post(
        f"/v1/brutos/djen/{CNJ}/publicacao?coletor=empresa_x@2",
        json=CAPTURA_DJEN,
        headers=cabecalho("robo"),
    )
    assert r.status_code == 202 and "aviso" not in r.json()


def _saude(cliente: Cliente) -> dict[str, list[dict[str, Any]]]:
    async def ler() -> dict[str, list[dict[str, Any]]]:
        async with cliente.servicos.db.leitura() as conn:
            return await coletores.saude(conn)

    assert cliente.http.portal is not None
    return cliente.http.portal.call(ler)


def test_a_versao_sai_do_resumo_do_codigo(
    cliente: Cliente,
    sem_env: pytest.MonkeyPatch,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    http = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=CAPTURA_DJEN))
    )
    assert _modulo("djen").main(["--processo", CNJ], http) == 0
    item = json.loads(capsys.readouterr().out)
    codigo = (coletores._PASTA / "djen.py").read_text(encoding="utf-8")
    item["coletor"] = f"djen#{coletores.digital(codigo)}"  # como mandam os coletores antigos
    r = cliente.post("/v1/brutos:lote", "robo", json={"itens": [item]}).json()
    assert "aviso" not in r["resultados"][0]
    assert _saude(cliente)["djen"][0]["versao"] == coletores.PADRAO["djen"]["versao"]


# --- Roteiros (D-127) -----------------------------------------------------------------------

ROTEIRO = {
    "titulo": "Monitorar publicações pelo caderno",
    "texto": "## Jupyter\n\n```python\n%run djen.py --oab RN1234\n```\n\nLimite: 100 por "
    "página; fora do Brasil responde 403.",
    "coletores": ["djen", "djen_caderno"],
    "fonte": "djen",
}


def _roteiro(cliente: Cliente, papel: str, nome: str = "djen_lote", **extra: Any) -> httpx.Response:
    return cliente.http.put(  # type: ignore[return-value]
        f"/v1/roteiros/{nome}", json={**ROTEIRO, **extra}, headers=cabecalho(papel)
    )


def test_roteiro_criar_atualizar_listar_e_consultar(cliente: Cliente) -> None:
    r = _roteiro(cliente, "curador").json()
    assert (r["versao"], r["situacao"], r["status"]) == (1, "aprovado", "novo")
    assert r["coletores_desconhecidos"] == ["djen_caderno"]  # avisa, não impede
    assert _roteiro(cliente, "curador").json()["status"] == "sem_mudanca"
    assert _roteiro(cliente, "curador", titulo="Outro título", versao_base=1).json()["versao"] == 2
    [item] = cliente.get("/v1/roteiros?coletor=djen_caderno", "robo").json()["roteiros"]
    assert (item["nome"], item["versao"]) == ("djen_lote", 2) and "texto" not in item
    assert cliente.get("/v1/roteiros?coletor=datajud", "robo").json()["roteiros"] == []
    assert len(cliente.get("/v1/roteiros?fonte=djen", "robo").json()["roteiros"]) == 1
    t = cliente.get("/v1/roteiros/djen_lote?versao=1", "robo").json()
    assert t["titulo"] == ROTEIRO["titulo"] and "%run djen.py" in t["texto"]
    d = cliente.get("/v1/roteiros/djen_lote/diferencas?versao=1&com=2", "ia").json()
    assert d["ficha"][0]["campo"] == "titulo" and d["linhas"] == []
    assert cliente.post("/v1/roteiros/djen_lote/usar", json={"versao": 1}).json()["antes"] == 2
    assert cliente.post("/v1/roteiros/djen_lote/arquivar").json()["arquivado"]
    assert cliente.get("/v1/roteiros/djen_lote", "robo").status_code == 404
    assert cliente.get("/v1/roteiros", "robo").json()["roteiros"] == []


def test_roteiro_da_ia_espera_o_curador(cliente: Cliente) -> None:
    assert _roteiro(cliente, "robo").status_code == 403
    assert _roteiro(cliente, "leitor_a").status_code == 403
    assert _roteiro(cliente, "ia").json()["situacao"] == "rascunho"
    assert cliente.get("/v1/roteiros", "robo").json()["roteiros"] == []
    assert cliente.get("/v1/roteiros/djen_lote?versao=1", "robo").status_code == 404
    assert "versão 1" in cliente.get("/v1/roteiros/djen_lote", "ia").json()["detail"]
    fila = cliente.get("/v1/curadoria/hoje").json()["itens"]
    item = next(i for i in fila if i["tipo"] == "roteiros")
    assert item["argumentos"] == {"roteiro": "djen_lote", "versao": 1}
    assert "RASCUNHO" in _ferramenta(cliente, "curador", item["ferramenta"], **item["argumentos"])
    # Rascunho não acompanha o script: outro agente o seguiria sem revisão.
    assert _ver(cliente, "djen")["roteiros"] == []
    args = {"tipo": "roteiro", "nome": "djen_lote", "versao": 1}
    assert cliente.post("/v1/roteiros/djen_lote/usar", "ia", json={"versao": 1}).status_code == 403
    assert "em uso" in _ferramenta(cliente, "curador", "decidir_versao", **args)
    assert _roteiro(cliente, "ia", titulo="Mais um título", versao_base=1).status_code == 200
    assert _roteiro(cliente, "ia", titulo="Outro título", versao_base=1).status_code == 409
    r = cliente.post("/v1/roteiros/djen_lote/recusar", json={"versao": 2})
    assert r.json()["situacao"] == "recusado"


def test_coletor_vem_com_os_roteiros_dele(cliente: Cliente) -> None:
    _roteiro(cliente, "curador")
    texto = _ferramenta(cliente, "robo", "coletores", nome="djen")
    assert "## Roteiro djen_lote" in texto and "%run djen.py --oab" in texto
    assert "Roteiro djen_lote" not in _ferramenta(cliente, "robo", "coletores", nome="datajud")
    _roteiro(cliente, "curador", nome="longo", texto="passo a passo\n" * 1000)
    texto = _ferramenta(cliente, "robo", "coletores", nome="djen")
    assert "peça com roteiro" in texto and "%run djen.py --oab" in texto
    assert "djen_lote" in _ferramenta(cliente, "ia", "coletores", nome="djen", roteiro="todos")
    assert "fora do Brasil" in _ferramenta(cliente, "ia", "coletores", roteiro="djen_lote")


def test_roteiro_pelo_mcp(cliente: Cliente) -> None:
    assert "Nenhum roteiro" in _ferramenta(cliente, "ia", "coletores", roteiro="todos")
    r = _ferramenta(cliente, "ia", "salvar_roteiro", nome="djen_lote", **ROTEIRO)
    assert "falta o curador aprovar" in r and "djen_caderno" in r


@pytest.mark.parametrize(
    "extra",
    [
        {"texto": "Rode assim:\n\nTOKEN = 'a8f3k2j9d0s7x6'\n"},
        {"titulo": "senha: 'Natal#2024x'"},
        {"coletores": ["Nome Ruim"]},
        {"texto": "curto"},
    ],
)
def test_roteiro_invalido(cliente: Cliente, extra: dict[str, Any]) -> None:
    r = _roteiro(cliente, "curador", **extra)
    assert r.status_code == 422 and "a8f3k2j9d0s7x6" not in r.text
