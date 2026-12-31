// A ficha de um processo e as decisões que saem dela.
async function abrir(entidade) {
  atual = entidade;
  document.querySelectorAll("tr.linha").forEach((tr) => tr.classList.toggle("ativa", tr.dataset.e === entidade));
  try { mostrarFicha(await lerFicha(entidade)); } catch (e) { erro(e); }
}

// Conflitos em lote (D-111): a sugestão só vem marcada quando a certeza é alta.
async function conflitosEmLote(depois) {
  const r = await api("/v1/conflitos?limite=50" + (depois ? "&depois_de=" + encodeURIComponent(depois) : ""));
  const curador = eu.papel === "curador";
  const opcoes = (c, i) => c.valores.map((v, j) => {
    const sugerido = JSON.stringify(v.valor) === JSON.stringify(c.sugestao.valor);
    return `<label class="opcao"><input type="radio" name="cf${i}" value="${j}" ${sugerido && c.sugestao.certeza === "alta" ? "checked" : ""} ${curador ? "" : "disabled"}> ${esc(fmt(v.valor))} <span class="apagado">${esc(v.fontes.join(", "))}</span>${sugerido ? ` <span class="chip ${c.sugestao.certeza === "alta" ? "confirmado" : ""}" title="${esc(c.sugestao.motivo)}">sugestão · certeza ${esc(c.sugestao.certeza)}</span>` : ""}</label>`;
  }).join("");
  det(`<div class="cartao"><h2>Conflitos</h2>
    <div id="cfPadroes"></div>
    ${r.itens.map((c, i) => `<div class="grupo"><b>${esc(c.campo)}</b> <button class="mini" data-abrir="${esc(c.entidade)}">${esc(c.entidade)}</button>${opcoes(c, i)}</div>`).join("") || '<p class="apagado">Nenhum conflito em aberto.</p>'}
    ${curador && r.itens.length ? '<p><input id="cfMotivo" size="40" maxlength="500" placeholder="motivo (fica na auditoria)"> <button class="primario" id="cfAplicar">Decidir os marcados</button></p>' : ""}
    ${r.proximo ? '<button class="mini" id="cfMais">próximos</button>' : ""}</div>`);
  document.querySelectorAll("[data-abrir]").forEach((b) => b.onclick = () => abrir(b.dataset.abrir));
  if ($("cfMais")) $("cfMais").onclick = () => conflitosEmLote(r.proximo).catch(erro);
  // À parte: abre milhares de fichas, e a lista não precisa esperar por isto.
  if (!depois && r.itens.length) api("/v1/conflitos/padroes").then(({padroes, cem_vezes: cem}) => { if (!$("cfPadroes")) return; $("cfPadroes").innerHTML = (cem.length ? `<div class="aviso alerta">Um valor é exatamente 100 vezes o outro: parece vírgula perdida. Decida estes primeiro.<div class="alt">${cem.map((n) => `<button class="mini" data-cem="${esc(n)}">${esc(n)}</button>`).join(" ")}</div></div>` : "") + padroes.filter((p) => p.processos > 2).map((p) => `<p class="apagado">${esc(p.campo)}: ${esc(p.fontes.join(" × "))} discordam em ${p.processos} processos. Repetição pede correção de script.</p>`).join(""); document.querySelectorAll("[data-cem]").forEach((b) => b.onclick = () => abrir(b.dataset.cem)); }).catch(erro);
  if ($("cfAplicar")) $("cfAplicar").onclick = async () => {
    erro();
    const itens = r.itens.flatMap((c, i) => { const m = document.querySelector(`input[name="cf${i}"]:checked`); return m ? [{entidade: c.entidade, campo: c.campo, valor: c.valores[+m.value].valor}] : []; });
    const motivo = $("cfMotivo").value.trim();
    if (!itens.length) return erro("Marque ao menos um valor.");
    if (motivo.length < 3) return erro("Informe o motivo.");
    if (!confirm(`Decidir ${itens.length} conflito(s)?`)) return;
    try {
      const f = await enviar("/v1/conflitos:resolver", {itens, motivo, aplicar: true});
      if (f.erros.length) alert(`${f.itens.length} decididos. Ficaram de fora:\n` + f.erros.map((e) => `${e.entidade} ${e.campo}: ${e.motivo}`).join("\n"));
      await OPERACAO.hoje(); await conflitosEmLote();
    } catch (e) { erro(e); }
  };
}

const COM_ACENTO = {sentenca: "sentença", acordao: "acórdão", decisao: "decisão", certidao: "certidão", distribuicao: "distribuição"};
const oQueDiz = (v) => v === false ? "não diz" : v === true ? "sim" : COM_ACENTO[v] || fmt(String(v).replaceAll("_", " "));

// O software disse que a leitura de uma publicação está errada (D-311): aceitar muda a ficha e ensina o modelo.
async function correcoesEmLote(depois) {
  const r = await api("/v1/correcoes?estado=aberta&limite=50" + (depois ? "&depois_de=" + depois : ""));
  const curador = eu.papel === "curador";
  det(`<div class="cartao"><h2>Correções dos softwares</h2>
    <p class="apagado">Cada uma diz que a leitura de uma publicação está errada. Leia o texto antes: aceitar muda a ficha e vira exemplo de treino.</p>
    ${r.itens.map((c) => `<div class="grupo"><label class="opcao"><input type="checkbox" class="coSel" value="${c.id}" ${curador ? "" : "disabled"}> <b>${esc(c.campo.replaceAll("_", " "))}</b>: ${esc(oQueDiz(c.dito))} → <b>${esc(oQueDiz(c.certo))}</b></label>
      <div class="alt"><button class="mini" data-abrir="${esc(c.numero)}">${esc(c.numero)}</button> <span class="apagado">${esc([c.data, c.orgao, c.cliente].filter(Boolean).join(" · "))}</span></div>
      ${c.trecho ? `<p>O software apontou: “${esc(c.trecho)}”</p>` : ""}<p class="apagado">${c.texto == null ? "A publicação saiu da ficha." : esc(c.texto)}</p></div>`).join("") || '<p class="apagado">Nenhuma correção esperando.</p>'}
    ${curador && r.itens.length ? '<p><button class="primario" data-corrigir="aceitar">Aceitar as marcadas</button> <button data-corrigir="recusar">Recusar as marcadas</button></p>' : ""}
    ${r.proximo ? '<button class="mini" id="coMais">próximas</button>' : ""}</div>`);
  document.querySelectorAll("[data-abrir]").forEach((b) => b.onclick = () => abrir(b.dataset.abrir));
  if ($("coMais")) $("coMais").onclick = () => correcoesEmLote(r.proximo).catch(erro);
  document.querySelectorAll("[data-corrigir]").forEach((b) => b.onclick = async () => {
    erro();
    const ids = [...document.querySelectorAll(".coSel:checked")].map((x) => +x.value);
    if (!ids.length) return erro("Marque ao menos uma correção.");
    b.disabled = true;
    try {
      const f = await enviar("/v1/correcoes:decidir", {ids, acao: b.dataset.corrigir});
      if (f.erros.length) alert(`${f.decididas.length} aceitas. Ficaram de fora:\n` + f.erros.map((e) => e.motivo).join("\n"));
      await OPERACAO.hoje(); await correcoesEmLote();
    } catch (e) { erro(e); b.disabled = false; }
  });
}

// Parser novo leria menos do que a ficha tem (D-149): o curador vê o que sai e decide uma vez.
async function fichasEmEspera(depois = 0) {
  const r = await api("/v1/reanalises/em-espera?limite=50&depois_de=" + depois);
  const curador = eu.papel === "curador"; const s = r.sem_captura;
  const p = r.parada;
  det(`${p ? `<div class="cartao"><h2>Parei antes de refazer as fichas</h2>
    <p>A versão nova ${p.etapa === "regras" ? "monta" : "lê"} as fichas de outro jeito. Testei ${p.vistas} sem gravar, e ${p.piores} ficariam sem algum dado. <b>Nenhuma ficha foi mudada.</b></p>
    <p>${Object.entries(p.sai).map(([campo, n]) => `<span class="chip">${esc(campo.replaceAll("_", " "))}: ${n} ficha(s)</span>`).join(" ")}</p>
    <p>Exemplos: ${p.exemplos.map((e) => `<button class="mini" data-abrir="${esc(e)}">${esc(e)}</button>`).join(" ")}</p>
    ${curador ? `<p><input id="paMotivo" size="40" maxlength="500" placeholder="motivo (fica na auditoria)"> <button class="primario" data-parada="manter">Deixar as fichas como estão</button> <button data-parada="continuar">Refazer assim mesmo</button></p>
      <p class="apagado">Deixar vale até a próxima versão, que testa de novo. O que chegar agora já é lido do jeito novo.</p>` : ""}</div>` : ""}
    ${r.total ? `<div class="cartao"><h2>O que o parser novo tiraria</h2>
    <p class="apagado">Um parser mudou e, relidas, estas fichas ficariam sem algum dado. Pode ser limpeza (duplicata, advogado listado como parte) ou perda de verdade. O resto já foi atualizado.</p>
    <p>${Object.entries(r.sai).map(([campo, n]) => `<span class="chip">${esc(campo.replaceAll("_", " "))}: ${n} ficha(s)</span>`).join(" ")}</p>
    ${r.itens.map((i) => `<div class="grupo"><label class="opcao"><input type="checkbox" class="reSel so-admin" value="${esc(i.entidade)}"></label> <button class="mini" data-abrir="${esc(i.entidade)}">${esc(i.entidade)}</button>
      <ul>${i.perdas.slice(0, 8).map((p) => `<li>${esc(p.replaceAll("_", " "))}</li>`).join("")}</ul>${i.total > 8 ? `<div class="apagado">e mais ${i.total - 8}</div>` : ""}</div>`).join("")}
    ${curador ? `<p><input id="reMotivo" size="40" maxlength="500" placeholder="motivo (fica na auditoria)"> <button class="primario" data-releitura="aceitar">Aceitar o que sai</button> <button data-releitura="manter">Manter como está</button></p>
      <p class="apagado">Sem marcar nenhuma, ${r.total > 1 ? `vale para as ${r.total} fichas` : "vale para a ficha acima"}.</p>` : ""}</div>` : ""}
    ${s.total ? `<div class="cartao"><h3>Sem a captura original</h3><p>${s.total} ficha(s) vieram de um parser antigo e o original já foi apagado. Só uma captura nova as atualiza.</p>
      <p>${s.entidades.map((e) => `<button class="mini" data-abrir="${esc(e)}">${esc(e)}</button>`).join(" ")}</p></div>` : ""}
    ${r.total || s.total || p ? "" : '<p class="apagado">Nenhuma ficha esperando.</p>'}${r.proximo ? '<button class="mini" id="reMais">próximas</button>' : ""}`);
  if ($("reMais")) $("reMais").onclick = () => fichasEmEspera(r.proximo).catch(erro);
  document.querySelectorAll("[data-abrir]").forEach((b) => b.onclick = () => abrir(b.dataset.abrir));
  document.querySelectorAll("[data-parada]").forEach((b) => b.onclick = async () => {
    erro();
    const motivo = $("paMotivo").value.trim(), seguir = b.dataset.parada === "continuar";
    if (motivo.length < 3) return erro("Informe o motivo.");
    if (!confirm(seguir ? "Refazer todas as fichas, mesmo perdendo estes dados em algumas?" : "Deixar as fichas como estão até a próxima versão?")) return;
    try {
      await enviar("/v1/reanalises/em-espera", {acao: b.dataset.parada, motivo});
      await OPERACAO.hoje(); await fichasEmEspera();
    } catch (e) { erro(e); }
  });
  document.querySelectorAll("[data-releitura]").forEach((b) => b.onclick = async () => {
    erro();
    const entidades = [...document.querySelectorAll(".reSel:checked")].map((x) => x.value); const motivo = $("reMotivo").value.trim();
    if (motivo.length < 3) return erro("Informe o motivo.");
    if (!confirm(`${b.dataset.releitura === "aceitar" ? "Tirar estes dados de" : "Manter como estão"} ${entidades.length || r.total} ficha(s)?`)) return;
    b.disabled = true;
    try {
      const f = await enviar("/v1/reanalises/em-espera", {acao: b.dataset.releitura, motivo, entidades});
      if (f.restantes) alert(`${f.fichas} feitas. Faltam ${f.restantes}: repita.`);
      await OPERACAO.hoje(); await fichasEmEspera();
    } catch (e) { erro(e); b.disabled = false; }
  });
}

const podePedir = () => eu.solicitar !== false; // false: o acesso do cliente não faz pedidos
function oQueFalta(nota) {
  const falta = nota.falta || []; const equipe = eu.papel !== "leitor";
  const pecas = [...new Set(falta.map((f) => f.peca).filter(Boolean))];
  const sem = falta.filter((f) => !f.peca).map((f) => f.o_que);
  if (!falta.length && !equipe) return "";
  return `<div class="cartao"><h3>O que falta</h3>
    ${falta.length ? `<p>${falta.map((f) => `<span class="chip ${f.peca ? "conflito" : ""}">${esc(f.o_que)}</span>`).join(" ")}</p>` : '<p class="apagado">Nada: a ficha tem o essencial.</p>'}
    ${sem.length ? `<p class="apagado">As fontes consultadas não informam: ${esc(sem.join(", "))}.</p>` : ""}
    ${pecas.length && podePedir() ? `<button class="primario" data-pedir-falta="${esc(pecas.join(","))}">Pedir o que falta</button> <span class="apagado">${pecas.map((p) => esc(PECAS[p] || p)).join(", ")}</span>` : ""}
    ${equipe ? `<p style="margin-bottom:0">Manter atualizado a cada <select id="manterDias"><option>7</option><option>15</option><option selected>30</option><option>90</option></select> dias <button class="mini" data-manter="1">ativar</button></p>` : ""}
    <div id="pedidoFalta"></div></div>`;
}

function observacao(info) {
  const partes = [];
  if (info.criterio === "recente" && info.data) partes.push(`mais recente (${esc(quando(info.data))})`);
  if (info.fontes.length > 1) partes.push(`<span class="chip confirmado">confirmado por ${esc(info.fontes.join(", "))}</span>`);
  if (info.resolvido_por) partes.push(`decidido por ${esc(info.resolvido_por)}`);
  if (info.origem === "ia") partes.push(`<span class="chip">lido por IA</span>${info.confianca ? ` confiança ${esc(info.confianca)}` : ""}${info.evidencia ? `: “${esc(info.evidencia)}”` : ""}`);
  if (info.desempate) partes.push(`<span class="chip">desempatado por IA</span> ${esc(info.desempate.por)}: “${esc(info.desempate.evidencia)}”`);
  if (info.criterio === "decisão") partes.push(`<span class="chip confirmado">${esc(info.decisao)}</span> em ${esc(quando(info.data).slice(0, 10))}: “${esc(info.evidencia || "")}”`);
  else if (info.decisao) partes.push(`decisão ${esc(info.decisao)}`);
  return partes.join(" · ");
}

// O que uma IA leu diferente e não pôde trocar sozinha: o curador fica com um dos dois (D-152).
function sugestoesDaIA(pareceres) {
  const abertas = (pareceres || []).filter((p) => p.situacao === "sugestao");
  if (!abertas.length) return "";
  const usar = (p, valor, texto) => `<button class="mini so-admin" data-campo="${esc(p.campo)}" data-valor="${esc(JSON.stringify(valor))}">${texto} ${esc(fmt(valor))}</button>`;
  return `<div class="cartao"><h3>Sugestões de IA <span class="chip conflito">${abertas.length} em aberto</span></h3>${abertas.map((p) => `<div class="campo"><div><b>${esc(p.campo.replace("indicador:", "").replaceAll("_", " "))}</b></div>
    <div>${esc(fmt(p.valor))} <span class="apagado">· ${esc(p.fonte)}${p.confianca ? " · confiança " + esc(p.confianca) : ""} · ${esc(p.por_que || "")}</span>
    ${p.trecho ? `<div class="alt apagado">“${esc(p.trecho)}”${p.confere ? "" : " (trecho não achado na base)"}</div>` : ""}
    <div class="alt">${usar(p, p.valor, "usar")}${p.atual !== undefined ? " " + usar(p, p.atual, "ficar com") : ""}</div></div></div>`).join("")}</div>`;
}

// O prazo como está escrito na publicação; o vencimento não é calculado (D-157).
const prazosDe = (i) => i.prazos.map((p) => `<div><b>${esc(p.prazo)}</b>${p.para ? `, para ${esc(p.para)}` : ""}<div class="alt apagado">“${esc(p.trecho)}”</div></div>`).join("");
const intimados = (i) => i.intimados.length ? `<div class="apagado">intimados: ${esc(i.intimados.slice(0, 4).join("; "))}</div>` : "";
const listaDeIntimacoes = (r, primeira = true) => r.itens.map((i) => `<div class="campo"><div><a href="#" data-abrir="${esc(i.numero)}">${esc(i.numero)}</a><div class="apagado">${esc(i.data || "sem data")}</div></div><div>${prazosDe(i)}${intimados(i)}</div></div>`).join("")
  || (primeira ? '<p class="apagado">Nenhuma publicação com prazo escrito neste período.</p>' : "");
const AVISO_PRAZO = "O prazo é o que está escrito na publicação. Confira o vencimento nos autos.";
function intimacoesDaFicha(itens) {
  if (!(itens || []).length) return "";
  return `<div class="cartao"><h3>Intimações com prazo (${itens.length})</h3><p class="apagado">${AVISO_PRAZO}</p>${itens.slice(0, 5).map((i) => `<div class="campo"><div class="apagado">${esc(i.data || "sem data")}</div><div>${prazosDe(i)}${intimados(i)}</div></div>`).join("")}</div>`;
}
// Uma fonte que mostra menos que a outra no mesmo período (D-171).
const ONDE_FALTA = {no_fim: "não traz os andamentos mais novos", no_meio: "pulou um trecho", no_comeco: "não traz os mais antigos"};
function fontesCortadas(nota) {
  const lista = ((nota.conferencia || {}).incompletas || []);
  return lista.length ? `<div class="aviso alerta so-admin"><b>Captura cortada.</b> ${lista.map((i) => `<div>${esc(i.fonte)} ${ONDE_FALTA[i.onde]}: faltam andamentos de ${i.faltam} horários que ${esc(i.comparada_com)} mostra (${esc(i.de.split("-").reverse().join("/"))} a ${esc(i.ate.split("-").reverse().join("/"))}). <button class="mini" data-recapturar="${esc(i.fonte)}">pedir de novo a ${esc(i.fonte)}</button></div>`).join("")}</div>` : "";
}
// Audiências (D-170): o mesmo desenho na ficha, no início do cliente e nas novidades.
const COR_AUDIENCIA = {marcada: "confirmado", remarcada: "conflito", cancelada: "conflito"};
function umaAudiencia(a) {
  const link = /^https:\/\//.test(a.link || "") ? ` <a href="${esc(a.link)}" target="_blank" rel="noopener noreferrer">abrir a sala</a>` : "";
  return `<div class="campo"><div><b>${esc(a.data.split("-").reverse().join("/"))}${a.hora ? ` ${esc(a.hora)}` : ""}</b>${a.numero ? `<div><a href="#" data-abrir="${esc(a.numero)}">${esc(a.numero)}</a></div>` : ""}</div><div><span class="chip ${COR_AUDIENCIA[a.situacao] || ""}">${esc(a.situacao.replace("nao_", "não "))}${a.para ? ` para ${esc(a.para)}` : a.era ? `, era ${esc(a.era)}` : ""}</span> ${esc([a.tipo, a.modo, a.local].filter(Boolean).join(" · "))}${link}
    <div class="alt apagado">${esc(a.dito_em)}: “${esc(a.trecho)}”</div></div></div>`;
}
const listaDeAudiencias = (r, primeira = true) => r.itens.map(umaAudiencia).join("") || (primeira ? '<p class="apagado">Nenhuma audiência neste período.</p>' : "");
const audienciasDaFicha = (itens) => (itens || []).length ? `<div class="cartao"><h3>Audiências (${itens.length})</h3>${itens.map(umaAudiencia).join("")}</div>` : "";
// O recurso, a origem, o apenso (D-159). Quem cura corrige aqui, e a correção fica (D-226).
const RELACOES = {recurso: "recurso deste processo", origem: "processo de origem", apenso: "apenso ou por dependência", carta: "carta precatória", cumprimento: "cumprimento de sentença", relacionado: "relacionado"};
const CERTEZA = {texto: '<span class="chip">citado no texto, confira</span>', equipe: '<span class="chip confirmado">conferido pela equipe</span>'};
function umLigado(x) {
  const de = x.de || atual; const par = `data-de="${esc(de)}" data-ligado="${esc(x.numero)}"`;
  const botoes = x.nivel === 0 ? "" : `${!x.na_base && podePedir() ? ` <button class="mini" data-pedir-ligado="${esc(x.numero)}">pedir captura</button>` : ""}${x.certeza === "equipe" ? ` <button class="mini so-admin" ${par} data-relacao="automatico">desfazer correção</button>` : ` <button class="mini so-admin" ${par} data-relacao="separado">não é ligado</button>`}`;
  return `<div class="campo"${x.nivel > 1 ? ` style="margin-left:${(x.nivel - 1) * 20}px"` : ""}><div>${x.na_base && x.numero !== atual ? `<a href="#" data-abrir="${esc(x.numero)}">${esc(x.numero)}</a>` : esc(x.numero)}</div><div>${x.nivel === 0 ? "<b>este processo</b>" : esc(x.descricao)}${x.tipo ? ` (${esc(x.tipo)})` : ""} ${CERTEZA[x.certeza] || ""}${x.na_base ? "" : ' <span class="chip">ainda não está na base</span>'}${botoes}
    <div class="apagado">${esc([x.classe, x.orgao, faseESituacao(x.fase, x.situacao)].filter(Boolean).join(" · "))}</div>${x.ultimo ? `<div class="alt apagado">${esc(quando(x.ultimo.data).slice(0, 10))}: ${esc(x.ultimo.texto)}</div>` : ""}${x.trecho ? `<div class="alt apagado">“${esc(x.trecho)}”</div>` : ""}</div></div>`;
}
function processosLigados(nota) {
  const ligados = nota.ligados || []; const separados = nota.separados || []; const equipe = eu.papel !== "leitor";
  if (!ligados.length && !equipe) return "";
  return `<div class="cartao"><h3>Processos ligados (${ligados.length}) ${ligados.some((x) => x.na_base) ? '<button class="mini" data-caso="1">ver o caso inteiro</button>' : ""}</h3>
    <div id="ligados">${ligados.map(umLigado).join("") || '<p class="apagado">Nenhum encontrado nas fontes nem nos textos.</p>'}</div>
    ${equipe ? `<details class="so-admin"><summary class="apagado">corrigir</summary>
      <p>O processo <input id="ligarNumero" size="26" placeholder="número do outro processo" aria-label="número do outro processo"> é <select id="ligarRelacao" aria-label="relação">${Object.entries(RELACOES).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join("")}</select> <button class="mini" data-ligar="1">ligar</button></p>
      ${separados.map((x) => `<p class="apagado">${esc(x.numero)} foi separado${x.motivo ? `: ${esc(x.motivo)}` : ""} <button class="mini" data-de="${esc(atual)}" data-ligado="${esc(x.numero)}" data-relacao="automatico">desfazer</button></p>`).join("")}</details>` : ""}</div>`;
}
async function verCaso() {
  const de = atual; const c = await api(`/v1/entidades/${encodeURIComponent(de)}/caso`);
  if (atual !== de || !$("ligados")) return;
  $("ligados").innerHTML = `<p class="apagado">${c.total} processo(s) no caso${c.fora_da_base ? `, ${c.fora_da_base} fora da base` : ""}.${c.cortado ? " Há mais: a lista para aqui." : ""}</p>${c.itens.map(umLigado).join("")}`;
}
const ligar = (numero, ligado, relacao, motivo) => enviar("/v1/ligacoes", {itens: [{numero, ligado, relacao, motivo: motivo || null}]});

// Em que sistema e instância o processo está hoje (D-274).
// O que o número diz e o endereço do sistema. Sem captura, é tudo o que se sabe (D-319).
function peloNumero(n, semFicha) {
  if (!n) return "";
  const links = n.sistemas.map((s) => `<a href="${esc(s.link)}" target="_blank" rel="noopener noreferrer">${esc(s.sistema)}</a>`).join(" · ");
  const ditos = [n.tribunal, n.uf, n.ano, "nasceu em: " + n.nasceu_em].filter(Boolean).join(", ");
  return `<div class="cartao"><h3>${semFicha ? "Pelo número" : "No tribunal"}</h3>${semFicha ? `<div><b>${esc(ditos)}</b></div>` : ""}${links ? `<div class="alt">${semFicha ? "Procure em: " : ""}${links}</div>` : ""}</div>`;
}

// Fase, resultado de hoje, o que foi julgado e o caminho até aqui (D-330, D-331, D-332).
function emQuePonto(c, nota) {
  const resultado = nota.resultado;
  const v = (n) => ((c.indicadores || {})[n] || {}).valor; const dia = (d) => (d ? esc(d.slice(0, 10).split("-").reverse().join("/")) : "sem data");
  const fase = faseESituacao(v("fase"), v("situacao")); const julgados = (c.julgamentos || []).slice().reverse(); const caminho = c.caminho || [];
  if (!fase) return "";
  const g = nota.ganhou; const ganhou = g ? `<p class="alt"><b>${esc(g.dito)}</b>${g.nomes ? ` (${esc(g.nomes.join(", "))})` : ""}. ${esc(g.por_que)}</p>` : "";
  const citar = (x) => (x.evidencia ? `<div class="alt apagado">“${esc(x.evidencia)}”</div>` : "");
  const classe = (c.classes || {}).desatualizada ? `<p class="alt"><span class="chip conflito">classe desatualizada</span> A capa ainda diz ${esc(c.classes.atual.nome)}.</p>` : "";
  return `<div class="cartao"><h3>Em que ponto está</h3><div><b>${esc(fase)}</b>${resultado ? ` · ${esc(resultado)}` : ""}</div>${ganhou}${classe}
    ${julgados.map((j) => `<div class="campo"><div class="apagado">${dia(j.data)}</div><div><span class="chip">${esc(j.especie)}</span> ${esc(j.resultado)} <span class="apagado">· ${esc([j.fase, j.instancia].filter(Boolean).join(", "))}</span>${citar(j)}</div></div>`).join("")}
    ${caminho.length > 1 ? `<details><summary>Caminho (${caminho.length} passos)</summary>${caminho.map((p) => `<div class="campo"><div class="apagado">${dia(p.desde)}</div><div>${esc(faseESituacao(p.fase, p.situacao))}${citar(p)}</div></div>`).join("")}</details>` : ""}</div>`;
}

function ondeTramita(t) {
  if (!t) return "";
  const antes = (t.outros || []).map((o) => `${o.sistema}${o.grau ? " " + o.grau : ""}: ${o.situacao}${o.ate ? " em " + o.ate.split("-").reverse().join("/") : ""}`);
  return `<div class="cartao"><h3>Tramita hoje</h3><div class="campo"><div><b>${esc([t.nome, t.instancia].filter(Boolean).join(", "))}</b></div>
    <div>${t.certeza === "confirmada" ? '<span class="chip confirmado">confirmado por uma fonte</span>' : '<span class="chip">provável, confira</span>'}${t.codigo ? ` <span class="apagado">${esc(t.codigo)}</span>` : ""}
    ${t.evidencia ? `<div class="alt apagado">${esc((t.desde || "").split("-").reverse().join("/"))}: “${esc(t.evidencia)}”</div>` : ""}${antes.length ? `<div class="alt apagado">${esc(antes.join("; "))}</div>` : ""}</div></div></div>`;
}

function inicialDaFicha(i) {
  const varios = i && !i.escolhido && (i.documentos || []).length > 1;
  if (!i || !(i.escolhido || varios || (i.proximos || []).length)) return "";
  const nome = (d) => `${esc(d.nome || "sem nome")} <span class="apagado">id ${esc(d.id || "")}${d.data_juntada ? " · " + esc(quando(d.data_juntada).slice(0, 10)) : ""}</span>`;
  const lista = (docs) => docs.map((d) => `<div>${nome(d)}</div>`).join("");
  return `<div class="cartao"><h3>Petição inicial</h3>
    ${i.escolhido ? `<div class="campo"><div>lida como inicial</div><div>${nome(i.escolhido)}<div class="alt apagado">quem disse: ${esc(i.escolhido.por)}</div></div></div>` : ""}
    ${varios ? `<div class="campo"><div>confira qual é</div><div>${lista(i.documentos)}</div></div>` : ""}
    ${(i.proximos || []).length ? `<div class="campo"><div>entraram no mesmo dia</div><div>${lista(i.proximos)}</div></div>` : ""}
    <p class="apagado">É outra? Anexe a certa com a peça peticao_inicial e o id dela em documento.</p></div>`;
}

function desenhar(nota) {
  const c = nota.consolidado || {campos: {}, conflitos: [], listas: {}, marcos: []};
  const listas = c.listas || {};
  const campos = Object.entries(c.campos).map(([nome, info]) => `
    <div class="campo"><div><b>${esc(nome)}</b>${info.conflito ? ' <span class="chip conflito">conflito</span>' : ""}</div>
      <div>${esc(fmt(info.valor))} <span class="apagado">— ${esc(info.fonte)}</span> <span class="apagado">${observacao(info)}</span>
      ${info.alternativas.map((a) => `<div class="alt apagado">${a.substituido_em ? `substituído em ${esc(quando(a.substituido_em))}:` : (info.conflito ? "outra fonte diz" : "antes:")} <b>${esc(fmt(a.valor))}</b> (${esc(a.fontes.join(", "))}${a.data ? " · " + esc(quando(a.data)) : ""})
        <button class="mini so-admin" data-campo="${esc(nome)}" data-valor="${esc(JSON.stringify(a.valor))}">usar este</button></div>`).join("")}
      ${info.conflito && !info.resolvido_por ? `<div class="alt"><button class="mini so-admin" data-campo="${esc(nome)}" data-valor="${esc(JSON.stringify(info.valor))}">confirmar ${esc(fmt(info.valor))}</button></div>` : ""}
      ${info.resolvido_por ? `<div class="alt"><button class="mini so-admin" data-desfazer="${esc(nome)}">desfazer resolução</button></div>` : ""}
      </div></div>`).join("");
  const partes = (listas.partes || []).map((p) => `<div class="campo"><div>${esc(p.polo)}</div><div>${esc(p.nome)} <span class="apagado">${esc(p.documento || "")} · ${esc(p.fontes.join(", "))}</span>
      ${(p.advogados || []).length ? `<div class="apagado">adv.: ${esc(p.advogados.map((a) => a.nome + (a.oab ? " (" + a.oab + ")" : "")).join(", "))}</div>` : ""}
      ${p.divergencias ? `<div class="apagado">variações: ${esc(Object.entries(p.divergencias).map(([k, v]) => k + ": " + v.join(" | ")).join("; "))}</div>` : ""}</div></div>`).join("");
  const inds = Object.entries(c.indicadores || {}).filter(([n]) => !["fase", "situacao"].includes(n)).map(([nome, i]) => `<div class="campo"><div><b>${esc(nome.replaceAll("_", " "))}</b></div>
      <div>${i.valor === true ? "sim" : esc(fmt(i.valor))} <span class="apagado">· ${esc(quando(i.data).slice(0, 10))}${i.ocorrencias > 1 ? ` · ${i.ocorrencias}× desde ${esc(quando(i.primeira).slice(0, 10))}` : ""} · ${i.origem === "ia" ? "lido por IA: " + esc(i.fonte) : esc(i.lista)}${i.resolvido_por ? " · decidido por " + esc(i.resolvido_por) : ""}</span>
      ${(i.alvos || []).length ? `<div class="apagado">nomeados: ${esc(i.alvos.join("; "))}</div>` : ""}
      ${i.evidencia ? `<div class="alt apagado">“${esc(i.evidencia)}”</div>` : ""}</div></div>`).join("");
  const brl = (v) => Number(v).toLocaleString("pt-BR", {style: "currency", currency: "BRL"});
  const fin = (c.financeiro || []).map((f) => `<div class="campo"><div><b>${esc(f.item.replaceAll("_", " "))}</b></div>
      <div>${esc(brl(f.valor))} <span class="apagado">· ${esc(f.origem)}${f.fonte ? " (" + esc(f.fonte) + ")" : ""}${f.data ? " · " + esc(quando(f.data).slice(0, 10)) : ""}${f.confianca ? " · confiança " + esc(f.confianca) : ""}</span>
      ${f.evidencia ? `<div class="alt apagado">“${esc(f.evidencia)}”</div>` : ""}</div></div>`).join("");
  const anots = Object.entries(c.anotacoes || {}).flatMap(([campo, itens]) => itens.map((a) => `<div class="campo"><div><b>${esc(campo)}</b></div>
      <div>${esc(fmt(a.valor))} <span class="apagado">· ${esc(a.fonte)}${a.gerado_em ? " · " + esc(a.gerado_em.slice(0, 10)) : ""}${a.documento ? " · doc " + esc(a.documento) : ""}${a.categoria ? ` <span class="chip">${esc(a.categoria)}</span>` : ""}</span>
      ${a.evidencia ? `<div class="alt apagado">“${esc(a.evidencia)}”</div>` : ""}</div></div>`)).join("");
  const acessos = (listas.acessos || []).map((a) => `<div class="campo"><div><b>${esc(a.sistema)}</b>${a.grau ? " · " + esc(a.grau) : ""}</div>
      <div>${a.id_interno ? "id " + esc(a.id_interno) : ""} ${a.url && /^https?:\/\//i.test(a.url) ? `<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${esc(a.url)}</a>` : esc(a.url || "")}</div></div>`).join("");
  const marcos = (c.marcos || []).slice().reverse().map((m) => `<div class="campo"><div class="apagado">${esc(quando(m.data).slice(0, 10))}</div><div><span class="chip">${esc(m.marco)}</span> ${esc(m.descricao)}</div></div>`).join("");
  const movs = (listas.movimentos || []).slice().reverse().map((m) => `<div class="campo"><div class="apagado">${esc(quando(m.data_hora))} ${esc(m.grau || "")}${m.documento ? " · doc. " + esc(m.documento) : ""}</div><div>${m.marco ? `<span class="chip">${esc(m.marco)}</span> ` : ""}${esc(m.descricao)}</div></div>`).join("");
  const pubs = (listas.publicacoes || []).slice().reverse().map((p) => `<details><summary>${esc(p.data_disponibilizacao || "sem data")} · ${esc(p.tipo_comunicacao || "publicação")} <span class="apagado">${esc(p.fontes.join(", "))}</span></summary>${Object.entries(p.corrigido || {}).map(([c, v]) => `<div class="alt">corrigido: ${esc(c.replaceAll("_", " "))} = <b>${esc(oQueDiz(v.valor))}</b> <button class="mini so-admin" data-desfazer="publicacao:${esc(p.id)}:${esc(c)}">desfazer</button></div>`).join("")}<div class="texto">${esc(p.texto)}</div></details>`).join("");
  const canceladas = (listas.publicacoes_canceladas || []).slice().reverse().map((p) => `<details><summary>${esc(p.data_disponibilizacao || "sem data")} · cancelada${p.cancelada.em ? " em " + esc(p.cancelada.em) : ""}${p.cancelada.motivo ? ": " + esc(p.cancelada.motivo) : ""}</summary><div class="texto">${esc(p.texto)}</div></details>`).join("");
  const docs = (listas.documentos || []).slice().reverse().map((d) => `<div class="campo"><div class="apagado">${esc(quando(d.data_juntada).slice(0, 10))}</div><div>${esc(d.tipo)} <span class="apagado">${esc(d.nome)}${(d.arquivos || []).map(a => " · " + esc(a.escopo) + (a.paginas ? " (" + esc(a.paginas) + " pág.)" : "")).join("")}${d.tem_texto === false ? " · sem texto (OCR)" : ""}${d.ids ? " · ids " + esc(Object.entries(d.ids).map(([k, v]) => k + " " + v).join(", ")) : ""}</span></div></div>`).join("");
  const regs = nota.registros.map((r) => `<details data-chave="${esc(r.chave)}"><summary><b>${esc(r.chave)}</b> v${r.versao} <span class="apagado">${esc(r.script.nome)}@${r.script.versao} · bruto #${r.bruto.id}${r.bruto.corpo_disponivel ? "" : " (corpo descartado)"}</span>
      <button class="mini so-curador" data-tirar="${r.bruto.id}">tirar este arquivo</button> ${r.versao > 1 ? `<button class="mini" data-versoes="${esc(r.chave)}">ver ${r.versao} versões</button>` : ""}</summary><div class="texto">${esc(JSON.stringify(r.dados, null, 2))}</div><div class="versoes"></div></details>`).join("");
  const pend = nota.pendentes && Object.keys(nota.pendentes).length ? Object.entries(nota.pendentes).map(([k, n]) => `${esc(k)} (${n})`).join(", ") : "";
  $("detalhe").innerHTML = `
    ${escolherVista("completa")}<h2 style="margin:0 0 4px">${esc(nota.entidade)}</h2>
    <p class="apagado">fontes: ${esc(nota.fontes.join(", "))} · tipos: ${esc(nota.tipos.join(", "))}${nota.etiquetas && nota.etiquetas.length ? " · etiquetas: " + esc(nota.etiquetas.join(", ")) : ""}
      ${(listas.origens || []).length ? `<br>de onde veio: ${esc(listas.origens.map((o) => o.fonte + (o.pesquisa ? ` (${o.pesquisa})` : "")).join("; "))}` : ""}
      ${pend ? `<br><span class="chip conflito">aguardando padronização: ${pend}</span>` : ""}
      <br><button class="mini" data-ficha="1">ficha em Markdown</button>
      <button class="mini" data-ab2l="1">Exportar AB2L</button>
      ${eu && eu.cliente ? '<button class="mini" data-modelo="1">no meu formato</button> <button class="mini" data-avisar="1">avisar dado errado</button>' : ""}
      <button class="mini so-admin" data-inspecao="1">Inspecionar capturas mascaradas</button>
      <button class="mini so-curador" data-retirar="1">Retirar da base</button></p>
    ${emQuePonto(c, nota)}${ondeTramita(c.tramitacao)}${peloNumero(nota.pelo_numero, !c.tramitacao)}
    ${confianca(nota.confianca)}
    ${oQueFalta(nota)}
    <div id="ficha"></div>
    ${fontesCortadas(nota)}
    ${audienciasDaFicha(nota.audiencias)}
    ${intimacoesDaFicha(nota.intimacoes)}
    ${processosLigados(nota)}
    <div id="arquivos"></div>
    ${sugestoesDaIA(c.classificacao)}
    <div class="cartao"><h3>Visão consolidada ${c.conflitos.length ? `<span class="chip conflito">${c.conflitos.length} em aberto</span>` : ""}</h3>${campos || '<span class="apagado">nenhum campo</span>'}</div>
    ${Object.entries(c.instancias || {}).map(([grau, fontes]) => `<div class="cartao"><h3>Instância ${esc(grau)}</h3>${Object.entries(fontes).map(([fonte, dados]) => `<div class="campo"><b>${esc(fonte)}</b><div>${esc([dados.classe, dados.orgao_julgador, dados.magistrado].filter(Boolean).join(" · "))}</div></div>`).join("")}</div>`).join("")}
    ${fin ? `<div class="cartao"><h3>Financeiro (cada valor com a origem)</h3>${fin}</div>` : ""}
    ${anots ? `<div class="cartao"><h3>Anotações de fora</h3>${anots}</div>` : ""}
    ${acessos ? `<div class="cartao"><h3>Onde acessar</h3>${acessos}</div>` : ""}
    ${partes ? `<div class="cartao"><h3>Partes</h3>${partes}</div>` : ""}
    ${magistradosDaFicha(c.magistrados)}
    ${inds ? `<div class="cartao"><h3>Indicadores (fato, data e evidência)</h3>${inds}</div>` : ""}
    ${marcos ? `<div class="cartao"><h3>Marcos (${c.marcos.length} de ${(listas.movimentos || []).length} andamentos)</h3>${marcos}</div>` : ""}
    ${pubs ? `<div class="cartao"><h3>Publicações (${listas.publicacoes.length})</h3>${pubs}</div>` : ""}
    ${canceladas ? `<div class="cartao"><h3>Publicações canceladas (${listas.publicacoes_canceladas.length})</h3><p class="apagado">O diário as retirou: não contam em prazo, audiência nem indicador.</p>${canceladas}</div>` : ""}
    ${inicialDaFicha(nota.inicial)}
    ${docs ? `<div class="cartao"><h3>Documentos (${listas.documentos.length})</h3><details><summary class="apagado">índice completo</summary>${docs}</details></div>` : ""}
    ${movs ? `<div class="cartao"><h3>Andamentos (${listas.movimentos.length})</h3><details><summary class="apagado">todos, inclusive o ruído</summary>${movs}</details></div>` : ""}
    <div class="cartao"><h3>Registros por fonte (última versão de cada)</h3>${regs}</div>`;
  if ((listas.arquivos || []).length) mostrarArquivos(nota.entidade).catch(erro);
}

// PDFs da ficha (D-106). Link http(s) abre direto; o que a API guarda na pasta dela é baixado
// com o token, porque uma âncora comum não o levaria.
const SITUACAO = {pronto: "pronto", capturando: "capturando", em_analise: "em análise", nao_deu: "não deu", invalido: "número inválido"};
const COR = {pronto: "confirmado", nao_deu: "conflito", invalido: "conflito"};
const costuma = (p) => p.previsao ? ` · costuma levar ${duracao(p.previsao.tipico_minutos * 60)}` : "";
const emPe = (itens) => `<ul>${itens.map((i) => `<li>${esc(PECAS[i.peca] || i.peca || "captura")}: <span class="chip ${COR[i.situacao] || ""}">${SITUACAO[i.situacao] || esc(i.situacao)}</span> <span class="apagado">${esc(i.motivo || "")}${costuma(i)}</span></li>`).join("")}</ul>`;
const PECAS = {copia_integral: "cópia integral", peticao_inicial: "petição inicial", documento: "documento", dados: "dados", capa: "capa", movimentos: "andamentos"};
async function mostrarArquivos(entidade) {
  const { arquivos } = await api(`/v1/entidades/${encodeURIComponent(entidade)}/arquivos`);
  const alvo = $("arquivos"); if (!alvo || (atual && atual !== entidade)) return;
  alvo.innerHTML = `<div class="cartao"><h3>Arquivos (${arquivos.length})</h3>${arquivos.map((a) => {
    const nome = a.nome || PECAS[a.peca] || a.peca;
    return `<div class="campo"><div>${esc(PECAS[a.peca] || a.peca)}</div><div>${a.link
      ? `<a href="${esc(a.link)}" target="_blank" rel="noopener noreferrer">${esc(nome)}</a>`
      : `<button class="mini" data-arquivo="${esc(a.baixar)}" data-nome="${esc(`${entidade}-${a.peca}.pdf`)}">baixar ${esc(nome)}</button>`}
      ${a.ler ? `<button class="mini" data-ler="${esc(a.ler)}">ler o texto</button>` : ""}
      <span class="apagado">${a.paginas ? esc(a.paginas) + " pág." : ""}${a.documento ? " · doc. " + esc(a.documento) : ""}${a.ler ? "" : " · texto ainda não capturado"}</span><div class="texto" hidden></div></div></div>`;
  }).join("") || '<p class="apagado">nenhum arquivo</p>'}</div>`;
}

// Quem decide no processo, do que mais aparece ao que menos aparece (D-316).
function magistradosDaFicha(juizes) {
  if (!(juizes || []).length) return "";
  const nome = { sentenca: "sentença", decisao: "decisão", despacho: "despacho" };
  const linhas = juizes.map((j) => {
    const atos = Object.entries(j.atos).map(([ato, n]) => `${nome[ato]}: ${n}`).join(" · ");
    return `<div class="campo"><div>${esc(j.grau || "")}</div><div>${esc(j.nome)} <span class="apagado">${esc([atos || `atos: ${j.vezes}`, `último em ${quando(j.ultimo)}`, j.fontes.join(", ")].join(" · "))}</span></div></div>`;
  });
  return `<div class="cartao"><h3>Magistrados</h3>${linhas.join("")}</div>`;
}

// O que sai de uma ficha, em palavras: "2 partes, 14 movimentos".
const oQueSai = (sai) => Object.entries(sai).map(([k, n]) => `${fmt(n)} ${k.replaceAll("_", " ")}`).join(", ") || "nada que outra captura não traga";
async function tirarArquivo(id) {
  const url = `/v1/brutos/${id}/tirar`, s = await enviar(url, {motivo: "ver antes"});
  const motivo = prompt(`Tirar ${s.chave}, o arquivo #${id}?\n\nSai da ficha: ${oQueSai(s.sai)}.${s.processo_some ? " Nenhuma outra captura sustenta este processo: ele some da base." : ""}${s.ficha_refeita ? " A ficha é lida de novo das outras capturas, e algum item pode voltar por elas." : ""}\nNão se desfaz: para ter o arquivo de novo, mande outra vez.\n\nPor quê?`, "arquivo errado");
  if (motivo === null) return;
  await enviar(url, {motivo: motivo.trim(), aplicar: true});
  if (s.processo_some) det(`<p>${esc(s.entidade)} saiu da base com o arquivo.</p>`); else await abrir(s.entidade);
}
async function retirarProcesso(numero) {
  const url = `/v1/entidades/${encodeURIComponent(numero)}/retirar`, s = await enviar(url, {motivo: "ver antes"});
  const motivo = prompt(`Retirar ${numero} da base, a pedido de alguém?\n\nApaga ${s.capturas} captura(s), a ficha, as etiquetas${s.etiquetas.length ? ` (${s.etiquetas.join(", ")})` : ""} e o histórico, e impede que ele volte por robô, relação ou pedido.\n\nQuem pediu e por quê?`);
  if (motivo === null) return;
  if (motivo.trim().length < 3) return erro("Diga quem pediu ou por quê. Nada mudou.");
  if (!digitar(`Os dados de ${numero} não voltam.`, numero)) return;
  await enviar(url, {motivo: motivo.trim(), aplicar: true});
  det(`<p>${esc(numero)} foi retirado. As cópias de segurança antigas ainda o têm até vencerem. Para deixá-lo entrar de novo: Auditoria, Liberar o número.</p>`);
  if (painel === "base") buscar(true);
}

// Mudou depois de conferir: o que seria gravado já não é o que está na tela.
$("detalhe").addEventListener("input", (ev) => { if (ev.target.id.startsWith("ach")) $("achResultado").innerHTML = ""; });
$("detalhe").addEventListener("click", async (ev) => {
  const outro = ev.target.closest("a[data-abrir]"); if (outro) { ev.preventDefault(); return abrir(outro.dataset.abrir); }
  const b = ev.target.closest("button"); if (!b) return;
  if (b.dataset.vista || b.closest(".resumida")) { try { await naResumida(b); } catch (e) { erro(e); } return; }
  if (b.dataset.ler) {
    const alvo = b.parentElement.querySelector(".texto");
    if (!alvo.hidden) { alvo.hidden = true; return; }
    try { const t = await api(b.dataset.ler + "?inteiro=true"); alvo.textContent = t.texto; alvo.hidden = false; } catch (e) { erro(e); }
    return;
  }
  if (b.dataset.tirar || b.dataset.retirar) {
    ev.preventDefault(); erro(); // o botão fica no título do trecho, que abriria
    try { if (b.dataset.tirar) await tirarArquivo(+b.dataset.tirar); else await retirarProcesso(atual); } catch (e) { erro(e); }
    return;
  }
  if (b.dataset.caso || b.dataset.pedirLigado || b.dataset.ligar || b.dataset.relacao) {
    b.disabled = true; erro();
    try {
      if (b.dataset.caso) { await verCaso(); b.remove(); return; }
      if (b.dataset.pedirLigado) {
        const r = await enviar("/v1/processos", {numeros: [b.dataset.pedirLigado], formato: "nenhum", atualizar: true});
        b.outerHTML = emPe(r.itens[0].pedidos); return;
      }
      if (b.dataset.ligar) await ligar(atual, $("ligarNumero").value.trim(), $("ligarRelacao").value);
      else {
        const separar = b.dataset.relacao === "separado"; const motivo = separar ? prompt("Por que não são ligados? (opcional)") : "";
        if (motivo === null) { b.disabled = false; return; }
        await ligar(b.dataset.de, b.dataset.ligado, b.dataset.relacao, motivo.trim());
      }
      await abrir(atual);
    } catch (e) { erro(e); b.disabled = false; }
    return;
  }
  if (b.dataset.pedirFalta || b.dataset.manter) {
    b.disabled = true; erro();
    try {
      if (b.dataset.manter) {
        const r = await enviar("/v1/acompanhamentos", {numero: atual, dias: Number($("manterDias").value)}, "PUT");
        $("pedidoFalta").innerHTML = `<p>Ativado: nova captura a cada ${r.dias} dias. As regras ficam em Processos, Manter atualizado.</p>`;
      } else {
        const r = await enviar("/v1/processos", {numeros: [atual], pecas: b.dataset.pedirFalta.split(","), formato: "nenhum", atualizar: true});
        $("pedidoFalta").innerHTML = emPe(r.itens[0].pedidos);
      }
    } catch (e) { erro(e); b.disabled = false; }
    return;
  }
  if (b.id === "achConferir" || b.id === "achGravar") { b.disabled = true; await processosAchados(b.id === "achGravar"); b.disabled = false; return; }
  if (b.id === "relEnviar") { enviarRelacao(); return; }
  if (b.dataset.arquivo) { ev.stopImmediatePropagation(); erro(); try { await baixar(b.dataset.arquivo, b.dataset.nome); } catch (e) { erro(e); } return; }
  if (b.dataset.baixarConsultar) {
    try { await baixar(`/v1/listas/${encodeURIComponent(b.dataset.baixarConsultar)}/consultar?dias=${b.dataset.dias}`, `consultar-${b.dataset.baixarConsultar}.txt`); } catch (e) { erro(e); }
    return;
  }
  if (b.dataset.pedirEtiqueta) {
    try {
      const corpo = (peca) => JSON.stringify({etiqueta: b.dataset.pedirEtiqueta, peca, lote: b.dataset.pedirEtiqueta, se_mais_velho_que_dias: Number(b.dataset.dias)});
      const capa = await api("/v1/pedidos:lote", {method: "POST", body: corpo("capa")});
      const movs = await api("/v1/pedidos:lote", {method: "POST", body: corpo("movimentos")});
      $("relPedidos").innerHTML = `<p>Pedidos criados: capa ${capa.criados}, andamentos ${movs.criados}
        (já em aberto: ${capa.ja_abertos + movs.ja_abertos}; já atualizados: ${capa.recentes + movs.recentes}).</p>`;
    } catch (e) { erro(e); }
    return;
  }
  if (b.dataset.abrirEtiqueta) { await iniciar(); $("etiqueta").value = b.dataset.abrirEtiqueta; trocar("base"); return; }
  if (!atual) return;
  ev.preventDefault();
  try {
    if (b.dataset.ab2l || b.dataset.inspecao) {
      const alvo = atual;
      const id = encodeURIComponent(alvo);
      const saida = await api(b.dataset.ab2l ? `/v1/entidades/${id}/ab2l` : `/v1/operacao/capturas/${id}?sanitizar=true`);
      if (atual !== alvo) return;
      const texto = JSON.stringify(b.dataset.ab2l ? saida.dados : saida, null, 2);
      $("ficha").innerHTML = `<div class="cartao"><h3>${b.dataset.ab2l ? "AB2L · processo-v2" : "Capturas e parsers · revise antes de compartilhar"} <button class="mini" data-copiar="1">copiar JSON</button></h3><pre class="texto"></pre></div>`;
      $("ficha").querySelector("pre").textContent = texto;
      $("ficha").dataset.md = texto;
      return;
    }
    if (b.dataset.avisar) {
      const texto = (prompt("O que está errado ou faltando neste processo?") || "").trim();
      if (!texto) return;
      const r = await enviar("/v1/sinais", {categoria: "dado_errado", texto, entidade: atual, contexto: {via: "painel"}});
      $("ficha").innerHTML = `<p class="aviso info">Aviso #${r.id} registrado. A equipe vai conferir.</p>`;
      return;
    }
    if (b.dataset.modelo) {
      const texto = JSON.stringify(await api(`/v1/entidades/${encodeURIComponent(atual)}?formato=modelo`), null, 2);
      $("ficha").innerHTML = `<div class="cartao"><h3>No meu formato <button class="mini" data-copiar="1">copiar JSON</button></h3><pre class="texto"></pre></div>`;
      $("ficha").querySelector("pre").textContent = texto;
      $("ficha").dataset.md = texto;
      return;
    }
    if (b.dataset.ficha) {
      const md = await api(`/v1/entidades/${encodeURIComponent(atual)}?formato=md`, {}, true);
      $("ficha").innerHTML = `<div class="cartao"><h3>Ficha (Markdown) <button class="mini" data-copiar="1">copiar</button></h3><div class="texto" style="max-height:none">${esc(md)}</div></div>`;
      $("ficha").dataset.md = md;
      return;
    }
    if (b.dataset.copiar) { await navigator.clipboard.writeText($("ficha").dataset.md || ""); b.textContent = "copiado"; return; }
    if (b.dataset.versoes) {
      const { versoes } = await api(`/v1/chaves/${encodeURIComponent(b.dataset.versoes)}/versoes`);
      const alvo = b.closest("details"); alvo.open = true;
      alvo.querySelector(".versoes").innerHTML = versoes.map((v) => `<details><summary>v${v.versao} · ${esc(new Date(v.publicado_em * 1000).toLocaleString("pt-BR"))} · ${esc(v.script.nome)}@${esc(v.script.versao)}</summary><div class="texto">${esc(JSON.stringify(v.dados, null, 2))}</div></details>`).join("");
      return;
    }
    if (b.dataset.recapturar) {
      const r = await enviar("/v1/pedidos:lote", {itens: ["capa", "movimentos"].map((peca) => ({entidade: atual, peca, sistema: b.dataset.recapturar}))});
      b.textContent = r.criados ? "pedido feito" : "já estava pedido"; b.disabled = true; return;
    }
    if (b.dataset.desfazer) await api(`/v1/entidades/${encodeURIComponent(atual)}/resolucoes/${encodeURIComponent(b.dataset.desfazer)}`, {method: "DELETE"});
    else if (b.dataset.campo) {
      const motivo = prompt("Motivo (opcional):") ?? undefined;
      await api(`/v1/entidades/${encodeURIComponent(atual)}/resolucoes`, {method: "POST", body: JSON.stringify({campo: b.dataset.campo, valor: JSON.parse(b.dataset.valor), motivo: motivo || null})});
    }
    await abrir(atual);
  } catch (e) { erro(e); }
});
