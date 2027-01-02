// Vigilância (D-347 a D-349): quem acompanhar, o que entregar, onde pesquisar e o que chegou.
const ENTREGA = {chegada: "só o que chegou", andamentos: "o que chegou, com os andamentos", inicial: "o que chegou, com andamentos e petição inicial", acervo: "o acervo: o que é ativo e o que mudou, sem captura"};
const MUDOU_NO_ACERVO = {entrou: "apareceu", encerrou: "encerrou", reabriu: "voltou a tramitar", sumiu: "sumiu da busca"};
const frequencia = (v) => v.uma_vez ? "uma vez" : `a cada ${v.dias} dia(s)`;
const ETAPA = {so_numero: "só o número", captura_pedida: "captura pedida", captura_falhou: "a captura não deu certo", incompleta: "chegou parte", completa: "com capa e andamentos", segredo: "segredo de justiça"};
const DA_INICIAL = {pedida: "inicial pedida", falhou: "a inicial não veio", na_ficha: "inicial na ficha", listada: "inicial nos autos, sem o texto", sem_pedido: ""};
const opcoesDeEntrega = (atual, mudar) => Object.entries(ENTREGA).filter(([k]) => !mudar || k !== "acervo").map(([k, t]) => `<option value="${k}" ${k === atual ? "selected" : ""}>${t}</option>`).join("");
const lugares = (texto) => texto.split(",").map((t) => t.trim()).filter(Boolean);
// Os coletores que sabem buscar, para marcar, e o nome de qualquer outro lugar.
const ondePesquisar = (id, sabem, fontes = []) => `<fieldset class="onde" id="${id}"><legend>Onde pesquisar</legend>${sabem.map((c) => `<label class="opcao"><input type="checkbox" value="${esc(c)}" ${fontes.includes(c) ? "checked" : ""}> ${esc(c)}</label>`).join("")}
  <label>outro lugar, à mão <input data-outros placeholder="certidao_tjrn, consulta_tjpb" size="26" value="${esc(fontes.filter((f) => !sabem.includes(f)).join(", "))}"></label><small class="apagado">Nada marcado: todo coletor que sabe.</small></fieldset>`;
const marcados = (id) => [...[...$(id).querySelectorAll("input:checked")].map((x) => x.value), ...lugares($(id).querySelector("[data-outros]").value)];

const buscaFeita = (v, onde) => {
  const b = v.buscas[onde] || {};
  const falhou = b.erro ? `<br><span class="chip conflito">falhou</span> ${data(b.erro_em)}: ${esc(b.erro)}` : "";
  return `<div><b>${esc(onde)}</b>${v.a_mao.includes(onde) ? " (à mão)" : ""} ${v.vencidas.includes(onde) ? '<span class="chip">por fazer</span>' : ""}<div class="apagado">${b.em ? `${data(b.em)}: ${b.achados} achado(s), ${b.novos} novo(s)` : "ainda não"}${falhou}</div></div>`;
};
const ondeDaVigia = (v) => [...new Set([...v.coletores, ...v.a_mao])];
const situacaoDaVigia = (v) => ({em_analise: "espera aprovação", recusada: "recusada", pausada: "pausada", encerrada: "terminou", sem_acesso: "cliente sem acesso"})[v.estado];

function tabelaDeVigias(itens, cliente, curador) {
  if (!itens.length) return '<p class="apagado">Ninguém vigiado ainda.</p>';
  const rotulo = !cliente || new Set(itens.map((v) => v.etiqueta)).size > 1; // uma só: não ocupa a tela do celular
  return `<table><thead><tr><th>Quem</th>${rotulo ? "<th>Etiqueta</th>" : ""}<th>Entrega</th><th>Última busca</th><th></th></tr></thead><tbody>${itens.map((v) => {
    const dito = situacaoDaVigia(v);
    const feitas = cliente ? `<span class="apagado">${v.ultima_em ? data(v.ultima_em) : "ainda não"}<br>${v.trazidos} processo(s) trazidos</span>` : ondeDaVigia(v).map((o) => buscaFeita(v, o)).join("");
    const semBusca = cliente ? !v.busca_automatica : !ondeDaVigia(v).length;
    const botoes = [
      v.entrega === "acervo" && v.ultima_em ? `<button class="mini primario" data-acervo="${v.id}">ver acervo</button>` : "",
      v.cliente && curador && ["em_analise", "recusada"].includes(v.estado) ? `<button class="mini primario" data-aprovar="${v.id}">aprovar</button>` : "",
      v.cliente && curador && v.estado === "em_analise" ? `<button class="mini" data-recusar="${v.id}">recusar</button>` : "",
      !cliente && v.estado === "ativa" ? `<button class="mini" data-contar="${v.id}">contar busca</button> <button class="mini" data-pausar="${v.id}">pausar</button>` : "",
      !cliente && ["pausada", "encerrada", "sem_acesso"].includes(v.estado) ? `<button class="mini primario" data-voltar="${v.id}">retomar</button>` : "",
      cliente ? "" : `<button class="mini" data-mudar="${v.id}">mudar</button>`,
      v.estado === "recusada" && cliente ? "" : `<button class="mini" data-parar="${v.id}">parar</button>`,
    ].filter(Boolean).join(" ");
    return `<tr><td>${esc(v.valor)}${v.empresa ? `<div>${esc(v.empresa)}</div>` : ""}<div class="apagado">${esc(v.busca)}, ${frequencia(v)}${v.ate ? `, até ${v.ate.split("-").reverse().join("/")}` : ""}</div></td>${rotulo ? `<td>${esc(v.etiqueta)}${v.cliente ? `<div class="apagado">cliente ${esc(v.cliente)}</div>` : ""}</td>` : ""}
      <td>${ENTREGA[v.entrega]}</td><td>${dito ? `<span class="chip conflito">${dito}</span> ${esc(v.motivo || "")}<br>` : ""}${feitas}${semBusca ? `<b>${cliente ? "sem busca automática ainda: pode demorar" : v.por === "cnpj" ? `nenhum coletor busca por CNPJ: em mudar, diga a razão social${v.empresa_sugerida ? " (nas fichas, " + esc(v.empresa_sugerida) + ")" : ""}` : "nenhum coletor sabe buscar isto: diga um lugar em mudar"}</b>` : ""}</td><td>${botoes}</td></tr>`;
  }).join("")}</tbody></table>`;
}

// De onde os dados vêm: parada, o ritmo e o teto do dia de cada coletor (D-348).
const fonteHtml = (c) => {
  const cota = c.cota || {};
  const estado = c.parada ? `<span class="chip conflito">${c.parada.motivo === "login_vencido" ? "token vencido" : "não responde"}</span> <span class="apagado">desde ${data(c.parada.desde)}. ${esc(c.parada.detalhe || "")}</span> <button class="mini primario" data-retomar="${esc(c.nome)}">retomar</button>`
    : cota.restam === 0 ? '<span class="chip conflito">teto de hoje acabou</span>' : '<span class="chip">pode consultar</span>';
  const limite = [cota.por_minuto && `${cota.por_minuto} por minuto`, cota.por_dia && `${cota.feitas} de ${cota.por_dia} hoje`].filter(Boolean).join(", ") || "sem limite";
  return `<div class="campo"><b>${esc(c.nome)}</b><div>${estado} <span class="apagado">${limite}</span> ${eu.papel === "curador" ? `<button class="mini" data-limitar="${esc(c.nome)}">limitar</button>` : ""}</div></div>`;
};

const chegadasHtml = (r) => !r.itens.length ? '<p class="apagado">Nada novo no período.</p>' : `<p>${Object.entries(r.etapas).map(([k, n]) => `<span class="chip">${n} ${ETAPA[k]}</span>`).join(" ")}${r.cortado ? ` <span class="apagado">Os ${r.itens.length} mais novos de ${r.total}.</span>` : ""}</p>
  ${r.itens.map((i) => `<div class="campo"><a href="#" data-abrir="${esc(i.numero)}">${esc(i.numero)}</a><div>${ETAPA[i.etapa]}${DA_INICIAL[i.inicial] ? `, ${DA_INICIAL[i.inicial]}` : ""} <span class="apagado">${esc([i.classe, i.procurado && `por ${i.procurado} em ${i.onde}`, i.etiqueta].filter(Boolean).join(" · "))}</span>${i.conferir.map((c) => `<br><span class="chip conflito">conferir</span> ${esc(c)}`).join("")}</div></div>`).join("")}`;

Object.assign(OPERACAO, {
  async vigias() {
    const cliente = eu.papel === "leitor", curador = eu.papel === "curador";
    const [{ itens }, fontes] = await Promise.all([api("/v1/vigias"), cliente ? [] : api("/v1/coletores").then((r) => r.coletores)]);
    if (painel !== "vigias") return; // já é outra aba
    const sabem = fontes.filter((c) => Object.keys(c.buscas || {}).length).map((c) => c.nome);
    const usadas = fontes.filter((c) => sabem.includes(c.nome) || c.pecas?.length || c.parada || c.cota);
    const paradas = usadas.some((c) => c.parada || c.cota?.restam === 0); // o que pede ação vem antes da lista
    const cartaoDasFontes = usadas.length ? `<div class="cartao"><h3>De onde vêm os dados</h3>${usadas.map(fonteHtml).join("")}</div>` : "";
    op(`<h2>Vigiar</h2><p class="apagado">${cliente ? "Acompanhe uma OAB, CPF, CNPJ ou nome. Processo novo entra na sua carteira e aparece aqui. Há um limite de vigias: as que passarem esperam a aprovação de quem forneceu o acesso." : "Cada pedido diz quem procurar, onde pesquisar e o que o cliente recebe. Quem busca é o script na sua máquina, ou você, num site; o processo achado ganha a etiqueta."}</p>
      <form class="bloco" id="vgForm" ${cliente && eu.solicitar === false ? "hidden" : ""}><input id="vgAlvo" aria-label="Quem acompanhar" placeholder="RN1234, CPF, CNPJ ou nome" size="30" required>
        <select id="vgPapel" aria-label="De quem é o CPF ou o nome"><option value="">da parte</option><option value="representante:">do advogado ou representante</option></select>
        <input id="vgEtiqueta" aria-label="Etiqueta" list="etiquetasConhecidas" placeholder="${cliente ? "etiqueta, se tiver mais de uma" : "etiqueta"}" ${cliente ? "" : "required"}>
        <label>entregar <select id="vgEntrega">${opcoesDeEntrega("chegada")}</select></label>
        <label><select id="vgFrequencia" aria-label="Frequência"><option value="">a cada</option><option value="1">uma vez só</option></select> <span id="vgACada"><input id="vgDias" aria-label="Dias" type="number" min="1" max="365" value="1" style="width:60px"> dia(s)</span></label>
        <label>desde <input id="vgDesde" type="date" title="Vazio: 30 dias atrás. No acervo, vazio é tudo"></label>
        <label>até <input id="vgAte" type="date" title="Último dia de busca. Vazio: sem fim"></label>
        <input id="vgEmpresa" aria-label="Razão social do CNPJ" placeholder="razão social, se for CNPJ" size="28" maxlength="120">${cliente ? "" : ondePesquisar("vgOnde", sabem)}<button class="primario">Vigiar</button></form>
      ${paradas ? cartaoDasFontes : ""}${tabelaDeVigias(itens, cliente, curador)}
      <div class="cartao" style="margin-top:14px"><h3>O que chegou <select id="vgPeriodo" aria-label="Período"><option value="24">nas últimas 24 horas</option><option value="168" selected>nos últimos 7 dias</option><option value="720">nos últimos 30 dias</option></select></h3><div id="vgChegou">Carregando…</div></div>
      ${paradas ? "" : cartaoDasFontes}`);
    const chegou = async () => { const alvo = $("vgChegou"); alvo.innerHTML = chegadasHtml(await api(`/v1/chegadas?horas=${$("vgPeriodo").value}`)); };
    $("vgPeriodo").onchange = () => chegou().catch(erro);
    chegou().catch(erro);
    const umaVez = () => { $("vgACada").hidden = !!$("vgFrequencia").value; };
    $("vgFrequencia").onchange = umaVez;
    $("vgEntrega").onchange = () => { $("vgFrequencia").value = $("vgEntrega").value === "acervo" ? "1" : ""; umaVez(); };
    const refazer = async (chamada) => { erro(); try { await chamada(); trocar("vigias"); } catch (e) { erro(e); } };
    $("vgForm").onsubmit = (ev) => {
      ev.preventDefault();
      const corpo = {alvo: $("vgPapel").value + $("vgAlvo").value.trim(), etiqueta: $("vgEtiqueta").value.trim() || null, ...($("vgFrequencia").value ? {uma_vez: true} : {dias: Number($("vgDias").value)}), desde: $("vgDesde").value || null, entrega: $("vgEntrega").value};
      if ($("vgAte").value) corpo.ate = $("vgAte").value;
      if ($("vgEmpresa").value.trim()) corpo.empresa = $("vgEmpresa").value.trim();
      if (!cliente) corpo.fontes = marcados("vgOnde");
      refazer(() => enviar("/v1/vigias", corpo, "PUT"));
    };
    const daVigia = (id) => itens.find((v) => v.id === +id);
    const mudar = (id, corpo) => refazer(() => enviar("/v1/vigias/" + id, corpo, "PATCH"));
    const acoes = {
      abrir: (numero) => abrir(numero),
      acervo: async (id) => {
        erro();
        try {
          const a = await api(`/v1/vigias/${id}/acervo`), mudou = a.itens.filter((i) => i.mudou);
          det(`<div class="cartao"><h3>Acervo de ${esc(a.valor)}</h3><p>${[[a.ativos, "ativo", "ativos"], [a.encerrados, "encerrado", "encerrados"], [a.nao_informados, "não informado", "não informados"]].map(([n, um, varios]) => `<span class="chip">${plural(n, um, varios)}</span>`).join(" ")}</p>
            <p class="apagado">A situação é a que a fonte disse na busca. Não informado: ela não disse.</p><p><button class="primario" id="acPlanilha">Baixar planilha</button></p></div>
            <div class="cartao"><h3>O que mudou na última busca</h3>${mudou.slice(0, 100).map((i) => `<div class="campo"><a href="#" data-numero="${esc(i.numero)}">${esc(i.numero)}</a><div>${MUDOU_NO_ACERVO[i.mudou]} <span class="apagado">${esc([i.classe, i.base].filter(Boolean).join(" · "))}</span></div></div>`).join("") || '<p class="apagado">Nada.</p>'}${mudou.length > 100 ? `<p class="apagado">Os outros ${mudou.length - 100} estão na planilha.</p>` : ""}</div>`);
          $("acPlanilha").onclick = () => baixar(`/v1/vigias/${id}/acervo?formato=csv`, `acervo-${id}.csv`).catch(erro);
          for (const x of $("detalhe").querySelectorAll("[data-numero]")) x.onclick = (ev) => { ev.preventDefault(); abrir(x.dataset.numero); };
        } catch (e) { erro(e); }
      },
      aprovar: (id) => refazer(() => enviar(`/v1/vigias/${id}/decidir`, {acao: "aprovar"})),
      recusar: (id) => { const motivo = prompt("Motivo, que o cliente vai ler (opcional):", ""); if (motivo !== null) refazer(() => enviar(`/v1/vigias/${id}/decidir`, {acao: "recusar", motivo: motivo || null})); },
      pausar: (id) => mudar(id, {pausar: true}),
      voltar: (id) => mudar(id, {pausar: false}),
      parar: (id) => { if (confirm("Parar de vigiar? Os processos achados continuam, com a etiqueta.")) refazer(() => api("/v1/vigias/" + id, {method: "DELETE"})); },
      retomar: (nome) => { if (confirm(`Retomar ${nome}? Só depois de renovar a credencial: a primeira consulta serve de teste.`)) refazer(() => enviar("/v1/tarefas:devolver", {reabrir: ["pausa:coletor:" + nome]})); },
      limitar: (nome) => {
        const { cota = {} } = fontes.find((c) => c.nome === nome);
        det(`<div class="cartao"><h3>Limite de ${esc(nome)}</h3><p class="apagado">Vale para todas as máquinas que consultam. Vazio: sem limite.</p><form id="ctForm">
          <label>consultas por minuto <input id="ctMinuto" type="number" min="1" max="600" value="${cota.por_minuto ?? ""}" style="width:90px"></label>
          <label>consultas por dia <input id="ctDia" type="number" min="1" max="1000000" value="${cota.por_dia ?? ""}" style="width:110px"></label> <button class="primario">Salvar</button></form></div>`);
        $("ctForm").onsubmit = (ev) => { ev.preventDefault(); refazer(() => enviar(`/v1/coletores/${encodeURIComponent(nome)}/cota`, {por_minuto: +$("ctMinuto").value || null, por_dia: +$("ctDia").value || null}, "PUT")); };
      },
      mudar: (id) => {
        const v = daVigia(id);
        const historico = Object.entries(v.buscas).map(([onde, b]) => `<h4>${esc(onde)}</h4>${(b.historico || []).map((h) => `<div class="campo"><span>${data(h.em)}</span><span>${h.erro ? `falhou: ${esc(h.erro)}` : `${h.achados} achado(s), ${h.novos} novo(s)`}</span></div>`).join("")}`).join("");
        det(`<div class="cartao"><h3>${esc(v.busca)} ${esc(v.valor)}</h3><form id="mdForm">${v.entrega === "acervo" ? "<p>Entrega o acervo inteiro, sem pedir captura.</p>" : `<p><label>Entregar <select id="mdEntrega">${opcoesDeEntrega(v.entrega, true)}</select></label></p>`}
          <p><label>A cada <input id="mdDias" type="number" min="1" max="365" value="${v.uma_vez ? "" : v.dias}" ${v.uma_vez ? 'placeholder="uma vez"' : "required"} style="width:90px"> dia(s)</label>${v.uma_vez ? ' <small class="apagado">Vazio: continua uma vez só.</small>' : ""}</p>
          <p><label>Até <input id="mdAte" type="date" value="${esc(v.ate || "")}"></label> <small class="apagado">Vazio: sem fim.</small></p>
          ${v.por === "cnpj" ? `<p><label>Razão social <input id="mdEmpresa" maxlength="120" size="32" value="${esc(v.empresa || v.empresa_sugerida || "")}"></label><br><small class="apagado">O diário só se pesquisa por nome. O que vier sem este CNPJ na ficha sai marcado para conferir.</small></p>` : ""}${ondePesquisar("mdOnde", sabem, v.fontes || [])}
          <p class="apagado">Vale para o que chegar daqui em diante.</p><button class="primario">Salvar</button></form></div>${historico ? `<div class="cartao"><h3>Buscas feitas</h3>${historico}</div>` : ""}`);
        $("mdForm").onsubmit = (ev) => { ev.preventDefault(); mudar(id, {...($("mdEntrega") ? {entrega: $("mdEntrega").value} : {}), ...($("mdDias").value ? {dias: Number($("mdDias").value)} : {}), fontes: marcados("mdOnde"), ate: $("mdAte").value || null, ...($("mdEmpresa") ? {empresa: $("mdEmpresa").value.trim() || null} : {})}); };
      },
      contar: (id) => {
        const v = daVigia(id), onde = ondeDaVigia(v);
        det(`<div class="cartao"><h3>O que a busca deu</h3><p class="apagado">${esc(v.busca)} ${esc(v.valor)}, etiqueta ${esc(v.etiqueta)}</p><form id="cbForm"><p><label>Onde pesquisou <input id="cbOnde" list="cbLugares" value="${esc(v.a_mao[0] || onde[0] || "")}" required></label><datalist id="cbLugares">${onde.map((o) => `<option value="${esc(o)}">`).join("")}</datalist></p>
          <p><label>Números achados, um por linha <textarea id="cbNumeros" rows="6"></textarea></label></p><p class="apagado">Não achou nada? Envie em branco: a busca fica feita.</p>
          <button class="primario">Registrar</button> <button type="button" class="mini" id="cbFalhou">não deu para consultar</button></form></div>`);
        const contar = async (extra) => {
          erro();
          try {
            const r = await enviar(`/v1/vigias/${id}/achados`, {coletor: $("cbOnde").value.trim(), ...extra});
            if (r.suspensa) return erro(r.suspensa);
            trocar("vigias");
            if (r.recusados?.length) erro(`Números recusados, confira: ${r.recusados.join(", ")}`);
          } catch (e) { erro(e); }
        };
        $("cbForm").onsubmit = (ev) => { ev.preventDefault(); contar({numeros: $("cbNumeros").value.split(/[\s,;]+/).filter(Boolean)}); };
        $("cbFalhou").onclick = () => { const motivo = prompt("O que aconteceu?", ""); if (motivo) contar({erro: motivo}); };
      },
    };
    $("painelOp").onclick = (ev) => {
      const b = ev.target.closest("button[data-" + Object.keys(acoes).join("], button[data-") + "], a[data-abrir]");
      if (!b) return;
      ev.preventDefault();
      const [[acao, valor]] = Object.entries(b.dataset);
      acoes[acao](valor);
    };
  },
});
