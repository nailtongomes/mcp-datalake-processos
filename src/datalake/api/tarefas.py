"""``proxima_tarefa`` e ``devolver_tarefa``: o ciclo de um agente que trabalha sozinho (D-178)."""

from __future__ import annotations

import random
import time
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .. import agentes_ia, atendimento, fiscal, pausas, pedidos, radar, tarefas
from ..agentes_ia import CAPTURAR, CONFERIDOS, FISCALIZAR
from ..pipeline import NaoEncontrado
from ..schema import limpos
from ..tarefas import FISCAL, FONTE, LEITURA, PARSER, PEDIDOS, PRECISA, Candidata
from .auth import Identidade, exigir
from .entradas import _SISTEMA
from .rotas.apoio import Contexto, auditar

PAUSA = "pausa:"
Chave = Annotated[str, Field(min_length=1, max_length=160)]
COMO = {
    PEDIDOS: [
        "Capture cada processo: use o comando do coletor ou os acessos conhecidos.",
        "Entregue com ingerir_bruto (página ou JSON) ou anexar_arquivo (PDF): o pedido fecha "
        "sozinho.",
        "Não deu? devolver_tarefa com os ids e o resultado, que decide o que acontece depois.",
    ],
    PARSER: [
        "Na sua máquina, na pasta ligada por /datalake.py ligar: uv run .datalake/datalake.py "
        "parsers baixar --grupo {grupo_id}, edite reparo/parser.py, e parsers testar e enviar.",
        "Sem terminal: escreva o parser, testar_script com um bruto_id de cada vez e "
        "propor_script com grupo_id e exemplos. O curador decide.",
        "Não dá para resolver? devolver_tarefa com a chave e o motivo.",
    ],
    FONTE: [
        "Compare o que as capturas trazem com o que o parser tira: ou o site mudou, ou a fonte "
        "deixou de informar.",
        "Na sua máquina: uv run .datalake/datalake.py parsers baixar --script {script}. Sem "
        "terminal: testar_script e propor_script.",
        "A fonte parou de informar mesmo? devolver_tarefa com a chave e o motivo.",
    ],
    LEITURA: [
        "Responda as perguntas pelos trechos, copiando a frase que sustenta cada valor.",
        "Devolva com classificar_processos e aplicar=true. Nada a dizer: sem_achados=true.",
    ],
    FISCAL: [
        "Leia o caderno. Depois compare campo a campo: o que o original diz, o que o parser leu "
        "e o que ficou na ficha. Desconfie também do que falta. O original veio cortado? Leia o "
        "resto com inspecionar_captura(entidade, bruto_id, sanitizar=false). Nada errado? Vá ao "
        "último passo.",
        "Achou um defeito que não está em ja_anotados: procure o mesmo na base inteira, com "
        "contar_processos, buscar_processos, o_que_falta ou o teste de regra, até ter um número.",
        "Anote com reportar_problema: o processo, o que esperava, o que veio, onde está no "
        "original, e em quantos processos o mesmo defeito aparece.",
        "Dá para corrigir em parser ou regra? consultar_script e testar_script, ou "
        "propor_regra_de_indicador; depois propor_script ou gravar=true. Só acrescenta: entra "
        "sozinha em 3 dias, se o dono não recusar. Muda um valor: espera o dono. É do código do "
        "serviço: o problema anotado basta.",
        "Encerre com devolver_tarefa: chave, resultado (certo ou defeito) e, em motivo, o que "
        "conferiu. No último do dia, reescreva o caderno: o que já olhou e descartou, e o que "
        "olhar amanhã.",
    ],
}


class ProximaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tipo: Literal["pedidos", "parser", "fonte", "leitura", "fiscal"] | None = None
    sistema: str | None = Field(
        default=None, pattern=_SISTEMA, description="só pedidos deste sistema"
    )
    n: int = Field(default=5, ge=1, le=50, description="pedidos ou processos por vez")
    exceto: list[Chave] = Field(
        default_factory=list, max_length=100, description="chaves que você não quer agora"
    )


class DevolverIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[int, Field(gt=0)]] = Field(
        default_factory=list, max_length=100, description="pedidos, com ``resultado``"
    )
    resultado: (
        Literal[
            "nao_encontrado",
            "sem_acesso",
            "inexistente",
            "erro",
            "fora_do_ar",
            "login_vencido",
            "devolvido",
            "certo",
            "defeito",
        ]
        | None
    ) = Field(default=None, description="dos ``ids``; certo e defeito, da ``chave`` do fiscal")
    chave: Chave | None = Field(
        default=None, description="tarefa de parser, fonte, leitura ou fiscal"
    )
    motivo: str | None = Field(default=None, max_length=1000)
    reabrir: list[Chave] = Field(
        default_factory=list,
        max_length=100,
        description="volta a oferecer: tarefa devolvida ou pausa:<sistema> que já funciona",
    )
    caderno: str | None = Field(
        default=None,
        max_length=fiscal.CADERNO_MAX,
        description="do fiscal: o caderno inteiro, reescrito; as versões anteriores ficam",
    )


def registrar(app: FastAPI, c: Contexto) -> None:
    servicos = c.servicos
    trabalhador = Depends(exigir("robo", "ia"))

    async def candidatas(
        conn: Any, corpo: ProximaIn, ident: Identidade, piorando: list[dict[str, Any]], agora: float
    ) -> list[Candidata]:
        """Na ordem em que valem. A que já é minha vem antes: é trabalho começado."""
        atende = ident.agente.atende if ident.agente else lambda *_: True
        quer = {
            t
            for t, permissao in PRECISA.items()
            if ident.pode(permissao) and (corpo.tipo in (None, t))
        }
        # Sempre há o que conferir: o token da equipe só recebe se pedir, ou a fila nunca acabaria.
        if corpo.tipo is None and not ident.agente:
            quer.discard(FISCAL)
        if corpo.sistema:
            quer &= {PEDIDOS}
        com, sem = await tarefas.de_pedidos(conn, atende, agora) if PEDIDOS in quer else ([], [])
        fora, minhas = await tarefas.ocupadas(conn, ident.quem, agora)
        de_codigo = [
            *(await tarefas.de_parser(conn, atende) if PARSER in quer else []),
            *(tarefas.de_fonte(piorando, atende) if FONTE in quer else []),
        ]
        de_codigo.sort(key=lambda t: t.chave not in minhas)
        todas = [*com, *de_codigo, *sem]
        if LEITURA in quer:
            todas.append(Candidata(LEITURA, "leitura", "textos que uma IA pode ler"))
        if FISCAL in quer:
            todas += await do_fiscal(conn, ident, atende, fora.union(corpo.exceto), minhas)
        return [
            t
            for t in todas
            if t.chave not in fora
            and t.chave not in corpo.exceto
            and (not corpo.sistema or t.dados.get("sistema") == corpo.sistema)
        ]

    async def do_fiscal(
        conn: Any, ident: Identidade, atende: Any, fora: set[str], minhas: set[str]
    ) -> list[Candidata]:
        """O processo que ele já tem na mão ou, dentro da meta do dia, mais um."""
        chave = next((k for k in sorted(minhas - fora) if k.startswith(f"{FISCAL}:")), None)
        if chave is None:
            a = ident.agente
            if a and await agentes_ia.restam(conn, a, CONFERIDOS) == 0:
                return []
            vez = await agentes_ia.gasto(conn, a, True) if a else random.randrange(3)  # noqa: S311
            achado = await fiscal.escolher(
                conn, vez, atende, {k.rpartition(":")[2] for k in fora if k.startswith(FISCAL)}
            )
            if achado is None:
                return []
            chave = ":".join((FISCAL, *achado))
        _, por, numero = chave.split(":", 2)
        return [Candidata(FISCAL, chave, fiscal.POR_QUE[por], {"numero": numero})]

    async def pacote(t: Candidata, corpo: ProximaIn, ident: Identidade) -> dict[str, Any] | None:
        """Pega a tarefa e junta tudo o que ela pede. ``None``: alguém chegou antes."""
        agora = time.time()
        if t.tipo == PEDIDOS:
            sistema = t.dados["sistema"]
            itens = await c.reservar(ident, sistema, corpo.n)
            return {"sistema": sistema, "pedidos": itens} if itens else None
        if t.tipo == LEITURA:
            async with servicos.db.leitura() as conn:
                fora, _ = await tarefas.ocupadas(conn, ident.quem, agora)
            for por in ("conflito", "falta", "nunca_lido"):
                r = await c.pendentes(por, None, "", corpo.n, True, exceto=_leituras(fora))
                if r["itens"]:
                    break
            else:
                return None
            chaves = [f"leitura:{i['numero']}" for i in r["itens"]]
        else:
            chaves = [t.chave]
        async with servicos.db.escrita() as conn:
            fora, minhas = await tarefas.ocupadas(conn, ident.quem, agora)
            if fora.intersection(chaves):
                return None
            if t.tipo == FISCAL and ident.agente and t.chave not in minhas:
                await agentes_ia.gastar(conn, ident.agente, CONFERIDOS)
            ate = await tarefas.pegar(conn, chaves, t.tipo, ident.quem, agora)
        if t.tipo == LEITURA:
            return {"por": por, "processos": r["itens"], "ate": ate}
        if t.tipo == FISCAL:
            numero = t.dados["numero"]
            async with servicos.db.leitura() as conn:
                try:
                    junto = await fiscal.pacote(conn, servicos.biblioteca, numero)
                except NaoEncontrado:  # o original saiu da base neste instante
                    return None
                caderno = await fiscal.caderno(conn, ident.quem)
                anotados = await fiscal.ja_anotados(conn)
            return {
                "numero": numero,
                "ate": ate,
                "caderno": caderno or "vazio: é o seu primeiro dia",
                "ja_anotados": anotados,
                **junto,
            }
        if t.tipo == PARSER:
            try:
                dados = await c.preparar_reparo(t.dados["grupo_id"], 0, ident)
            except NaoEncontrado:  # resolveu-se enquanto isso
                return None
            return {**dados, "dado": dados["tipo"], "tipo": t.tipo, "ate": ate}
        nome = t.dados["parsers"][0]
        p = limpos.c
        async with servicos.db.leitura() as conn:
            ids = await conn.scalars(
                select(p.bruto_id)
                .where(p.fonte == t.dados["fonte"], p.script == nome)
                .order_by(p.id.desc())
                .limit(3)
            )
            dados = await radar.pacote(conn, servicos.biblioteca, nome, list(ids))
        return {"fonte": t.dados["fonte"], "script": nome, "parser": dados, "ate": ate}

    def _leituras(chaves: set[str]) -> list[str]:
        return [k.removeprefix("leitura:") for k in chaves if k.startswith("leitura:")]

    @app.post("/v1/tarefas:proxima", tags=["robôs"])
    async def proxima_tarefa(corpo: ProximaIn, ident: Identidade = trabalhador) -> dict[str, Any]:
        """O trabalho mais útil de agora, só para quem chamou, com tudo o que ele pede junto.

        Pedidos de clientes vêm primeiro; depois parser quebrado, fonte que piorou, os outros
        pedidos e textos para ler. ``fiscal``: um processo para comparar com o original (D-324),
        até a meta do dia. Só vem o que o acesso permite. ``tarefa`` vazia: nada a fazer
        agora; ``pausas`` diz que fontes estão paradas e até quando."""
        if corpo.tipo and not ident.pode(PRECISA[corpo.tipo]):
            raise HTTPException(403, f"este acesso não faz tarefas de {corpo.tipo}")
        piorando = (
            await c.fontes_piorando()
            if ident.pode(PRECISA[FONTE]) and corpo.tipo in (None, FONTE)
            else []
        )
        agora = time.time()
        async with servicos.db.escrita() as conn:
            if ident.agente and await agentes_ia.restam(conn, ident.agente) == 0:
                raise agentes_ia.LimiteDoDia(
                    f"este agente já fez as {ident.agente.por_dia} de hoje. Volte amanhã ou peça "
                    "mais ao curador"
                )
            await pedidos.varrer(conn, agora)
            if ident.pode(CAPTURAR) and corpo.tipo in (None, PEDIDOS) and ident.papel != "curador":
                fontes = [corpo.sistema] if corpo.sistema else None
                fontes = fontes or list(ident.agente.fontes if ident.agente else ()) or ["*"]
                await atendimento.marcar(conn, fontes, ident.quem, agora=agora)
            lista = await candidatas(conn, corpo, ident, piorando, agora)
            paradas = await pausas.atuais(conn, agora) if ident.pode(CAPTURAR) else []
        saida: dict[str, Any] = {"tarefa": None}
        for t in lista:
            dados = await pacote(t, corpo, ident)
            if dados is None:
                continue
            troca = {"grupo_id": t.dados.get("grupo_id"), "script": dados.get("script")}
            saida["tarefa"] = {
                "tipo": t.tipo,
                "chave": t.chave,
                "por_que": t.por_que,
                "como": [passo.format(**troca) for passo in COMO[t.tipo]],
                **dados,
            }
            break
        if saida["tarefa"] is None and ident.agente and ident.pode(FISCALIZAR):
            saida["aviso"] = "a meta de hoje está feita, ou não há mais processo a conferir"
        if ident.agente:
            paradas = [p for p in paradas if ident.agente.atende(p["sistema"])]
        if paradas:
            saida["pausas"] = [{k: p[k] for k in ("sistema", "motivo", "ate")} for p in paradas]
        return saida

    @app.post("/v1/tarefas:devolver", tags=["robôs"])
    async def devolver_tarefa(corpo: DevolverIn, ident: Identidade = trabalhador) -> dict[str, Any]:
        """O que não deu para fazer, e por quê. O ``resultado`` decide o que acontece com o pedido:

        ``nao_encontrado`` passa ao próximo sistema; ``sem_acesso`` (segredo de justiça) e
        ``inexistente`` encerram e avisam o cliente; ``erro`` tenta de novo; ``fora_do_ar`` para a
        fonte e tenta mais tarde; ``login_vencido`` para a fonte até alguém renovar; ``devolvido``
        só devolve. Parser, fonte ou leitura: ``chave`` e ``motivo``; o curador vê e decide.
        Fiscal: ``chave``, ``resultado`` certo ou defeito e, em ``motivo``, o que conferiu;
        ``caderno`` vai junto ou sozinho."""
        conferido = corpo.resultado if corpo.resultado in (fiscal.CERTO, fiscal.DEFEITO) else None
        if conferido and (corpo.ids or not (corpo.chave or "").startswith(f"{FISCAL}:")):
            raise ValueError("certo e defeito são da tarefa de fiscal: mande a chave dela")
        if not conferido and bool(corpo.ids) != bool(corpo.resultado):
            raise ValueError("pedidos precisam dos ids e do resultado")
        if corpo.chave and not (corpo.motivo or "").strip():
            raise ValueError("diga o motivo: é o que o curador vai ler")
        if not (corpo.ids or corpo.chave or corpo.reabrir or corpo.caderno is not None):
            raise ValueError("informe ids, chave, caderno ou reabrir")
        if corpo.caderno is not None and not (ident.agente and ident.pode(FISCALIZAR)):
            raise HTTPException(403, "só o assento de fiscal tem caderno")
        if corpo.ids and not ident.pode(CAPTURAR):
            raise HTTPException(403, "este acesso não atende pedidos")
        fontes = [k.removeprefix(PAUSA) for k in corpo.reabrir if k.startswith(PAUSA)]
        outras = [k for k in corpo.reabrir if not k.startswith(PAUSA)]
        if outras and (ident.agente or ident.papel == "robo"):
            raise HTTPException(403, "quem volta a oferecer uma tarefa devolvida é o curador")
        if fontes and not ident.pode(CAPTURAR):
            raise HTTPException(403, "este acesso não atende pedidos")
        if ident.agente:
            for fonte in fontes:
                ident.agente.conferir_fonte(fonte)
        saida: dict[str, Any] = {}
        async with servicos.db.escrita() as conn:
            if corpo.ids:
                assert corpo.resultado is not None
                saida["pedidos"] = []
                for codigo in dict.fromkeys(corpo.ids):
                    try:
                        r = await pedidos.responder(
                            conn,
                            servicos.biblioteca,
                            codigo,
                            corpo.resultado,
                            None,
                            corpo.motivo,
                            ident.quem,
                            so_de=ident.quem,
                        )
                    except (LookupError, pedidos.EstadoInvalido) as exc:
                        r = {"id": codigo, "recusado": str(exc)}
                    saida["pedidos"].append(r)
            if corpo.chave:
                feita = (
                    await tarefas.concluir(conn, corpo.chave, ident.quem, time.time())
                    if conferido
                    else await tarefas.devolver(conn, corpo.chave, ident.quem, corpo.motivo or "")
                )
                if not feita:
                    raise HTTPException(409, "esta tarefa não está com você: o prazo venceu")
                saida["conferida" if conferido else "devolvida"] = corpo.chave
            if conferido:
                _, por, numero = (corpo.chave or "").split(":", 2)
                await fiscal.anotar(
                    conn, ident.quem, numero, por, conferido, (corpo.motivo or "").strip()
                )
                if ident.agente:
                    restam = await agentes_ia.restam(conn, ident.agente, CONFERIDOS)
                    saida["faltam_hoje"] = restam
            if corpo.caderno is not None:
                await fiscal.escrever(conn, ident.quem, corpo.caderno, ident.quem)
                saida["caderno"] = "guardado"
            if corpo.reabrir:
                n = await pausas.retomar(conn, fontes) if fontes else 0
                saida["reabertas"] = n + (await tarefas.reabrir(conn, outras) if outras else 0)
        if corpo.reabrir:
            await auditar(servicos, ident, "reabrir_tarefas", None, {"chaves": corpo.reabrir})
        if corpo.ids or fontes:
            servicos.sinal_pedidos.avisar()
        return saida
