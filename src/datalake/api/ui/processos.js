// Formatos pendentes, lista de processos, busca, etiquetas e relação.
// --- Etapa 2: formatos pendentes -----------------------------------------------------------
async function pendencias() {
  erro();
  try {
    await emPaginas($("grupos"), seguindo("/v1/grupos?estado=aberto&limite=50"), ({grupos}) => grupos.length ? grupos.map((g) => `
      <div class="grupo" data-grupo="${g.id}">
        <div><b>grupo #${g.id}</b> <span class="chip conflito">${esc(g.motivo)}</span> <span class="chip">${esc(g.fonte)}</span> <span class="chip">${esc(g.tipo)}</span> <span class="chip">${esc(g.formato)}</span></div>
        <div class="apagado">${g.itens} item(ns) parado(s) · há ${idade(g.idade_seconds)}${g.reaberturas ? ` · reaberto ${g.reaberturas}x` : ""}</div>
        ${g.ultimo_erro ? `<div class="apagado">erro: ${esc(g.ultimo_erro).slice(0, 300)}</div>` : ""}
        ${g.exemplo ? `<div class="texto" style="max-height:90px">${esc(g.exemplo.trecho || "")}</div>` : ""}
        <div class="alt acoes">${g.itens ? `<button class="mini" data-abrir-grupo="${g.id}">ver ${g.itens > 1 ? `os ${g.itens} arquivos` : "o arquivo"} e decidir</button>` : ""}
          <button class="mini" data-reprocessar="${g.id}" title="depois que um parser novo entrar">ler de novo</button></div>
      </div>`).join("") : '<p class="apagado">Nenhum formato pendente: tudo o que chegou foi padronizado.</p>');
  } catch (e) { erro(e); }
}

$("grupos").addEventListener("click", async (ev) => {
  const b = ev.target.closest("button"); if (!b) return;
  try {
    if (b.dataset.abrirGrupo) {
      document.querySelectorAll(".grupo").forEach((g) => g.classList.toggle("ativo", g.dataset.grupo === b.dataset.abrirGrupo));
      await abrirGrupo(+b.dataset.abrirGrupo, pendencias);
    } else if (b.dataset.reprocessar) {
      const r = await api(`/v1/grupos/${b.dataset.reprocessar}/reprocessar`, {method: "POST"});
      erro(`${r.reprocessados ?? 0} item(ns) de volta à fila`); setTimeout(iniciar, 1500);
    }
  } catch (e) { erro(e); }
});

// Os arquivos parados de um formato, um a um: mandar consertar ou descartar (D-275). Abre em
// Pendências e em Hoje; ``depois`` refaz a tela de onde se veio.
async function abrirGrupo(id, depois) {
  const curador = eu.papel === "curador";
  det(`<h2>Pendência #${id}</h2><p>Nenhum parser entendeu ${curador ? "estes arquivos. É dado de processo? Mande consertar: a IA de desenvolvimento faz o parser. Veio por engano? Descarte: sai da fila e, por 30 dias, volta pela Auditoria." : "estes arquivos. Quem descarta é o curador."}</p>
    ${curador ? '<p class="acoes"><button class="mini" data-todos="1">descartar todos</button> <button class="mini" data-consertar="1">é para consertar</button></p>' : ""}<div id="grupoItens"></div>`);
  let quantos = 0;
  await emPaginas($("grupoItens"), seguindo(`/v1/grupos/${id}/itens?limite=50`), ({itens}) => { quantos += itens.length; return itens.map((x) => `<div class="grupo"><div><b>${esc(x.entidade)}</b> <span class="apagado">${esc(x.chave)} · ${data(x.recebido_em)} · ${fmt(Math.ceil(x.tamanho / 1024))} KB</span>${x.reservado ? ' <span class="chip">um agente está com ele</span>' : ""}</div>
    <div class="texto" style="max-height:90px">${esc(x.trecho || "")}</div>
    <div class="alt acoes"><button class="mini" data-inteiro="${x.id}">ver inteiro</button>${curador && !x.reservado ? ` <button class="mini" data-descartar="${x.id}">descartar só este</button>` : ""}</div></div>`).join("") || '<p class="apagado">Nada parado aqui: já foi lido ou descartado.</p>'; });
  $("detalhe").onclick = async (ev) => {
    const b = ev.target.closest("button"); if (!b) return;
    erro();
    try {
      if (b.dataset.inteiro) {
        const bruto = await api(`/v1/brutos/${b.dataset.inteiro}?conteudo=true`);
        let conteudo = bruto.conteudo ?? "(conteúdo indisponível)";
        try { conteudo = JSON.stringify(JSON.parse(conteudo), null, 2); } catch (_) { /* não é JSON */ }
        const alvo = b.closest(".grupo").querySelector(".texto");
        alvo.style.maxHeight = "none"; alvo.textContent = `${bruto.erro ? `Por que parou: ${bruto.erro}\n\n` : ""}${conteudo}`; b.remove(); return;
      }
      if (b.dataset.consertar) { await enviar(`/v1/grupos/${id}/manter`); det("<p>Fica para a IA de desenvolvimento. Hoje pergunta de novo em 30 dias se continuar parada.</p>"); await depois(); return; }
      if (!b.dataset.descartar && !b.dataset.todos) return;
      const n = b.dataset.todos ? (await api("/v1/grupos?estado=aberto&limite=500")).grupos.find((g) => g.id === id)?.itens ?? quantos : 1;
      const motivo = prompt(`${n === 1 ? "Sai 1 arquivo" : `Saem ${n} arquivos`} da fila. Dá para desfazer na Auditoria por 30 dias.\n\nPor quê?`, "arquivo errado");
      if (motivo === null) return;
      if (motivo.trim().length < 3) return erro("Diga o motivo, em poucas palavras. Nada mudou.");
      await enviar(b.dataset.todos ? `/v1/grupos/${id}/descartar` : `/v1/brutos/${b.dataset.descartar}/descartar`, {motivo: motivo.trim()});
      if (n > 1 || quantos <= 1) det(`<p>${n === 1 ? "Descartado" : `Descartados ${n} arquivos`}. Foi engano? Operação, Auditoria, Desfazer.</p>`); else await abrirGrupo(id, depois);
      await depois(); contadores();
    } catch (e) { erro(e); }
  };
}

// --- Etapa 4: base consolidada -------------------------------------------------------------
async function buscar(doZero) {
  erro();
  if (doZero) { cursor = null; comAntigos = doZero === "antigos"; $("lista").innerHTML = ""; selecionadas.clear(); contar(); }
  if ($("nosTextos").checked) return buscarNosTextos().catch(erro);
  const p = filtroParams(); p.set("limite", "50");
  if (cursor) p.set("depois_de", cursor);
  try {
    const r = await api("/v1/entidades?" + p);
    for (const e of r.itens) $("lista").insertAdjacentHTML("beforeend", linha(e));
    cursor = r.proximo; $("mais").hidden = !cursor;
  } catch (e) { erro(e); }
}

// Dentro das publicações, dos andamentos e das petições (D-158): um processo por linha, com o trecho.
const ONDE = {publicacoes: "publicação", andamentos: "andamento", arquivos: "arquivo"};
// O processo parado há muito tempo fica na base auxiliar, e a busca só vai lá se pedirem (D-303).
let comAntigos = false;
async function buscarNosTextos() {
  const p = new URLSearchParams({q: $("q").value.trim(), limite: "20", depois_de: String(cursor || 0)});
  if (p.get("q").length < 2) return erro("Diga o que procurar nos textos.");
  if ($("etiqueta").value) p.set("etiqueta", $("etiqueta").value);
  if ($("novidades").value) p.set("desde", $("novidades").value);
  if (comAntigos) p.set("antigos", "true");
  const r = await api("/v1/textos?" + p);
  $("lista").insertAdjacentHTML("beforeend", r.itens.map((i) => `<tr class="linha" data-e="${esc(i.numero)}"><td></td><td><b>${esc(i.numero)}</b><div class="apagado">${esc(i.classe || "")}</div></td><td colspan="4">${i.achados.map((a) =>
    `<div><span class="chip">${esc(a.nome || ONDE[a.onde])}</span> <span class="apagado">${esc(a.data || "")}</span> ${esc(a.trecho)}</div>`).join("")}${i.total > i.achados.length ? `<div class="apagado">e mais ${i.total - i.achados.length}</div>` : ""}</td></tr>`).join(""));
  cursor = r.proximo; $("mais").hidden = !cursor;
  if (!$("lista").children.length && !cursor) $("lista").innerHTML = '<tr><td colspan="6" class="apagado">Nenhum texto tem todas essas palavras.</td></tr>';
  if (r.antigos_fora && !cursor) {
    $("lista").insertAdjacentHTML("beforeend", '<tr><td colspan="6" class="apagado">Os processos parados há muito tempo ficaram de fora. <button class="mini" id="verAntigos">Procurar também neles</button></td></tr>');
    $("verAntigos").onclick = () => buscar("antigos");
  }
}

// O mesmo filtro serve para listar, etiquetar tudo, exportar e contar.
function filtroCorpo() {
  const f = {};
  if ($("q").value) f.q = $("q").value;
  if ($("etiqueta").value) f.etiqueta = $("etiqueta").value;
  if ($("conflitos").checked) f.conflitos = true;
  if ($("soNumero").checked) f.so_numero = true;
  for (const k of ["fonte", "tribunal", "uf"]) if ($(k).value) f[k] = $(k).value;
  for (const k of ["ano", "nasceu_em"]) if ($(k).value) f[k] = +$(k).value;
  if ($("semEtiqueta").checked) f.sem_etiqueta = true;
  if ($("tem").value) f.tem = [$("tem").value];
  for (const k of ["fase", "situacao", "desfecho", "vencedor"]) if ($(k).value) f[k] = $(k).value;
  if ($("falta").value) f.falta = $("falta").value;
  if ($("inicial").value) f.inicial = $("inicial").value;
  if ($("novidades").value) f.novidades_desde = $("novidades").value;
  return f;
}
function filtroParams() {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(filtroCorpo())) (Array.isArray(v) ? v : [v]).forEach((x) => p.append(k, String(x)));
  return p;
}

// Quantos há em cada escolha, contado só quando alguém abre os filtros. A família junta os sistemas
// de um nome só: "pje" acha todos os PJe (D-321).
const FAMILIAS = ["pje", "eproc", "esaj", "projudi", "djen", "datajud"];
let filtrosContados = false;
async function contarFiltros() {
  if (filtrosContados) return;
  filtrosContados = true;
  try {
    const de = (por) => api("/v1/analises/contagem?por=" + por).then((r) => r.grupos.filter((g) => ![null, ""].includes(g[por])));
    const zerados = api("/v1/analises/contagem?por=so_numero&so_numero=true").then((r) => { $("nSoNumero").textContent = fmt(r.total); });
    const [fontes, ...outros] = await Promise.all(["fonte", "tribunal", "uf", "ano", "nasceu_em"].map(de));
    const opcao = (v, n, nome = v) => `<option value="${esc(v)}">${esc(nome)} (${fmt(n)})</option>`;
    const familias = FAMILIAS.filter((f) => fontes.filter((g) => g.fonte.split("-").includes(f)).length > 1);
    $("fonte").insertAdjacentHTML("beforeend", familias.map((f) => `<option value="${f}">todos os ${f}</option>`).join("") + fontes.map((g) => opcao(g.fonte, g.entidades)).join(""));
    ["tribunal", "uf", "ano"].forEach((k, i) => $(k).insertAdjacentHTML("beforeend", outros[i].sort((a, b) => k === "ano" ? b.ano - a.ano : String(a[k]).localeCompare(b[k])).filter((g) => k !== "uf" || !g.uf.includes(" ou ")).map((g) => opcao(g[k], g.entidades)).join("")));
    $("nasceu_em").insertAdjacentHTML("beforeend", outros[3].map((g) => opcao(g.nasceu_em, g.entidades, "nasceu em: " + NASCEU[g.nasceu_em])).join(""));
    await zerados;
  } catch (e) { filtrosContados = false; erro(e); }
}
const NASCEU = {1: "1ª instância", 2: "2ª instância", 3: "tribunal superior"};

async function pedirDoFiltro() {
  const corpo = {filtro: filtroCorpo(), pecas: ["dados"], lote: "filtro"};
  if (!Object.keys(corpo.filtro).length) return erro("Escolha ao menos um filtro: sem ele seria a base inteira.");
  erro();
  try {
    const s = await enviar("/v1/pedidos:lote", {...corpo, simular: true});
    if (!s.criados) return erro("Nada a pedir: o que o filtro mostra já está na fila.");
    if (!confirm(`Pedir aos robôs ${fmt(s.criados)} captura(s), a capa e os andamentos de cada processo?${s.restam ? `\nOutros ${fmt(s.restam)} processos ficam para a próxima vez.` : ""}`)) return;
    const r = await enviar("/v1/pedidos:lote", corpo);
    erro(`${fmt(r.criados)} pedido(s) na fila`);
  } catch (e) { erro(e); }
}

function linha(e) {
  const resumo = e.resumo || {};
  return `<tr class="linha" data-e="${esc(e.entidade)}">
    <td><input type="checkbox" class="sel so-admin" data-e="${esc(e.entidade)}" ${selecionadas.has(e.entidade) ? "checked" : ""}></td>
    <td><b>${esc(e.entidade)}</b>${e.fase ? ` <span class="chip">${esc(faseESituacao(e.fase, e.situacao))}</span>` : ""}${e.conflitos ? ` <span class="chip conflito">${e.conflitos} conflito${e.conflitos > 1 ? "s" : ""}</span>` : ""}
      <div class="apagado">${[resumo.classe, resumo.orgao_julgador, e.tramitacao || resumo.tribunal, !e.tramitacao && e.nasceu_em > 1 && "nasceu em: " + NASCEU[e.nasceu_em]].filter(Boolean).map(esc).join(" · ")}</div></td>
    <td class="apagado">${(e.partes || []).map(esc).join("<br>")}</td>
    <td class="apagado">${esc((e.ultimo_evento || "").slice(0, 10))}</td>
    <td>${(e.fontes || []).map((f) => `<span class="chip">${esc(f)}</span>`).join("")}</td>
    <td>${(e.etiquetas || []).map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</td></tr>`;
}

function contar() { if (selecionadas.size) $("emLote").open = true; $("selecionadas").textContent = `${selecionadas.size} selecionada${selecionadas.size === 1 ? "" : "s"}`; }

async function etiquetar(remover) {
  const etiqueta = $("novaEtiqueta").value.trim();
  const lista = etiqueta.split(/[;,]/).map((t) => t.trim()).filter(Boolean);  // "a;b" = duas
  const tudo = $("alcance").value === "filtro";
  if (!etiqueta || (!tudo && !selecionadas.size)) { erro("escolha processos (ou 'tudo o que o filtro mostra') e informe a etiqueta"); return; }
  if (tudo && !confirm(`${remover ? "Remover" : "Aplicar"} a etiqueta "${etiqueta}" em TODOS os processos do filtro atual?`)) return;
  try {
    const r = await comAviso((sim) => tudo
      ? enviar("/v1/etiquetas:filtro", {filtro: filtroCorpo(), etiquetas: lista, remover, ...sim})
      : enviar("/v1/etiquetas", {etiquetas: lista, entidades: [...selecionadas], remover, ...sim}));
    if (!r) return;
    erro(); $("selecionadas").textContent = `${r.alteradas} alteração(ões) aplicada(s)`;
    await iniciar();
  } catch (e) { erro(e); }
}

async function apagarEtiqueta() {
  const etiqueta = $("novaEtiqueta").value.trim() || $("etiqueta").value;
  if (!etiqueta) { erro("informe ou escolha a etiqueta"); return; }
  try {
    const {etiqueta: nome, entidades: n, clientes} = await daEtiqueta(etiqueta);
    if (!digitar(`A etiqueta ${nome} sai de ${n} processo(s), na base inteira.${clientes.length ? ` ${clientes.join(", ")} deixa de ver esses processos.` : ""} Dá para desfazer na Auditoria por 30 dias.`, nome)) return;
    const r = await api(`/v1/etiquetas/${encodeURIComponent(nome)}${clientes.length ? "?forcar=true" : ""}`, {method: "DELETE"});
    erro(`${r.removidas} processo(s) sem a etiqueta ${r.etiqueta}`);
    $("etiqueta").value = ""; await iniciar();
  } catch (e) { erro(e); }
}

// --- Relação de processos: cadastrar o que uma busca achou, ou etiquetar e saber o que falta ---
function relacao() {
  atual = null;
  $("detalhe").innerHTML = `<h2 style="margin:0 0 4px">Cadastrar processos achados</h2>
    <p class="apagado">Cole da planilha, com o cabeçalho: o número do processo e, se houver, o que foi pesquisado (CPF, CNPJ, OAB ou nome)
      e a fonte. Só o número já serve. Nada é gravado antes de você conferir, e nada é pedido aos robôs.</p>
    <div class="cartao">
      <textarea id="achTexto" placeholder="Número do processo&#9;CNPJ&#9;Fonte"></textarea>
      <div class="filtros"><input id="achBusca" placeholder="pesquisado, se for igual para todos" size="30">
        <input id="achFonte" placeholder="fonte, se for igual para todos (ex.: certidão do TJRN)" size="44">
        <input id="achEtiquetas" placeholder="etiquetas (opcional)" size="24"></div>
      <p><button class="primario" id="achConferir">Conferir</button></p>
      <div id="achResultado"></div>
    </div>
    <h2 style="margin:16px 0 4px">Etiquetar e ver o que falta capturar</h2>
    <p class="apagado">Cole os números (de uma planilha, um por linha ou com qualquer separador). Todos recebem a etiqueta, inclusive
      os que ainda não estão na base: quando o robô trouxer, eles já caem na relação.</p>
    <div class="cartao">
      <div class="filtros"><input id="relEtiqueta" placeholder="etiqueta da relação (ex.: cliente-x-2026-12)" size="34">
        <label class="apagado">refazer captura com mais de <input id="relDias" type="number" value="30" min="0" style="width:70px"> dias</label></div>
      <textarea id="relTexto" placeholder="0000000-00.0000.0.00.0000"></textarea>
      <p><button class="primario" id="relEnviar">Etiquetar e conferir</button></p>
      <div id="relResultado"></div>
    </div>`;
}

async function processosAchados(gravar) {
  if (!$("achTexto").value.trim()) { erro("cole a relação"); return; }
  try {
    const r = await api("/v1/relacoes", {method: "POST", body: JSON.stringify({dados: $("achTexto").value, busca: $("achBusca").value.trim() || null, fonte: $("achFonte").value.trim() || null, etiquetas: $("achEtiquetas").value, simular: !gravar, avisar_clientes: false})}); // a conferência já disse quem passa a ver
    erro();
    const n = r.contagem;
    const abre = Object.entries(r.clientes_que_veem).map(([e, c]) => `${e}: ${c.join(", ")}`).join("; ");
    const lista = (titulo, itens) => itens.length ? `<details><summary>${titulo} (${itens.length})</summary><div class="texto">${esc(itens.join("\n"))}</div></details>` : "";
    $("achResultado").innerHTML = `<div class="numeros">
        <div>processos<b>${n.processos}</b></div><div>novos<b>${n.novo}</b></div><div>pesquisa ou fonte nova<b>${n.nova_busca}</b></div>
        <div>repetidos<b>${n.repetido}</b></div><div>linhas recusadas<b>${n.recusado}</b></div></div>
      <p class="apagado">Colunas: ${esc(Object.entries(r.colunas).map(([k, v]) => `${k} = ${v}`).join(", "))}.${r.colunas_ignoradas.length ? ` Não reconhecidas: ${esc(r.colunas_ignoradas.join(", "))}.` : ""}</p>
      ${lista("Novos", r.novos)}${lista("Pesquisa ou fonte nova", r.novas_buscas)}
      ${lista("Recusadas", r.recusados.map((x) => `linha ${x.linha}: ${x.numero} · ${x.motivo}`))}${lista("Avisos", r.avisos)}
      ${gravar ? "<p>Cadastrados. As fichas aparecem em instantes.</p>" : `<p>${abre ? `<span class="chip conflito">a etiqueta abre os processos a cliente: ${esc(abre)}</span> ` : ""}<button class="primario" id="achGravar">Cadastrar ${n.processos}</button></p>`}`;
  } catch (e) { erro(e); }
}

async function enviarRelacao() {
  const etiqueta = $("relEtiqueta").value.trim(); const texto = $("relTexto").value; const dias = Number($("relDias").value || 30);
  if (!etiqueta || !texto.trim()) { erro("informe a etiqueta e cole os números"); return; }
  try {
    const r = await comAviso((sim) => enviar("/v1/listas", {etiqueta, texto, dias, ...sim}));
    if (!r) return;
    erro();
    $("relResultado").innerHTML = `<div class="numeros">
        <div>únicos<b>${r.unicos}</b></div><div>na base, atuais<b>${r.atual}</b></div>
        <div>desatualizados (&gt; ${r.dias} dias)<b>${r.desatualizado}</b></div><div>nunca capturados<b>${r.sem_dados}</b></div>
        <div>inválidos<b>${r.invalidos}</b></div></div>
      <p>${r.a_consultar} para o robô consultar.
        <button class="mini" data-baixar-consultar="${esc(r.etiqueta)}" data-dias="${r.dias}">baixar lista (txt)</button>
        <button class="mini" data-abrir-etiqueta="${esc(r.etiqueta)}">ver na base</button>
        <button class="mini" data-pedir-etiqueta="${esc(r.etiqueta)}" data-dias="${r.dias}" title="cria pedidos de capa e andamentos para os robôs, sem repetir o que a base já tem desde então">pedir aos robôs</button></p>
      <div id="relPedidos"></div>
      <p class="apagado">Para o n8n: <code>GET /v1/listas/${esc(r.etiqueta)}/consultar?dias=${r.dias}</code> devolve um CNJ por linha.</p>`;
  } catch (e) { erro(e); }
}

async function baixar(caminho, nome) {
  const r = await naRede(caminho, {headers: {"Authorization": "Bearer " + token}});
  if (!r.ok) { const corpo = await r.json().catch(() => ({})); throw new Error(`${r.status}: ${corpo.detail ? JSON.stringify(corpo.detail) : r.statusText}`); }
  const url = URL.createObjectURL(await r.blob());
  const a = document.createElement("a"); a.href = url; a.download = nome; a.click(); setTimeout(() => URL.revokeObjectURL(url), 2000);
}

async function baixarCsv() {
  const p = filtroParams();
  if ($("parte").value.trim()) p.set("parte", $("parte").value.trim());
  if ($("evidencias").checked) p.set("evidencias", "true");
  try { erro("gerando CSV…"); await baixar("/v1/analises/tabela?" + p, `analise-${($("etiqueta").value || "base").replace(/[^a-z0-9_.-]+/gi, "-")}.csv`); erro(); } catch (e) { erro(e); }
}
