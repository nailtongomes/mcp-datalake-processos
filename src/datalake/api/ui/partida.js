// Detalhe de proposta, entrada do cliente, e os botões da página; roda por último.
$("lista").addEventListener("click", (ev) => {
  const cb = ev.target.closest("input.sel");
  if (cb) { cb.checked ? selecionadas.add(cb.dataset.e) : selecionadas.delete(cb.dataset.e); contar(); return; }
  const tr = ev.target.closest("tr.linha"); if (tr) abrir(tr.dataset.e);
});
$("todos").addEventListener("change", (ev) => {
  document.querySelectorAll("input.sel").forEach((cb) => { cb.checked = ev.target.checked; cb.checked ? selecionadas.add(cb.dataset.e) : selecionadas.delete(cb.dataset.e); }); contar();
});
$("ePedidos").addEventListener("click", verPedidos);
document.querySelectorAll(".etapa[data-painel]").forEach((el) => el.addEventListener("click", () => trocar(el.dataset.painel)));
$("eBase").addEventListener("dblclick", () => { $("conflitos").checked = true; trocar("base"); });
$("entrar").onclick = async () => {
  token = $("token").value.trim();
  if (!token) return;
  $("entrar").disabled = true;
  try { await iniciar(); } finally { $("entrar").disabled = false; }
};
$("token").addEventListener("keydown", (ev) => { if (ev.key === "Enter") $("entrar").click(); });
$("sair").onclick = () => { sessionStorage.removeItem("datalake-token"); token = ""; location.reload(); };
$("buscar").onclick = () => buscar(true);
$("q").addEventListener("keydown", (ev) => { if (ev.key === "Enter") buscar(true); });
$("etiqueta").addEventListener("keydown", (ev) => { if (ev.key === "Enter") buscar(true); });
$("mais").onclick = () => buscar(false);
$("nosTextos").onchange = () => { if ($("q").value.trim()) buscar(true); };
$("aplicar").onclick = () => etiquetar(false);
$("remover").onclick = () => etiquetar(true);
$("apagarEtiqueta").onclick = apagarEtiqueta;
$("relacao").onclick = relacao;
$("csv").onclick = baixarCsv;
$("pedirFiltro").onclick = pedirDoFiltro;
$("maisFiltros").addEventListener("toggle", (ev) => { if (ev.target.open) contarFiltros(); });
$("tem").onchange = () => buscar(true);
for (const k of ["fase", "situacao", "desfecho"]) $(k).onchange = () => buscar(true);
$("falta").onchange = () => buscar(true);
$("inicial").onchange = () => buscar(true);
for (const id of ["soNumero", "fonte", "tribunal", "uf", "ano", "nasceu_em"]) $(id).onchange = () => buscar(true);

// O que quem propôs viu nos arquivos dele (D-263). É a palavra dele: quem prova é a comparação daqui.
function deFora(c) {
  if (!c) return "";
  const campos = (titulo, x) => Object.keys(x).length ? `<div class="campo"><span>${titulo}</span><span>${Object.entries(x).sort((a, b) => b[1] - a[1]).slice(0, 12).map(([k, n]) => `${esc(k)} <span class="apagado">em ${n}</span>`).join("; ")}</span></div>` : "";
  return `<div class="cartao"><h3>Na máquina de quem propôs: ${c.arquivos} arquivo(s)</h3>${campos("situação", c.situacoes)}${campos("ganhou", c.ganhou)}${campos("perdeu", c.perdeu)}${campos("mudou", c.mudou)}</div>`;
}

async function verProposta(id) {
  const [p, codigo] = await Promise.all([api(`/v1/propostas/${id}`), api(`/v1/propostas/${id}/codigo`, {}, true)]);
  const a = p.avaliacao || {};
  const lista = (titulo, itens, classe) => itens && itens.length ? `<div class="cartao"><h3>${titulo}</h3><ul>${itens.map((x) => `<li class="${classe || ""}">${esc(typeof x === "string" ? x : JSON.stringify(x))}</li>`).join("")}</ul></div>` : "";
  const aberta = p.estado === "avaliada";
  const podeAprovar = a.aprovavel && (!aberta || a.isolamento);
  const teste = a.backtest || {};
  const desfaz = p.estado === "aprovada" && !a.reversao && eu.papel === "curador";
  det(`<div class="cartao"><h3 class="nome">proposta #${p.id} · ${esc(p.nome)}@${p.versao} <span class="chip ${podeAprovar ? "confirmado" : "conflito"}">${podeAprovar ? "aprovável" : a.so_perda ? "tira dado" : "bloqueada"}</span></h3>
      <div class="campo"><span>autor</span><span>${esc(p.autor)}</span></div><div class="campo"><span>estado</span><span>${esc(p.estado)}${p.decidido_por ? ` por ${esc(p.decidido_por)}` : ""}</span></div>
      ${aberta && a.esteira ? `<div class="campo"><span>esteira</span><span>${esc(prazoDaEsteira(a.esteira))}</span></div>` : ""}
      ${a.motivo ? `<div class="campo"><span>o que melhora</span><span>${esc(a.motivo)}</span></div>` : ""}
      <div class="campo"><span>execuções</span><span>${a.extracoes_ok ?? "–"} ok · exemplos ${a.exemplos?.total != null ? `${a.exemplos.ok}/${a.exemplos.total}` : "–"}</span></div>
      ${aberta ? `<div class="filtros" style="margin-top:8px"><input id="pMotivo" placeholder="motivo (fica na auditoria)" size="30">
        <button class="primario" id="pAprovar" ${!podeAprovar ? "disabled" : ""} ${a.so_perda ? "hidden" : ""}>Aprovar</button>
        ${!podeAprovar && a.so_perda && a.isolamento ? '<button class="primario" id="pAceitar">Aprovar aceitando a perda</button>' : ""}
        <button id="pRecusar">Recusar</button></div>` : ""}
      ${a.vigia ? `<div class="campo"><span>depois da troca</span><span>${esc(a.vigia.piora || (a.vigia.situacao === "ok" ? "lê tão bem ou melhor" : "observando"))} <span class="apagado">em ${a.vigia.capturas} captura(s)</span></span></div>` : ""}
      ${a.reversao ? '<div class="campo"><span>desfeita</span><span>voltou a valer o parser anterior</span></div>' : ""}
      ${desfaz ? '<div class="filtros" style="margin-top:8px"><input id="pMotivo" placeholder="motivo (fica na auditoria)" size="30"><button id="pDesfazer">Desfazer</button></div>' : ""}</div>
    ${lista("segurança (não aprova nem forçando)", a.seguranca, "conflito")}${lista("bloqueios", (a.bloqueios || []).filter((b) => !(a.seguranca || []).includes(b)))}
    ${aberta && !a.isolamento && a.aprovavel ? "<p>Reenvie para avaliação isolada antes de aprovar.</p>" : ""}
    ${teste.capturas != null ? `<div class="cartao"><h3>Comparação em ${teste.capturas} capturas</h3>
      ${teste.onde_falta ? `${teste.onde_falta} delas de fichas em que falta algum dado · ` : ""}${teste.ganhos != null ? `${teste.ganhos} com dado novo · ` : ""}${teste.perdas ?? "–"} com perda de dados · ${teste.trocas ?? "–"} trocas de script · ${teste.piorou} pioras</div>` : ""}
    ${deFora(a.comparacao)}
    ${teste.perde && Object.keys(teste.perde).length ? `<div class="cartao"><h3>O que este script deixa de trazer</h3><ul>${Object.entries(teste.perde).map(([campo, n]) => `<li>${esc(campo)} <span class="apagado">em ${n} captura(s)</span></li>`).join("")}</ul>
      ${(teste.exemplos?.mudou || []).filter((x) => x.perde).map((x) => `<div class="grupo"><button class="mini" data-abrir="${esc(x.entidade)}">${esc(x.entidade)}</button> ${esc(x.perde.slice(0, 8).join("; "))}</div>`).join("")}</div>` : ""}
    ${teste.ganha && Object.keys(teste.ganha).length ? `<div class="cartao"><h3>O que este script passa a trazer</h3><ul>${Object.entries(teste.ganha).map(([campo, n]) => `<li>${esc(campo)} <span class="apagado">em ${n} captura(s)</span></li>`).join("")}</ul></div>` : ""}
    ${lista("Campos alterados", (teste.exemplos?.mudou || []).map((x) => x.entidade && x.campos ? `${x.entidade}: ${x.campos.join(", ")}` : x))}
    <div class="cartao"><h3>Avaliação completa</h3><details><summary>ver JSON</summary>${json(a)}</details></div>
    <div class="cartao"><h3>Código</h3>${codigoHtml(codigo)}</div>`);
  if (!aberta && !desfaz) return;
  const decidir = async (caminho, corpo, pergunta) => {
    erro(); if (!confirm(pergunta)) return;
    try { await enviar(caminho, {motivo: $("pMotivo").value.trim() || null, ...corpo}); await OPERACAO[painel === "propostas" ? "propostas" : painel === "hoje" ? "hoje" : "parsers"](); await verProposta(id); contadores(); } catch (e) { erro(e); }
  };
  if (desfaz) { $("pDesfazer").onclick = () => { if ($("pMotivo").value.trim().length < 3) return erro("Informe o motivo de desfazer."); decidir(`/v1/propostas/${id}/reverter`, {}, `Desfazer ${p.nome}@${p.versao}? Volta a valer o parser anterior, e as fichas que ele leu são relidas.`); }; return; }
  if ($("pAceitar")) $("pAceitar").onclick = () => { if ($("pMotivo").value.trim().length < 3) return erro("Informe o motivo de aceitar a perda."); decidir(`/v1/propostas/${id}/aprovar`, {aceitar_perdas: true}, `Aprovar ${p.nome}@${p.versao} mesmo deixando de trazer o que está na lista?`); };
  document.querySelectorAll("#detalhe [data-abrir]").forEach((b) => b.onclick = () => abrir(b.dataset.abrir));
  $("pAprovar").onclick = () => decidir(`/v1/propostas/${id}/aprovar`, {}, `Aprovar ${p.nome}@${p.versao}? Vale na hora e as pendências do formato voltam à fila.`);
  $("pRecusar").onclick = () => decidir(`/v1/propostas/${id}/recusar`, {}, `Recusar ${p.nome}@${p.versao}?`);
}

async function iniciarCliente() {
  // Token leitor@cliente (D-78): sem áreas, esteira nem curadoria.
  try {
    const k = await api("/v1/carteira");
    $("resumo").textContent = k.geral ? `${k.cliente}: visão geral, ${k.processos} processo(s)` : `Carteira de ${k.cliente}: ${k.processos} processo(s) em ${k.etiquetas.length} etiqueta(s)`;
    $("etiquetasConhecidas").innerHTML = k.etiquetas.map((e) => `<option value="${esc(e.etiqueta)}">${esc(e.etiqueta)} (${e.processos})</option>`).join("");
    semSql = !k.consulta_sql || eu.solicitar !== undefined; // SQL é do token de papel, não do compartilhado
  } catch (e) { erro(e); }
  if (eu.aviso) $("resumo").textContent += ` · ${eu.aviso}`;
  if (eu.travado) erro(eu.travado);
  try {
    const { indicadores } = await api("/v1/analises/colunas");
    $("tem").innerHTML = '<option value="">qualquer indicador</option>' + indicadores.filter((i) => !["fase", "situacao"].includes(i)).map((i) => `<option value="${esc(i)}">${esc(i.replaceAll("_", " "))}</option>`).join("");
  } catch (e) { /* sem análises */ }
  const pedido = doLink();
  trocar(pedido ? "base" : "inicio");
  if (pedido) procurar(pedido).catch(erro);
}
addEventListener("hashchange", () => { if (token && eu && eu.papel !== "supervisor") { const n = doLink(); if (n) { trocar("base"); (eu.papel === "leitor" ? procurar(n) : abrir(n)).catch(erro); } } });

// Uma caixa só: número abre (ou oferece pedir); o resto é busca.
async function procurar(texto) {
  if (!texto) return;
  erro();
  if (!/^[\d.\-\/\s]{15,}$/.test(texto) || [11, 14].includes(texto.replace(/\D/g, "").length)) { $("q").value = texto; $("etiqueta").value = ""; return trocar("base"); }
  try { const nota = await api("/v1/entidades/" + encodeURIComponent(texto)); atual = nota.entidade; desenhar(nota); if (innerWidth <= 900) $("detalhe").scrollIntoView(); return; }
  catch (e) { if (e.status === 422) return det(`<h2>Confira o número</h2><p>${esc(e.message)}</p>`); if (e.status !== 404) throw e;
    if (e.corpo.situacao) return det(`<h2>${esc(texto)}</h2><p>Você já pediu este processo.</p>${emPe(e.corpo.pedidos)}`); }
  det(`<h2>${esc(texto)}</h2><p>Não está na sua carteira, ou ainda não foi capturado.</p>${podePedir() ? '<button class="primario" id="pedirEste">Pedir este processo</button>' : "<p>Este acesso não faz pedidos: fale com quem o forneceu.</p>"}`);
  if ($("pedirEste")) $("pedirEste").onclick = async () => {
    $("pedirEste").disabled = true;
    try {
      const {itens: [i]} = await enviar("/v1/processos", {numeros: [texto], formato: "nenhum"});
      if (i.situacao === "pronto") return abrir(i.numero);
      det(`<h2>${esc(i.numero)}</h2><p>Pedido feito. Quando chegar, aparece aqui e em Meus pedidos.</p>${emPe(i.pedidos)}${i.aviso ? `<p class="aviso alerta">${esc(i.aviso)}</p>` : ""}`);
    } catch (e) { erro(e); }
  };
}

$("abas").addEventListener("click", (ev) => { const b = ev.target.closest("button[data-aba]"); if (b) trocar(b.dataset.aba); });
$("conjuntos").addEventListener("click", (ev) => { const c = ev.target.closest("button")?.dataset.conjunto; if (c) trocar(ultimaAba[c] || CONJUNTOS[c].find((a) => permitida(document.querySelector(`#abas [data-aba="${a}"]`)))); });
$("areas").addEventListener("click", (ev) => { const b = ev.target.closest("button[data-area]"); if (b) trocar(ultimaAba[b.dataset.area] || daArea(b.dataset.area)[0].dataset.aba); });
$("fechar").onclick = () => { atual = null; $("detalhe").innerHTML = ""; document.querySelectorAll("tr.ativa,.grupo.ativo").forEach((e) => e.classList.remove("ativa", "ativo")); };
$("ir").onsubmit = (ev) => {
  ev.preventDefault(); const texto = $("irTexto").value.trim(); if (!texto) return;
  $("etiqueta").value = ""; $("q").value = texto; trocar("base");
  if (texto.replace(/\D/g, "").length === 20) abrir(texto).catch(erro);
};
// Voltou à aba depois de um tempo: os números se atualizam, e Hoje também se nada estiver aberto.
addEventListener("visibilitychange", () => {
  if (document.hidden || !document.body.classList.contains("equipe") || document.body.classList.contains("supervisor") || Date.now() - contados < 300000) return;
  contadores(); if (painel === "hoje" && !$("detalhe").innerHTML) OPERACAO.hoje().catch(erro);
});
$("topo").onclick = () => scrollTo({top: 0, behavior: "smooth"});
addEventListener("scroll", () => $("topo").classList.toggle("visivel", scrollY > 500), {passive: true});
if (token) { $("token").value = token; $("entrar").click(); }  // recarregou a página: continua
