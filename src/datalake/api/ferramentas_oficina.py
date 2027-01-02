"""Ferramentas MCP de quem captura e ajusta: coletores, roteiros, ensaio, pedidos com o comando
pronto e regras de indicador (D-121, D-125 a D-133). Cada uma só chama a rota da API (D-49)."""

from __future__ import annotations

import json
from typing import Any, Literal
from urllib.parse import quote

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp_types import CallToolResult
from pydantic import BaseModel, ConfigDict, Field

from .. import cotas, esteira, pausas
from ..coletores import Busca
from .declaracao import declarar
from .respostas import BASE
from .servidor_mcp import Api, Limite, erro, falha

CERCA = "````"
MAX_ROTEIRO = 12_000  # junto do coletor: o que passar é pedido pelo nome


class Regra(BaseModel):
    model_config = ConfigDict(extra="forbid")
    padrao: str = Field(description="expressão regular, sem acento e em minúsculas")
    valor: str | None = Field(default=None, description="vazio: só sim")
    definicao: str | None = Field(default=None, description="de valor novo: o que significa")
    ignorar: str | None = Field(default=None, description="se casar perto, não vale")
    em: list[str] | None = Field(default=None, description="movimentos, publicacoes")
    trecho: Literal["dispositivo"] | None = Field(default=None, description="só onde decide")
    ignorar_tipo: str | None = Field(default=None, description="tipo de documento em que não vale")
    apos: dict[str, str] | None = Field(
        default=None, description="{padrao, documento}: só depois desse andamento"
    )


class Captura(BaseModel):
    model_config = ConfigDict(extra="allow")
    fonte: str = Field(description="ex.: djen")
    entidade: str = Field(description="CNJ")
    tipo: str = Field(description="captura, publicacao, capa...")
    conteudo: Any = Field(default=None, description="a página ou o JSON, como veio")
    dados: dict[str, Any] | None = Field(
        default=None, description="ou, no lugar de conteudo: já no formato do schema do tipo"
    )


def _saude(s: dict[str, Any] | None) -> str:
    if not s:
        return "sem capturas nos últimos 7 dias"
    return f"7 dias: {s['capturas']} capturas, {s['nao_entendidas']} não entendidas"


def _versoes(versoes: list[dict[str, Any]]) -> str:
    partes = []
    for v in versoes[:8]:
        marca = "em uso" if v["em_uso"] else "recusada" if v["recusado"] else v["situacao"]
        partes.append(f"v{v['versao']} ({marca})")
    return ", ".join(partes)


def _mudancas(d: dict[str, Any]) -> str:
    linhas = [f"{d['nome']}: da v{d['de']} para a v{d['para']}"]
    linhas += [f"- {c['campo']}: {c['antes']!r} -> {c['depois']!r}" for c in d["ficha"]]
    if d["texto"]:
        linhas += ["", f"{CERCA}diff", d["texto"], CERCA]
    else:
        linhas.append("O texto é o mesmo.")
    return "\n".join(linhas)


def ensaio_em_texto(t: dict[str, Any]) -> str:
    linhas = [f"Ensaio: {t['entendidas']} de {t['total']} entendida(s). Nada foi gravado."]
    for i in t["itens"]:
        if i["entendida"]:
            traz = []
            for tipo, x in i["traz"].items():
                listas = [f"{n} {k}" for k, n in x.get("listas", {}).items()]
                traz.append(f"{tipo}: {', '.join([*listas, *x.get('campos', [])])}")
            quem = i.get("parser", "já no formato")
            linhas.append(f"- {i['chave']}: {quem} -> {'; '.join(traz) or 'sem dados'}")
        else:
            dica = f" ({i['dica']})" if i.get("dica") else ""
            linhas.append(f"- {i['chave']}: {i['motivo']}: {i.get('erro') or ''}{dica}")
    return "\n".join(linhas + [_previa(f) for f in t.get("fichas", [])])


def _curta(v: Any) -> Any:
    """Lista longa vira os três primeiros e a conta: a prévia é para conferir, não para ler."""
    if isinstance(v, dict):
        return {k: _curta(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_curta(x) for x in v[:3]] + ([f"e mais {len(v) - 3}"] if len(v) > 3 else [])
    return v[:300] + "…" if isinstance(v, str) and len(v) > 300 else v


def _previa(f: dict[str, Any]) -> str:
    base = {True: "já está na base", False: "novo na base", None: "só com o que você mandou"}
    linhas = [f"\nComo ficaria {f['numero']} ({base[f['ja_existia']]}):"]
    if f["ja_existia"]:
        linhas.append(f"Ganha: {', '.join(f['ganha']) or 'nenhum campo'}.")
        linhas += [
            f"Muda {k}: {m['antes']!r} -> {m['depois']!r}." for k, m in list(f["muda"].items())[:10]
        ]
    linhas.append(f"Ainda falta: {', '.join(f['falta']) or 'nada'}.")
    ficha = json.dumps(_curta(f["ficha"]), ensure_ascii=False)
    return "\n".join([*linhas, f"{CERCA}json", ficha, CERCA])


def _achado(a: dict[str, Any] | None) -> str:
    return f"{a['valor']} em {a.get('data')}: {a['evidencia'][:200]}" if a else "nada"


def _nos_casos(d: dict[str, Any]) -> list[str]:
    if not (c := d.get("casos")):
        return []
    linhas = [f"Nos processos que a IA já leu: acerta {c['acertou']} de {c['total']}."]
    for e in c["erros"][:5]:
        linhas.append(
            f"- {e['entidade']}: a IA leu {e['a_ia_leu']}, a regra diria "
            f"{e['a_regra_diria'] or 'nada'}: {e['trecho']}"
        )
    return linhas


def _medida(b: dict[str, Any]) -> str:
    linhas = [
        f"Em {b['fichas']} de {b['na_base']} ficha(s): "
        f"{b['com_indicador_hoje']} têm o indicador hoje, {b['com_indicador_depois']} teriam. "
        f"Ganham {b['ganham']}, perdem {b['perdem']}, mudam {b['mudam']}."
    ]
    for grupo, itens in b["exemplos"].items():
        for i in itens[:5]:
            linhas.append(
                f"- {grupo}: {i['entidade']}: {_achado(i['antes'])} -> {_achado(i['depois'])}"
            )
    return "\n".join(linhas)


def _num_servidor(c: dict[str, Any]) -> list[str]:
    """O pedido pronto para o shutup-and-run: a IA lê o coletor aqui e manda rodar lá (D-323). Sem
    segredo nenhum: quem tem os valores é quem pede."""
    base = BASE.get() or "https://SEU-DATALAKE"
    pedido = {
        "script_url": f"{base}/captura.py",
        "env": {
            "DATALAKE_URL": base,
            "DATALAKE_TOKEN": "<token de um robô>",
            "DATALAKE_FONTES": c["nome"],
            "DATALAKE_PROCESSOS": "<números, separados por espaço>",
            **{v: "<do dono>" for v in c["variaveis"]},
        },
        "timeout": 3600,
    }
    return [
        "Para rodar num servidor em vez desta máquina, com o shutup-and-run (run_script, ou POST "
        "/api/run), o pedido é este, com o que está entre <> trocado por quem o envia: "
        + json.dumps(pedido, ensure_ascii=False)
    ]


def registrar(servidor: MCPServer, api: Api) -> None:

    async def ler(ctx: Context, caminho: str, **filtros: Any) -> httpx.Response:
        params = {k: v for k, v in filtros.items() if v not in (None, "")}
        return (await api.chamar(ctx, "GET", caminho, params=params))[1]

    async def mandar(ctx: Context, metodo: str, caminho: str, dados: Any) -> httpx.Response:
        return (await api.chamar(ctx, metodo, caminho, json=dados))[1]

    # --- Coletores ------------------------------------------------------------------------

    @declarar(
        servidor,
        "leitura",
        "listar_coletores",
        "ver_coletor",
        "listar_roteiros",
        "ver_roteiro",
        perfis="curadoria parsers",
    )
    async def coletores(
        ctx: Context,
        nome: str | None = None,
        versao: int | None = None,
        comparar_com: int | None = None,
        roteiro: str | None = None,
    ) -> str | CallToolResult:
        """(robô, ia ou curador) Scripts que buscam dados em APIs públicas do CNJ (DataJud, DJEN) e
        nas privadas do dono, para você rodar na sua máquina: o serviço não os executa. Sem
        ``nome``, a lista; com ``nome``, o código, o comando, as variáveis que ele lê, as versões
        guardadas e os roteiros de uso. Com ``versao`` e ``comparar_com``, só o que mudou.
        ``roteiro``: o texto de um; ``"todos"``, a lista."""
        if roteiro is not None:
            return await _roteiros(ctx, None if roteiro == "todos" else roteiro, nome, versao)
        if nome is None:
            r = await ler(ctx, "/v1/coletores")
            if r.status_code != 200:
                return erro(r)
            linhas = []
            for c in r.json()["coletores"]:
                marcas = [c["origem"], "API " + c["acesso"]]
                if c["situacao"] == "rascunho":
                    marcas.append("só rascunho, sem revisão do curador")
                elif c.get("rascunho"):
                    marcas.append(f"há rascunho v{c['rascunho']}")
                if c["pecas"]:
                    marcas.append("traz " + ", ".join(c["pecas"]))
                if c["buscas"]:
                    marcas.append("busca por " + ", ".join(c["buscas"]))
                if (c["saude"] or {}).get("nao_entendidas"):
                    marcas.append(_saude(c["saude"]))
                linhas.append(
                    f"- {c['nome']} v{c['versao']} ({', '.join(marcas)}): {c['descricao']}"
                )
            return "\n".join([*linhas, "Peça um pelo nome para receber o código."])
        caminho = f"/v1/coletores/{quote(nome, safe='')}"
        if comparar_com is not None:
            if versao is None:
                return falha("Falta a versão nova.", "Mande versao e comparar_com.")
            r = await ler(ctx, f"{caminho}/diferencas", versao=versao, com=comparar_com)
            return _mudancas(r.json()) if r.status_code == 200 else erro(r)
        r = await ler(ctx, caminho, versao=versao)
        if r.status_code != 200:
            return erro(r)
        c = r.json()
        partes = [f"{c['nome']} v{c['versao']}: {c['descricao']}"]
        if c["situacao"] == "rascunho":
            partes.append("RASCUNHO: o curador ainda não reviu. Leia o código antes de rodar.")
        elif c["versao"] != c["versao_em_uso"]:
            partes.append(f"Atenção: está em uso a v{c['versao_em_uso']}, não esta.")
        partes.append(f"Salve como {c['arquivo']} e rode na sua máquina, não aqui.")
        if c["uso"]:
            partes.append(f"Uso: {c['uso']}")
        if c["variaveis"]:
            partes.append(
                f"Lê do ambiente ou do .env local: {', '.join(c['variaveis'])}. Se faltar alguma, "
                "peça ao dono que a ponha no .env; não peça o valor na conversa."
            )
        if c["versoes"]:
            partes.append(f"Versões: {_versoes(c['versoes'])}. {_saude(c['saude'])}.")
        partes.append(f"Melhorou o script? Devolva com salvar_coletor e versao_base={c['versao']}.")
        if "{numero" in (c["comando"] or "") and c["situacao"] != "rascunho":
            partes += _num_servidor(c)
        partes += ["", f"{CERCA}{c['linguagem']}", c["codigo"].rstrip("\n"), CERCA]
        sobra = MAX_ROTEIRO
        for t in c["roteiros"]:
            sobra -= len(t["texto"])
            if sobra >= 0:
                partes += ["", f"## Roteiro {t['nome']}: {t['titulo']}", "", t["texto"].strip()]
            else:
                partes.append(f"Há também o roteiro {t['nome']} ({t['titulo']}): peça com roteiro.")
        return "\n".join(partes)

    async def _roteiros(
        ctx: Context, nome: str | None, coletor: str | None, versao: int | None
    ) -> str | CallToolResult:
        """Como capturar na prática: exemplos, filtros que funcionam e cuidados de cada fonte."""
        if nome is not None:
            r = await ler(ctx, f"/v1/roteiros/{quote(nome, safe='')}", versao=versao)
            if r.status_code != 200:
                return erro(r)
            t = r.json()
            serve = f"Coletores: {', '.join(t['coletores'])}. " if t["coletores"] else ""
            aviso = "RASCUNHO, sem revisão do curador. " if t["situacao"] == "rascunho" else ""
            return (
                f"# {t['titulo']}\n{aviso}{serve}Versões: {_versoes(t['versoes'])}.\n\n{t['texto']}"
            )
        r = await ler(ctx, "/v1/roteiros", coletor=coletor)
        if r.status_code != 200:
            return erro(r)
        itens = r.json()["roteiros"]
        if not itens:
            return "Nenhum roteiro ainda. Guarde o que aprendeu com salvar_roteiro."
        return "\n".join(
            f"- {t['nome']} v{t['versao']}: {t['titulo']}"
            + (f" (coletores: {', '.join(t['coletores'])})" if t["coletores"] else "")
            + (" [só rascunho]" if t["situacao"] == "rascunho" else "")
            for t in itens
        )

    @declarar(servidor, "registro", "salvar_coletor", perfis="parsers")
    async def salvar_coletor(
        ctx: Context,
        nome: str,
        codigo: str,
        descricao: str,
        acesso: Literal["publica", "privada"],
        fonte: str | None = None,
        uso: str | None = None,
        arquivo: str | None = None,
        versao_base: int | None = None,
        pecas: list[str] | None = None,
        sistemas: list[str] | None = None,
        comando: str | None = None,
        buscas: dict[Busca, str] | None = None,
        amostra: list[Captura] | None = None,
    ) -> str | CallToolResult:
        """(ia ou curador) Guarda um script de obtenção de dados que você testou na sua máquina.
        Nome repetido vira versão nova: diga ``versao_base``, a versão de onde partiu, e o serviço
        recusa se já houver outra. Credencial sai do código e vem do ambiente
        (``os.environ["NOME"]``): código com segredo é recusado. ``amostra``: a saída do
        script, para saber se algum parser entende (não é gravada). ``pecas`` e ``comando`` (com
        {numero} ou {numeros} e, para receber as peças pedidas, {pecas}) ligam o script aos
        pedidos; ``buscas`` (comando com {valor} e {desde}), às vigias; CPF e nome são da parte.
        Salvo pela ia, fica em rascunho até o curador aprovar. O que não for informado fica como na
        versão anterior. Para começar, veja coletores(nome="modelo_privado")."""
        r = await mandar(
            ctx,
            "PUT",
            f"/v1/coletores/{quote(nome, safe='')}",
            {
                "codigo": codigo,
                "descricao": descricao,
                "acesso": acesso,
                "fonte": fonte,
                "uso": uso,
                "arquivo": arquivo,
                "versao_base": versao_base,
                "pecas": pecas,
                "sistemas": sistemas,
                "comando": comando,
                "buscas": buscas,
                "amostra": [i.model_dump(exclude_none=True) for i in amostra] if amostra else None,
            },
        )
        if r.status_code != 200:
            return erro(r)
        d = r.json()
        fim = (
            ""
            if d["situacao"] == "aprovado"
            else " Em rascunho: falta o curador aprovar. Enquanto isso, você já pode usá-la na sua "
            f"máquina: datalake.py coletar {d['nome']}@{d['versao']} NUMERO --enviar. O que ela "
            "trouxer mostra ao curador se está melhor."
        )
        if d["status"] == "sem_mudanca":
            texto = f"{d['nome']} v{d['versao']} já estava salvo assim.{fim}"
        else:
            lidas = f" Lê do ambiente: {', '.join(d['variaveis'])}." if d["variaveis"] else ""
            texto = f"{d['nome']} v{d['versao']} salvo.{lidas}{fim}"
        if d.get("aviso"):
            texto += f"\nAviso: {d['aviso']}."
        return f"{texto}\n{ensaio_em_texto(d['teste'])}" if d.get("teste") else texto

    @declarar(
        servidor,
        "decisao",
        "usar_coletor",
        "recusar_coletor",
        "usar_roteiro",
        "recusar_roteiro",
        "decidir_regras",
        "voltar_ao_pacote",
        perfis="parsers",
    )
    async def decidir_versao(
        ctx: Context,
        tipo: Literal["coletor", "roteiro", "regra"],
        nome: str,
        versao: int | None = None,
        acao: Literal["usar", "recusar", "voltar_ao_pacote"] = "usar",
    ) -> str | CallToolResult:
        """(curador) Põe em uso uma versão de coletor, roteiro ou regra de indicador: aprova o
        rascunho ou a proposta, ou volta a uma versão anterior. ``recusar`` tira da fila. Regra:
        ``nome`` é o indicador (desfecho), e ``voltar_ao_pacote`` desfaz a troca; as fichas são
        refeitas. Antes, veja o que mudou em coletores(nome, versao, comparar_com) ou em
        regras_de_indicador."""
        if tipo == "regra":
            return await _decidir_regra(ctx, nome, versao, acao)
        if acao == "voltar_ao_pacote" or versao is None:
            return falha("Falta a versão.", "Mande versao; voltar_ao_pacote é só de regra.")
        colecao = "coletores" if tipo == "coletor" else "roteiros"
        caminho = f"/v1/{colecao}/{quote(nome, safe='')}/{acao}"
        r = await mandar(ctx, "POST", caminho, {"versao": versao})
        if r.status_code != 200:
            return erro(r)
        if acao == "recusar":
            return f"Rascunho {nome} v{versao} recusado. O texto continua guardado."
        antes = r.json()["antes"]
        fim = f" Para desfazer: versao={antes}." if antes and antes != versao else ""
        return f"{nome} v{versao} está em uso.{fim}"

    async def _decidir_regra(
        ctx: Context, indicador: str, versao: int | None, acao: str
    ) -> str | CallToolResult:
        nome = quote(indicador, safe="")
        if acao == "voltar_ao_pacote":
            r = await mandar(ctx, "POST", f"/v1/indicadores/regras/{nome}/voltar-ao-pacote", {})
        else:
            r = await ler(ctx, f"/v1/indicadores/regras/{nome}")
            if r.status_code != 200:
                return erro(r)
            codigo = next((v["id"] for v in r.json()["versoes"] if v["versao"] == versao), None)
            if codigo is None:
                return falha("Versão desconhecida.", "Veja as versões em regras_de_indicador.")
            decisao = {"acao": "aprovar" if acao == "usar" else "recusar"}
            r = await mandar(ctx, "POST", f"/v1/indicadores/propostas/{codigo}/decidir", decisao)
        if r.status_code != 200:
            return erro(r)
        d = r.json()
        if d["estado"] == "recusada":
            return f"{indicador} v{versao} recusada."
        n = d["fichas_refeitas"]
        fichas = "as fichas ainda estão sendo refeitas" if n is None else f"{n} ficha(s) refeita(s)"
        onde = "do pacote" if d["estado"] == "pacote" else f"da v{d['versao']}"
        return f"{d['indicador']}: em uso as regras {onde}; {fichas}."

    @declarar(servidor, "leitura", "testar_captura", perfis="parsers")
    async def testar_captura(
        ctx: Context, itens: list[Captura], ficha: bool = True
    ) -> str | CallToolResult:
        """(robô, ia ou curador) Prévia, sem gravar nada: passa até 20 capturas pelo mesmo caminho
        de verdade, diz qual parser leu e o que tirou, e mostra como ficaria a ficha dos cinco
        primeiros processos: o que ganha, o que muda e o que falta. Vale também para ``dados`` que
        você já converteu. Use antes de enviar."""
        corpo = {"itens": [i.model_dump(exclude_none=True) for i in itens], "ficha": ficha}
        r = await mandar(ctx, "POST", "/v1/testes/captura", corpo)
        return ensaio_em_texto(r.json()) if r.status_code == 200 else erro(r)

    @declarar(servidor, "leitura", "o_que_capturar", perfis="curadoria parsers")
    async def capturas_pendentes(
        ctx: Context,
        sistema: str | None = None,
        peca: str | None = None,
        limite: Limite = 100,
        buscas: bool = False,
    ) -> str | CallToolResult:
        """(robô, ia ou curador) O que falta capturar: os pedidos em aberto e as buscas de vigia
        que venceram, já com o coletor e o comando, e as que se fazem à mão. ``buscas=true``: só as
        de vigia, como acervo. Para rodar tudo e entregar, na sua máquina, na pasta ligada por
        ``uv run <endereço do serviço>/datalake.py ligar``: ``uv run .datalake/datalake.py
        capturar`` (``--buscas``: só elas). O pedido fecha quando a captura chega."""
        filtros: dict[str, Any] = {"sistema": sistema, "peca": peca, "limite": limite}
        r = await ler(ctx, "/v1/pedidos/a-capturar", **({"buscas": "true"} if buscas else filtros))
        if r.status_code != 200:
            return erro(r)
        d = r.json()
        linhas = []
        paradas: dict[str, str] = {}
        for b in d["buscas"]:
            quem = f"Vigia {b['id']}, {b['busca']} {b['valor']} (etiqueta {b['etiqueta']})"
            if b["entrega"] == "acervo":
                quem += ", acervo inteiro"
            if b.get("pelo_nome"):
                quem += f", pelo nome {b['pelo_nome']}"
            if outras := [str(x["id"]) for x in b["tambem"]]:
                quem += f"; serve também à vigia {', '.join(outras)}"
            nome = b["coletor"]["nome"]
            if por_que := cotas.em_palavras(b["coletor"]):
                paradas[nome] = por_que
                linhas.append(f"\n{quem}: espera {nome}.")
                continue
            linhas.append(f"\n{quem}, com {nome} v{b['coletor']['versao']}:")
            linhas += [f"{CERCA}bash", b["comando"], CERCA]
        for b in d["buscas_a_mao"]:
            como = f"; como fazer: coletores(roteiro={b['roteiro']!r})" if b["roteiro"] else ""
            quanto = f"desde {b['desde']}" if b["desde"] else "a lista inteira"
            linhas.append(
                f"\nÀ mão: vigia {b['id']}, {b['busca']} {b['valor']} em {b['onde']}, "
                f"{quanto}{como}. Conte em registrar_busca(vigia={b['id']}, "
                f"onde={b['onde']!r}, numeros=[...]), também se não achar."
            )
        for b in d["buscas_sem_coletor"]:
            linhas.append(
                f"\nVigia {b['id']}, {b['busca']} {b['valor']}: nenhum coletor busca assim "
                f"(campo buscas.{b['campo']} em salvar_coletor)."
            )
        for g in d["grupos"]:
            if por_que := cotas.em_palavras(g["coletor"]):
                paradas[g["coletor"]["nome"]] = por_que
        if paradas:
            linhas[:0] = [
                "NÃO INSISTA: "
                + "; ".join(f"{n}: {p}" for n, p in paradas.items())
                + ". Avise a pessoa; o que é dessas fontes espera, sem se perder."
            ]
        if buscas:
            if d["buscas"]:
                como = "Rode todas de uma vez: `uv run .datalake/datalake.py capturar --buscas`."
                linhas.insert(0, como)
            return "\n".join(linhas) or "Nenhuma busca por fazer."
        if not d["total"]:
            return "\n".join(["Nenhum pedido de captura em aberto.", *linhas])
        linhas.append(f"{d['total']} pedido(s) em aberto; abaixo, os {d['lidos']} primeiros.")
        for g in d["grupos"]:
            c = g["coletor"]
            linhas.append(f"\n{c['nome']} v{c['versao']}: {len(g['pedidos'])} pedido(s)")
            if c["variaveis"]:
                linhas.append(f"Lê do .env: {', '.join(c['variaveis'])}")
            if c["nome"] in paradas:
                linhas.append(f"Parado: {paradas[c['nome']]}")
                if (c.get("parada") or {}).get("motivo") == pausas.LOGIN_VENCIDO:
                    linhas.append("Renovou? Rode só este, de teste; se der certo, a fonte volta:")
                    linhas += [f"{CERCA}bash", *g["comandos"][:1], CERCA]
                continue
            linhas += [f"{CERCA}bash", *g["comandos"], CERCA]
        if d["sem_coletor"]:
            linhas.append("\nSem coletor que diga trazer isto (campo pecas em salvar_coletor):")
        for s in d["sem_coletor"]:
            numeros = ", ".join(e["numero"] for e in s["exemplos"][:3])
            linhas.append(
                f"- {s['peca']} em {s['sistema'] or 'sem sistema'}: {s['total']} ({numeros})"
            )
        return "\n".join(linhas)

    # --- Roteiros -------------------------------------------------------------------------

    @declarar(servidor, "registro", "salvar_roteiro", perfis="parsers")
    async def salvar_roteiro(
        ctx: Context,
        nome: str,
        titulo: str,
        texto: str,
        coletores: list[str] | None = None,
        fonte: str | None = None,
        versao_base: int | None = None,
    ) -> str | CallToolResult:
        """(ia ou curador) Guarda em Markdown como usar um ou mais ``coletores``: comandos,
        células de Jupyter, filtros, limites e campos instáveis da fonte. Nome repetido vira
        versão nova (diga ``versao_base``). Sem senha nem token no texto. Salvo pela ia, fica em
        rascunho até o curador aprovar."""
        dados = {
            "titulo": titulo,
            "texto": texto,
            "coletores": coletores or [],
            "fonte": fonte,
            "versao_base": versao_base,
        }
        r = await mandar(ctx, "PUT", f"/v1/roteiros/{quote(nome, safe='')}", dados)
        if r.status_code != 200:
            return erro(r)
        d = r.json()
        partes = [f"Roteiro {nome} v{d['versao']} salvo."]
        if d["status"] == "sem_mudanca":
            partes = [f"Roteiro {nome} v{d['versao']} já estava salvo assim."]
        if d["situacao"] == "rascunho":
            partes.append("Em rascunho: falta o curador aprovar.")
        if soltos := d.get("coletores_desconhecidos"):
            partes.append(f"Ainda não há coletor chamado {', '.join(soltos)}.")
        if d.get("aviso"):
            partes.append(f"Aviso: {d['aviso']}.")
        return " ".join(partes)

    # --- Ajustes em produção --------------------------------------------------------------

    @declarar(
        servidor,
        "leitura",
        "listar_regras",
        "ver_regras",
        "sugestoes_de_regra",
        "andamentos_sem_regra",
        perfis="parsers",
    )
    async def regras_de_indicador(
        ctx: Context, indicador: str | None = None, da_ia: bool = False, sem_regra: bool = False
    ) -> str | CallToolResult:
        """(ia ou curador) As regras que tiram indicadores (desfecho, liminar, acordo...) dos
        textos. Sem ``indicador``, a lista; com ele, as regras em uso, as do pacote e o histórico
        com o código de cada proposta. ``da_ia=true``: o que a IA já leu do mesmo jeito em vários
        processos e pode virar regra, com os casos. ``sem_regra=true``: os andamentos mais comuns
        que nenhuma regra entende."""
        if sem_regra:
            r = await ler(ctx, "/v1/indicadores/sem-regra")
            if r.status_code != 200:
                return erro(r)
            d = r.json()
            return "\n".join(
                [
                    f"{d['sem_regra']} de {d['andamentos']} andamentos sem regra, em "
                    f"{d['fichas']} de {d['na_base']} ficha(s). Processos e exemplo de cada um:",
                    *(f"- {i['processos']}: {i['exemplo']}" for i in d["itens"]),
                ]
            )
        if da_ia:
            r = await ler(ctx, "/v1/indicadores/sugestoes")
            return r.text if r.status_code == 200 else erro(r)
        if indicador is None:
            r = await ler(ctx, "/v1/indicadores/regras")
            if r.status_code != 200:
                return erro(r)
            linhas = []
            for i in r.json()["indicadores"]:
                origem = f"produção v{i['versao']}" if i["origem"] == "producao" else "pacote"
                extra = f"; propostas {i['rascunhos']}" if i["rascunhos"] else ""
                extra += "".join(f"; atenção: {a}" for a in i["avisos"])
                linhas.append(f"- {i['indicador']}: {i['regras']} regra(s), {origem}{extra}")
            return "\n".join(linhas)
        r = await ler(ctx, f"/v1/indicadores/regras/{quote(indicador, safe='')}")
        return r.text if r.status_code == 200 else erro(r)

    @declarar(servidor, "registro", "testar_regras", "propor_regras", perfis="parsers")
    async def propor_regra_de_indicador(
        ctx: Context,
        indicador: str,
        regras: list[Regra] | None = None,
        da_ia: bool = False,
        motivo: str = "",
        escolha: Literal["recente", "ordem"] | None = None,
        texto: str | None = None,
        tipo_documento: str | None = None,
        numero: str | None = None,
        ultimas: int | None = None,
        gravar: bool = False,
    ) -> str | CallToolResult:
        """(ia ou curador) Testa e propõe as regras de um indicador. As ``regras`` substituem todas
        as dele: comece pelas que regras_de_indicador mostra. Por padrão só mede, sem gravar, em
        ``texto`` e nas ``ultimas`` fichas (300; ao gravar, a base toda): quem ganha, perde ou
        muda, e quantos casos lidos pela IA ela acerta. ``da_ia=true`` usa a regra que o serviço
        montou desses casos. Com ``gravar=true`` e ``motivo``, vira proposta para o curador.
        Limite as repetições: .{0,120}, nunca .*"""
        corpo: dict[str, Any] = {
            "regras": [x.model_dump(exclude_none=True) for x in regras or []],
            "da_ia": da_ia,
            "escolha": escolha,
        }
        if ultimas is not None:
            corpo["ultimas"] = ultimas
        caminho = f"/v1/indicadores/regras/{quote(indicador, safe='')}"
        if not gravar:
            corpo |= {"texto": texto, "tipo": tipo_documento, "numero": numero}
            r = await mandar(ctx, "POST", f"{caminho}/testar", corpo)
            if r.status_code != 200:
                return erro(r)
            d = r.json()
            partes = ["Teste, nada foi gravado."]
            if montadas := d.get("regras"):
                partes.append(f"Regras: {json.dumps(montadas, ensure_ascii=False)}")
            partes += _nos_casos(d)
            if t := d.get("texto"):
                partes.append(f"No texto: {_achado(t['antes'])} -> {_achado(t['depois'])}")
            if b := d.get("base"):
                partes.append(_medida(b))
            return "\n".join(partes)
        r = await mandar(ctx, "POST", caminho, {**corpo, "motivo": motivo or None})
        if r.status_code != 201:
            return erro(r)
        d = r.json()
        prazo = d["avaliacao"].get("esteira")
        return (
            f"Proposta {d['id']} ({indicador} v{d['versao']}) gravada: "
            + (
                esteira.em_palavras(prazo)
                if prazo
                else 'falta o curador decidir com decidir_versao(tipo="regra")'
            )
            + ".\n"
            + "\n".join([*_nos_casos(d["avaliacao"]), _medida(d["avaliacao"])])
        )
