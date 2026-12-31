// O relatório da carteira (D-338): quem é o cliente vem do campo, e nada fica guardado.
const POR_COLUNA = {"": "sem separar", tribunal: "por tribunal", classe: "por classe", orgao_julgador: "por vara", uf: "por estado", ano: "por ano do processo", magistrado_sentenca: "por quem sentenciou"};
const pct = (n) => (n == null ? '<span class="apagado">poucos casos</span>' : `${n}%`);
const linhasDaLista = (r) => r.itens.map((i) => `<div class="campo"><a href="#" data-abrir="${esc(i.numero)}">${esc(i.numero)}</a><div>${esc(i.motivo || i.fase || "")} <span class="apagado">${esc([i.tribunal, i.orgao_julgador, i.valor_causa != null ? emReais(i.valor_causa) : ""].filter(Boolean).join(" · "))}</span></div></div>`).join("");
const grupoAbrivel = (g, extra = "") => `<details class="lista" data-lista="${esc(g.lista)}"><summary><b>${g.processos}</b> ${esc(g.titulo)} <span class="apagado">${g.valor_causa ? emReais(g.valor_causa) : ""}${extra}</span></summary><div class="dentro"></div><button class="mini" data-planilha="${esc(g.lista)}">baixar planilha</button></details>`;
const tempoDe = (dias) => { if (dias == null) return "—"; if (dias < 60) return plural(dias, "dia", "dias"); const m = Math.round(dias / 30.44); return m < 24 ? `${m} meses` : `${(m / 12).toLocaleString("pt-BR", {maximumFractionDigits: 1})} anos`; };
// O que costuma acontecer onde a carteira está (D-340).
function oQueEsperarDaCarteira(e, minimo) {
  if (!e.etapas.length && !e.recursos.length) return `<p class="apagado">Ainda não há ${minimo} processos parecidos na base para comparar.</p>`;
  const depois = (g) => g.depois.map((d) => `${esc(d.etapa.toLowerCase())} ${d.pct}%`).join(", ") || "—";
  return `${e.demorando.processos ? grupoAbrivel({...e.demorando, lista: "demorando", titulo: "Na etapa há mais tempo que o comum"}) : ""}
    ${e.etapas.length ? `<div class="rola"><table><thead><tr><th>Onde</th><th>Etapa</th><th>Processos</th><th>Metade sai em até</th><th>3 de cada 4 em até</th><th>Depois costuma vir</th></tr></thead><tbody>${e.etapas.map((g) => `<tr><td>${esc(g.onde)} <span class="apagado">${plural(g.casos, "caso", "casos")}</span></td><td>${esc(g.etapa)}</td><td>${g.processos}</td><td>${tempoDe(g.metade_em_dias)}</td><td>${tempoDe(g.tres_quartos_em_dias)}</td><td>${depois(g)}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${e.recursos.map((x) => `<p>${esc(x.onde)}: o recurso mudou a sentença em <b>${x.muda_pct}%</b> de ${plural(x.casos, "caso", "casos")}.</p>`).join("")}
    <p class="apagado">Compara com todos os processos da base, e não só com os seus. É o que já aconteceu, e não um prazo.</p>`;
}
function desenharRelatorio(r, por) {
  if (!r.processos) return `<p class="aviso">Nenhum processo neste recorte com ${esc(r.em_nome_de.join(", "))}.${r.fora ? ` Há ${plural(r.fora, "processo", "processos")} sem essa pessoa: confira o número ou use “parte autora” ou “parte ré”.` : ""}</p>`;
  const a = r.aproveitamento; const c = r.recursos; const olhar = r.atencao.filter((g) => g.processos);
  const barra = a.decididos ? `<div class="barraPlacar" role="img" aria-label="${a.ganhou} ganhou, ${a.em_parte} em parte, ${a.perdeu} perdeu">${[["ganhou", "venceu"], ["em_parte", "metade"], ["perdeu", "perdeu"]].filter(([k]) => a[k]).map(([k, cor]) => `<i class="${cor}" style="flex:${a[k]}"></i>`).join("")}</div>
    <div class="numeros">${[["Ganhou", "ganhou"], ["Em parte", "em_parte"], ["Perdeu", "perdeu"]].map(([t, k]) => `<div>${t}<b>${a[k]}</b>${pct(a[k + "_pct"])}</div>`).join("")}</div>` : '<p class="apagado">Nenhum processo com resultado ainda.</p>';
  const colunas = por ? Object.keys(r.por[0]).slice(0, 1) : [];
  return `<p class="dito">${plural(r.processos, "processo", "processos")}, ${emReais(r.valor_causa)} em valor da causa</p>
    <div class="cartao"><h3>O que pede atenção</h3>${olhar.map((g) => grupoAbrivel(g)).join("") || '<p class="apagado">Nada agora.</p>'}</div>
    <div class="cartao"><h3>Como está indo</h3>${barra}${r.placar.filter((p) => p.processos).map((p) => grupoAbrivel(p, p.definitivos ? ` · ${p.definitivos} em definitivo` : "")).join("")}</div>
    ${c.julgados ? `<div class="cartao"><h3>Recursos</h3><p>De ${plural(c.julgados, "recurso julgado", "recursos julgados")}, <b>${c.mudaram}</b> ${c.mudaram === 1 ? "mudou" : "mudaram"} a sentença${c.mudaram_pct == null ? "" : ` (${c.mudaram_pct}%)`}.</p>${[["recurso_a_favor", "a favor", c.a_favor], ["recurso_contra", "contra", c.contra], ["recurso_a_conferir", "falta ler a decisão", c.a_conferir]].filter(([, , n]) => n).map(([lista, titulo, processos]) => grupoAbrivel({lista, titulo, processos})).join("")}</div>` : ""}
    <div class="cartao"><h3>O que esperar</h3>${oQueEsperarDaCarteira(r.esperar, r.minimo_para_percentual)}</div>
    ${por ? `<div class="cartao rola"><h3>${esc(POR_COLUNA[por][0].toUpperCase() + POR_COLUNA[por].slice(1))}</h3><table><thead><tr><th></th><th>Processos</th><th>Ganhou</th><th>Em parte</th><th>Perdeu</th><th>% ganhou</th></tr></thead><tbody>${r.por.map((g) => `<tr><td>${esc(g[colunas[0]] || "não informado")}</td><td>${g.processos}</td><td>${g.ganhou}</td><td>${g.em_parte}</td><td>${g.perdeu}</td><td>${pct(g.ganhou_pct)}</td></tr>`).join("")}</tbody></table></div>` : ""}
    <div class="cartao"><h3>Onde estão</h3><table><tbody>${r.fases.map((f) => `<tr><td>${esc(f.fase)}</td><td>${f.processos}</td><td>${emReais(f.valor_causa)}</td></tr>`).join("")}</tbody></table></div>
    ${r.avisos.length ? `<ul class="apagado">${r.avisos.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : ""}
    <p class="apagado">Percentual só aparece com ${r.minimo_para_percentual} casos ou mais. É o que já aconteceu nesta carteira, e não a chance do próximo.</p>`;
}

// Abas de Processos: início do cliente, o que falta, manter atualizado, vigiar, novidades e SQL.
Object.assign(OPERACAO, {
  // A porta de entrada do cliente: uma busca, os pedidos dele e o que mudou.
  async inicio() {
    const k = await api("/v1/carteira");
    if (painel !== "inicio") return; // já é outra aba
    op(`<form class="buscaInicio" id="busca"><input id="buscaTexto" placeholder="Número do processo, nome, CPF ou CNPJ" aria-label="Buscar processo" autocomplete="off"><button class="primario">Buscar</button></form>
      <div class="numeros"><div>${k.geral ? "processos na base" : "processos na carteira"}<b>${k.processos}</b></div><div>etiquetas<b>${k.etiquetas.length || (k.geral ? "todas" : 0)}</b></div><div>pedidos de captura<b>${{direto: "direto", revisar: "com revisão", nao: "não"}[eu.pedidos] || "com revisão"}</b></div></div>
      <div class="cartao"><h3>Meus pedidos</h3><div id="iPedidos" class="apagado">Carregando…</div></div>
      <div class="cartao"><h3>Audiências nos próximos 30 dias</h3><div id="iAudiencias">Carregando…</div></div>
      <div class="cartao"><h3>Intimações com prazo em 15 dias</h3><div id="iPrazos" class="apagado">Carregando…</div></div>
      <div class="cartao"><h3>O que mudou em 7 dias</h3><div id="iMudou" class="apagado">Carregando…</div></div>
      ${k.etiquetas.length > 1 ? `<div class="cartao"><h3>Por etiqueta</h3>${k.etiquetas.map((e) => `<button class="mini" data-ir="${esc(e.etiqueta)}">${esc(e.etiqueta)} · ${e.processos}</button>`).join(" ")}</div>` : ""}
      <p><a href="/conectar" target="_blank"><b>Conectar meu agente de IA</b></a> <span class="apagado">Claude, ChatGPT, Grok, Muse, n8n e outros, ou o seu sistema.</span></p>`);
    $("busca").onsubmit = (ev) => { ev.preventDefault(); procurar($("buscaTexto").value.trim()).catch(erro); };
    $("painelOp").onclick = (ev) => {
      const a = ev.target.closest("[data-abrir]"); if (a) { ev.preventDefault(); return abrir(a.dataset.abrir); }
      const ir = ev.target.closest("[data-ir]"); if (ir) { $("etiqueta").value = ir.dataset.ir; trocar("base"); }
      if (ev.target.dataset.aba) trocar(ev.target.dataset.aba);
    };
    const [pedidos, mudou, prazos, agenda] = await Promise.all([api("/v1/solicitacoes?recentes=true"), api("/v1/eventos/resumo?horas=168&limite=5"), api("/v1/intimacoes?limite=5"), api("/v1/audiencias?limite=5")]);
    if (!$("iPedidos")) return;
    const porNumero = new Map();
    for (const i of pedidos.itens) porNumero.set(i.numero, [...(porNumero.get(i.numero) || []), i]);
    $("iPedidos").innerHTML = [...porNumero].slice(0, 6).map(([n, itens]) => `<div class="campo"><a href="#" data-abrir="${esc(n)}">${esc(n)}</a><div>${itens.map((i) => `<span class="chip ${COR[i.situacao] || ""}" title="${esc((i.motivo || "") + costuma(i))}">${esc(PECAS[i.peca] || i.peca || "captura")}: ${SITUACAO[i.situacao]}</span>`).join("")}</div></div>`).join("") + (porNumero.size > 6 ? '<button class="mini" data-aba="solicitacoes">ver todos</button>' : "")
      || (podePedir() ? "Nenhum pedido ainda. Busque um número: se não estiver aqui, dá para pedir na hora." : "Este acesso não faz pedidos.");
    $("iMudou").innerHTML = diaEmGrupos(mudou, 5);
    $("iMudou").classList.remove("apagado");
    await emPaginas($("iAudiencias"), seguindo("/v1/audiencias?limite=5"), listaDeAudiencias, {pagina: agenda});
    await emPaginas($("iPrazos"), seguindo("/v1/intimacoes?limite=5"), listaDeIntimacoes, {pagina: prazos}); $("iPrazos").classList.remove("apagado"); $("iPrazos").title = AVISO_PRAZO;
  },

  async relatorio() {
    op(`<h2>Relatório</h2><p class="apagado">O que pede atenção e como a carteira está indo, do lado de quem você disser. Nada do que você escrever aqui fica guardado.</p>
      <form class="bloco" id="rlForm"><label>Em nome de <input id="rlQuem" placeholder="CPF, CNPJ, OAB, parte autora ou parte ré" size="38" required autocomplete="off"></label>
        <label>Etiqueta <input id="rlEtiqueta" list="etiquetasConhecidas" placeholder="todas" size="18"></label>
        <label>Separar <select id="rlPor">${Object.entries(POR_COLUNA).map(([k, t]) => `<option value="${k}">${t}</option>`).join("")}</select></label>
        <label>Muito tempo é <input id="rlDias" type="number" min="1" max="3650" value="180" style="width:80px"> dias</label><button class="primario">Ver</button></form>
      <p class="apagado">Vários: separe com ponto e vírgula. Os 8 primeiros dígitos do CNPJ trazem também as filiais.</p><div id="rlSaida"></div>`);
    let pedido = null; // o que está na tela, e não o que o formulário virou depois
    const rota = (mais) => "/v1/analises/carteira?" + new URLSearchParams({...pedido, ...mais});
    $("rlForm").onsubmit = async (ev) => {
      ev.preventDefault(); erro();
      const por = $("rlPor").value; const etiqueta = $("rlEtiqueta").value.trim();
      pedido = {em_nome_de: $("rlQuem").value.trim(), dias: $("rlDias").value || 180, ...(etiqueta ? {etiqueta} : {})};
      $("rlSaida").innerHTML = '<p class="apagado">Contando…</p>';
      try { const r = await api(rota(por ? {por} : {})); if ($("rlSaida")) $("rlSaida").innerHTML = desenharRelatorio(r, por); } catch (e) { $("rlSaida").innerHTML = ""; erro(e); }
    };
    $("rlSaida").addEventListener("toggle", (ev) => {
      const d = ev.target; if (!d.open || !d.dataset.lista || d.dataset.lida) return;
      d.dataset.lida = "1"; emPaginas(d.querySelector(".dentro"), seguindo(rota({lista: d.dataset.lista, limite: 10})), linhasDaLista).catch((e) => { delete d.dataset.lida; erro(e); });
    }, true);
    $("painelOp").onclick = async (ev) => {
      const a = ev.target.closest("[data-abrir]"); if (a) { ev.preventDefault(); return abrir(a.dataset.abrir); }
      const lista = ev.target.dataset.planilha; if (!lista) return;
      try { erro("gerando planilha…"); await baixar(rota({lista, formato: "csv"}), `carteira-${lista}.csv`); erro(); } catch (e) { erro(e); }
    };
    $("rlQuem").focus();
  },

  async faltas() {
    op(`<h2>O que falta</h2><p class="apagado">Dados essenciais ausentes, e em quantos processos ainda há uma fonte não consultada que pode trazê-los.</p>
      <div class="filtros"><input id="ftEtiqueta" list="etiquetasConhecidas" placeholder="etiqueta (vazio: a base toda)" size="28"><button id="ftVer">Ver</button></div><div id="ftLista"></div><div id="ftCortadas"></div>`);
    const carregar = async () => {
      const etiqueta = $("ftEtiqueta").value.trim();
      const cortadas = seguindo("/v1/qualidade/conferencia?limite=20" + (etiqueta ? "&etiqueta=" + encodeURIComponent(etiqueta) : ""));
      const c = await api(cortadas(null));
      $("ftCortadas").innerHTML = `<h3>Capturas cortadas</h3><p class="apagado">Outra fonte do mesmo processo mostra andamentos que faltam nesta, em sequência.</p>` + (c.total ? `<p>${Object.entries(c.fontes).map(([f, n]) => `<button class="mini" data-cortada="${esc(f)}">pedir de novo a ${esc(f)} (${n})</button>`).join(" ")}</p><div id="ftFichas"></div>` : '<p class="apagado">Nenhuma: onde há duas fontes, elas batem.</p>');
      if (c.total) await emPaginas($("ftFichas"), cortadas, (r) => r.itens.map((i) => `<div class="campo"><a href="#" data-abrir="${esc(i.numero)}">${esc(i.numero)}</a><div>${esc(i.resumo)}</div></div>`).join(""), {pagina: c});
      const f = await api("/v1/faltas" + (etiqueta ? "?etiqueta=" + encodeURIComponent(etiqueta) : ""));
      $("ftLista").innerHTML = `<p>${f.processos} processo(s) · ${f.minimas} só com o número ou pouco mais</p>
        <table><thead><tr><th>Dado</th><th>Sem ele</th><th>Vale pedir</th><th></th></tr></thead><tbody>${f.itens.map((i) => `<tr><td>${esc(i.o_que)}</td><td>${i.processos}</td><td>${i.da_para_pedir}</td>
          <td>${i.processos ? `<button class="mini" data-ver="${i.codigo}">ver</button> ` : ""}${i.da_para_pedir ? `<button class="mini" data-pedir="${i.codigo}">pedir</button>` : ""}</td></tr>`).join("")}</tbody></table>`;
    };
    $("ftVer").onclick = () => carregar().catch(erro);
    $("painelOp").onclick = async (ev) => {
      const { ver, pedir, cortada, abrir: numero } = ev.target.dataset; const etiqueta = $("ftEtiqueta").value.trim();
      if (numero) { ev.preventDefault(); return abrir(numero); }
      if (ver) { $("falta").value = ver; $("maisFiltros").open = true; $("etiqueta").value = etiqueta; return trocar("base"); }
      if (!pedir && !cortada) return;
      erro();
      try {
        const corpo = cortada ? {incompletas: cortada, etiqueta: etiqueta || null, lote: "cortada-" + cortada} : {falta: pedir, etiqueta: etiqueta || null, lote: "falta-" + pedir.replaceAll("_", "-")};
        const s = await enviar("/v1/pedidos:lote", {...corpo, simular: true});
        if (!s.criados) return det(`<p>Nada a pedir: ${s.ja_abertos} já estão na fila.</p>`);
        if (!confirm(`Pedir aos robôs ${s.criados} captura(s)?`)) return;
        const r = await enviar("/v1/pedidos:lote", corpo);
        det(`<p>${r.criados} pedido(s) na fila; ${r.ja_abertos} já estavam.</p>`);
      } catch (e) { erro(e); }
    };
    await carregar();
  },

  async manter() {
    const { itens } = await api("/v1/acompanhamentos");
    if (painel !== "manter") return; // já é outra aba
    op(`<h2>Manter atualizado</h2><p class="apagado">Nova captura a cada tantos dias. O que já está em dia não é pedido de novo, e o que alguém pedir passa na frente.</p>
      <form class="bloco" id="mnForm"><input id="mnAlvo" list="etiquetasConhecidas" placeholder="etiqueta ou número do processo" size="30" required>
        <label>a cada <input id="mnDias" type="number" min="1" max="365" value="30" style="width:70px"> dias</label>
        <label><input type="checkbox" id="mnPeticao"> petição inicial também</label><button class="primario">Ativar</button></form>
      ${itens.length ? `<table><thead><tr><th>Alvo</th><th>A cada</th><th>Processos</th><th>Pedidos por dia</th><th>Última volta</th><th></th></tr></thead><tbody>${itens.map((i) => `<tr><td>${esc(i.etiqueta || i.numero)}<div class="apagado">${i.pecas.map((p) => esc(PECAS[p] || p)).join(", ")}</div></td><td>${i.dias} dias</td><td>${i.processos}</td><td>${fmt(i.pedidos_por_dia)}</td>
        <td class="apagado">${i.ultima_em ? `${data(i.ultima_em)} · ${i.ultimos_pedidos} pedido(s)` : "ainda não"}</td><td><button class="mini" data-parar="${i.id}">parar</button></td></tr>`).join("")}</tbody></table>` : '<p class="apagado">Nenhuma regra ainda.</p>'}`);
    $("mnForm").onsubmit = async (ev) => {
      ev.preventDefault(); erro();
      const alvo = $("mnAlvo").value.trim();
      const corpo = {[/^[\d.\-\s]+$/.test(alvo) ? "numero" : "etiqueta"]: alvo, dias: Number($("mnDias").value), pecas: ["dados", ...($("mnPeticao").checked ? ["peticao_inicial"] : [])]};
      try {
        const s = await enviar("/v1/acompanhamentos", {...corpo, simular: true}, "PUT");
        if (!confirm(`${s.processos} processo(s) a cada ${s.dias} dias: cerca de ${fmt(s.pedidos_por_dia)} pedidos por dia aos robôs.${s.arquivados ? ` ${s.arquivados} arquivado(s) em definitivo: a cada 180 dias.` : ""} Ativar?`)) return;
        await enviar("/v1/acompanhamentos", corpo, "PUT"); trocar("manter");
      } catch (e) { erro(e); }
    };
    $("painelOp").onclick = async (ev) => {
      const id = ev.target.dataset.parar; if (!id || !confirm("Parar de atualizar? O que já está na fila continua.")) return;
      try { await api("/v1/acompanhamentos/" + id, {method: "DELETE"}); trocar("manter"); } catch (e) { erro(e); }
    };
  },

  async vigias() {
    const { itens } = await api("/v1/vigias");
    const cliente = eu.papel === "leitor", curador = eu.papel === "curador";
    const rotulo = !cliente || new Set(itens.map((v) => v.etiqueta)).size > 1; // uma só: não ocupa a tela do celular
    const feitas = (v) => cliente ? `${v.ultima_em ? data(v.ultima_em) : "ainda não"}<br>${v.trazidos} processo(s) trazidos` : Object.entries(v.buscas).map(([c, b]) => `${esc(c)} · ${data(b.em)}: ${b.achados} processo(s), ${b.novos} novo(s)`).join("<br>") || "ainda não";
    if (painel !== "vigias") return; // já é outra aba
    op(`<h2>Vigiar</h2><p class="apagado">Acompanhe uma OAB, CPF, CNPJ ou nome. ${cliente ? "Processo novo entra na sua carteira e aparece em Novidades. Há um limite de vigias: as que passarem esperam a aprovação de quem forneceu o acesso." : "A busca entra no que falta capturar, e todo processo achado ganha a etiqueta. Quem busca é o script na sua máquina."}</p>
      <form class="bloco" id="vgForm" ${cliente && eu.solicitar === false ? "hidden" : ""}><input id="vgAlvo" placeholder="RN1234, CPF, CNPJ ou nome" size="30" required>
        <select id="vgPapel" aria-label="De quem é o CPF ou o nome"><option value="">da parte</option><option value="representante:">do advogado ou representante</option></select>
        <input id="vgEtiqueta" list="etiquetasConhecidas" placeholder="${cliente ? "etiqueta, se tiver mais de uma" : "etiqueta"}" ${cliente ? "" : "required"}>
        <label>a cada <input id="vgDias" type="number" min="1" max="90" value="1" style="width:60px"> dia(s)</label>
        <label>desde <input id="vgDesde" type="date"></label><button class="primario">Vigiar</button></form>
      ${itens.length ? `<table><thead><tr><th>Quem</th>${rotulo ? "<th>Etiqueta</th>" : ""}<th>A cada</th><th>Última busca</th><th></th></tr></thead><tbody>${itens.map((v) => `<tr><td>${esc(v.valor)}<div class="apagado">${esc(v.busca)}</div></td>${rotulo ? `<td>${esc(v.etiqueta)}${v.cliente ? `<div class="apagado">cliente ${esc(v.cliente)}</div>` : ""}</td>` : ""}<td>${v.dias} dia(s)</td>
        <td class="apagado">${v.estado === "em_analise" ? `<span class="chip conflito">espera aprovação</span> ${esc(v.motivo || "")}<br>` : v.estado === "recusada" ? `<span class="chip conflito">recusada</span> ${esc(v.motivo || "")}<br>` : ""}${feitas(v)}${v.atrasada && !cliente ? "<br><b>atrasada</b>" : ""}${(cliente ? v.busca_automatica : v.coletores.length) ? "" : `<br><b>${cliente ? "sem busca automática ainda: pode demorar" : "nenhum coletor sabe buscar isto"}</b>`}</td>
        <td>${v.cliente && curador && v.estado !== "ativa" ? `<button class="mini primario" data-aprovar="${v.id}">aprovar</button> ` : ""}${v.cliente && curador && v.estado === "em_analise" ? `<button class="mini" data-recusar="${v.id}">recusar</button> ` : ""}${v.estado === "recusada" && cliente ? "" : `<button class="mini" data-parar="${v.id}">parar</button>`}</td></tr>`).join("")}</tbody></table>` : '<p class="apagado">Ninguém vigiado ainda.</p>'}`);
    $("vgForm").onsubmit = async (ev) => {
      ev.preventDefault(); erro();
      try {
        await enviar("/v1/vigias", {alvo: $("vgPapel").value + $("vgAlvo").value.trim(), etiqueta: $("vgEtiqueta").value.trim() || null, dias: Number($("vgDias").value), desde: $("vgDesde").value || null}, "PUT");
        trocar("vigias");
      } catch (e) { erro(e); }
    };
    $("painelOp").onclick = async (ev) => {
      const { aprovar, recusar } = ev.target.dataset;
      if (aprovar || recusar) {
        const motivo = recusar ? prompt("Motivo, que o cliente vai ler (opcional):", "") : null;
        if (recusar && motivo === null) return;
        try { await enviar(`/v1/vigias/${aprovar || recusar}/decidir`, {acao: aprovar ? "aprovar" : "recusar", motivo: motivo || null}); trocar("vigias"); } catch (e) { erro(e); }
        return;
      }
      const id = ev.target.dataset.parar; if (!id || !confirm("Parar de vigiar? Os processos achados continuam, com a etiqueta.")) return;
      try { await api("/v1/vigias/" + id, {method: "DELETE"}); trocar("vigias"); } catch (e) { erro(e); }
    };
  },

  async eventos() {
    op(`<div class="cartao"><h3>Resumo <select id="evPeriodo" aria-label="Período"><option value="24">das últimas 24 horas</option><option value="168">dos últimos 7 dias</option><option value="720">dos últimos 30 dias</option></select></h3><div id="evResumo" class="apagado">Carregando…</div></div>
      <div class="cartao"><h3>Audiências <select id="evAgenda" aria-label="Período"><option value="30">dos próximos 30 dias</option><option value="7">dos próximos 7 dias</option><option value="180">dos próximos 6 meses</option></select></h3><div id="evAudiencias">Carregando…</div></div>
      <div class="cartao"><h3>Intimações com prazo <select id="evDias" aria-label="Período"><option value="15">dos últimos 15 dias</option><option value="30">dos últimos 30 dias</option><option value="90">dos últimos 90 dias</option></select></h3><p class="apagado">${AVISO_PRAZO}</p><div id="evPrazos">Carregando…</div></div>
      <h3>Tudo, em ordem</h3><div class="filtros"><select id="evTipo"><option value="">tudo</option>${Object.entries(EVENTO).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select><input id="evEntidade" placeholder="CNJ" size="24"><input id="evEtiqueta" placeholder="etiqueta" size="14">
      <button id="evBuscar">Filtrar</button></div><table><thead><tr><th>#</th><th>Quando</th><th>Tipo</th><th>Alvo</th></tr></thead><tbody id="evLista"></tbody></table><p><button class="mini" id="evMais" hidden>mais antigos</button></p>`);
    let itens = [], proximo = null, p = null;
    const carregar = async (depois) => { // continuar usa o filtro da lista na tela, não o que está sendo digitado
      if (depois) p.set("depois_de", depois); else p = new URLSearchParams({recentes: "true", limite: "100"});
      if (!depois) for (const [id, k] of [["evTipo", "tipo"], ["evEntidade", "entidade"], ["evEtiqueta", "etiqueta"]]) if ($(id).value.trim()) p.set(k, $(id).value.trim());
      const r = await api("/v1/eventos?" + p);
      itens = depois ? [...itens, ...r.itens] : r.itens; proximo = r.proximo; $("evMais").hidden = !proximo;
      $("evLista").innerHTML = itens.map((e, i) => `<tr class="linha" data-ev="${i}"><td>${e.id}</td><td class="apagado">${data(e.quando)}</td><td><span class="chip" title="${esc(e.tipo)}">${esc(EVENTO[e.tipo] || e.tipo)}</span></td><td>${esc(e.entidade || e.pessoa || "")}</td></tr>`).join("") || `<tr><td colspan="4" class="apagado">Nada novo.</td></tr>`;
    };
    $("evBuscar").onclick = () => carregar().catch(erro);
    $("evMais").onclick = () => carregar(proximo).catch(erro);
    $("evLista").onclick = (ev) => { const tr = ev.target.closest("[data-ev]"); if (tr) { const e = itens[+tr.dataset.ev]; det(`<div class="cartao"><h3>${esc(EVENTO[e.tipo] || e.tipo)} · ${data(e.quando)}</h3>${e.entidade ? `<p><a href="#" data-abrir="${esc(e.entidade)}">abrir ${esc(e.entidade)}</a></p>` : ""}${json(e.detalhes)}</div>`); } };
    const resumir = async () => { const alvo = $("evResumo"); const dia = await api("/v1/eventos/resumo?limite=20&horas=" + $("evPeriodo").value); alvo.innerHTML = diaEmGrupos(dia, 20); alvo.classList.remove("apagado"); };
    $("evPeriodo").onchange = () => resumir().catch(erro);
    const intimar = async () => { await emPaginas($("evPrazos"), seguindo("/v1/intimacoes?limite=20&dias=" + $("evDias").value), listaDeIntimacoes); };
    $("evDias").onchange = () => intimar().catch(erro);
    const agendar = async () => { await emPaginas($("evAudiencias"), seguindo("/v1/audiencias?limite=20&dias=" + $("evAgenda").value), listaDeAudiencias); };
    $("evAgenda").onchange = () => agendar().catch(erro);
    $("evResumo").onclick = $("evPrazos").onclick = $("evAudiencias").onclick = (ev) => { const a = ev.target.closest("[data-abrir]"); if (a) { ev.preventDefault(); abrir(a.dataset.abrir); } };
    await Promise.all([carregar(), resumir(), intimar(), agendar()]);
  },

  async sql() {
    const e = await api("/v1/consultas/esquema");
    if (painel !== "sql") return; // já é outra aba
    op(`${e.permitido ? "" : `<p id="erro">Este token não tem permissão de consulta SQL (DATALAKE_CONSULTA_SQL).</p>`}
      <div class="filtros"><select id="sqlExemplo"><option value="">exemplos…</option>${e.exemplos.map((x, i) => `<option value="${i}">${esc(x.slice(0, 70))}</option>`).join("")}</select>
        <span class="apagado">limite ${e.limites.linhas} linhas · ${e.limites.segundos}s · só SELECT nas visões</span></div>
      <textarea id="sqlTexto" class="sql" spellcheck="false" placeholder="SELECT tribunal, count(*) FROM processos GROUP BY 1 ORDER BY 2 DESC">${esc(localStorage.getItem("datalake-sql") || "")}</textarea>
      <div class="filtros" style="margin-top:6px"><button class="primario" id="sqlRodar">Executar (Ctrl+Enter)</button><button id="sqlCsv">Baixar CSV</button><span class="apagado" id="sqlInfo"></span></div>
      <div style="overflow:auto"><table class="resultado"><thead id="sqlCab"></thead><tbody id="sqlLinhas"></tbody></table></div>`);
    det(`<div class="cartao"><h3>Visões</h3>${Object.entries(e.visoes).map(([nome, v]) => `<details><summary><b>${esc(nome)}</b> <span class="apagado">${esc(v.descricao)}</span></summary><table>${Object.entries(v.colunas).map(([c, d]) => `<tr><td><code>${esc(c)}</code></td><td class="apagado">${esc(d)}</td></tr>`).join("")}</table></details>`).join("")}</div>
      <div class="cartao"><h3>Funções aceitas</h3><p class="apagado">${e.funcoes.map(esc).join(" · ")}</p></div><div id="sqlLentas"></div>`);
    api("/v1/consultas/lentas").then((l) => {
      $("sqlLentas").innerHTML = `<div class="cartao"><h3>Mais lentas (7 dias) · p95 ${l.p95_ms ?? "–"} ms · ${l.estouradas} estouraram o tempo</h3>${l.itens.map((i) =>
        `<div class="campo"><span>${i.ms} ms · ${esc(i.quem)}</span><code class="apagado" title="clique para usar" data-sql="${esc(i.sql)}" style="cursor:pointer">${esc(i.sql.slice(0, 160))}</code></div>`).join("") || `<p class="apagado">nenhuma consulta ainda</p>`}</div>`;
      $("sqlLentas").onclick = (ev) => { const c = ev.target.closest("[data-sql]"); if (c) $("sqlTexto").value = c.dataset.sql; };
    }).catch(() => { /* só curador */ });
    $("sqlExemplo").onchange = (ev) => { if (ev.target.value !== "") $("sqlTexto").value = e.exemplos[+ev.target.value]; };
    const rodar = async () => {
      const sql = $("sqlTexto").value.trim(); if (!sql) return; localStorage.setItem("datalake-sql", sql); erro(); $("sqlInfo").textContent = "executando…";
      try {
        const r = await enviar("/v1/consultas:sql", {sql, limite: 1000});
        $("sqlCab").innerHTML = `<tr>${r.colunas.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
        $("sqlLinhas").innerHTML = r.linhas.map((l) => `<tr>${l.map((v) => `<td title="${esc(fmt(v))}">${esc(fmt(v))}</td>`).join("")}</tr>`).join("");
        $("sqlInfo").textContent = `${r.total} linha(s)${r.truncado ? " (cortado: use o CSV ou LIMIT)" : ""} · ${r.ms} ms`;
      } catch (err) { $("sqlInfo").textContent = ""; erro(err); }
    };
    $("sqlRodar").onclick = rodar;
    $("sqlTexto").onkeydown = (ev) => { if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) rodar(); };
    $("sqlCsv").onclick = async () => {
      const sql = $("sqlTexto").value.trim(); if (!sql) return;
      try {
        const r = await naRede("/v1/consultas:sql", {method: "POST", headers: {"Authorization": "Bearer " + token, "Content-Type": "application/json"}, body: JSON.stringify({sql, formato: "csv", limite: 100000})});
        if (!r.ok) { const c = await r.json().catch(() => ({})); throw new Error(`${r.status}: ${c.detail || r.statusText}`); }
        const url = URL.createObjectURL(await r.blob()); const a = document.createElement("a"); a.href = url; a.download = "consulta.csv"; a.click(); setTimeout(() => URL.revokeObjectURL(url), 2000);
      } catch (err) { erro(err); }
    };
  },
});
