// A ficha resumida: a mesma que o software recebe, na ordem de quem acompanha o processo (D-335, D-337).
const vistaDaFicha = () => localStorage.getItem("datalake-vista") || "resumida";
async function lerFicha(numero) {
  return api(`/v1/entidades/${encodeURIComponent(numero)}${vistaDaFicha() === "resumida" ? "?formato=resumida" : ""}`);
}
function mostrarFicha(r) {
  atual = r.entidade || r.numero;
  // Só há resumo do que já foi lido: o que espera leitura abre na completa.
  if (r.historico) desenharResumida(r); else desenhar(r);
  if (innerWidth <= 900) $("detalhe").scrollIntoView();
}
const escolherVista = (qual) => `<div class="vistas" role="group" aria-label="Como ver a ficha">${[["resumida", "Resumida"], ["completa", "Completa"]].map(([k, t]) => `<button class="mini" data-vista="${k}" aria-pressed="${k === qual}">${t}</button>`).join("")}</div>`;

const NOME_DO_DADO = {orgao_julgador: "órgão julgador", data_distribuicao: "data de distribuição", valor_causa: "valor da causa", documento_partes: "CPF ou CNPJ de parte", movimentos: "andamentos", segredo_justica: "segredo de justiça"};
const nomesDosDados = (lista) => lista.map((c) => NOME_DO_DADO[c] || c.replaceAll("_", " ")).join(", ");
const diaDe = (d) => (d ? esc(d.slice(0, 10).split("-").reverse().join("/")) : "sem data");
const emReais = (v) => Number(v).toLocaleString("pt-BR", {style: "currency", currency: "BRL"});
const citacao = (t) => (t ? `<blockquote>${esc(t)}</blockquote>` : "");
const plural = (n, um, varios) => `${n.toLocaleString("pt-BR")} ${n === 1 ? um : varios}`;

// Cada grupo com o nome que ele tem no JSON e o botão de opinar.
const grupo = (titulo, chave, corpo, extra = "") => (corpo ? `<div class="cartao" data-grupo="${esc(titulo)}">
  <h3>${esc(titulo)} <code class="chave">${chave}</code>${extra}<button class="mini opinar" data-opinar="1" aria-expanded="false">opinar</button></h3>${corpo}</div>` : "");

function placar(g, partes) {
  if (!g) return '<p class="apagado">Ainda não houve sentença com resultado.</p>';
  const lado = (polo, nome, quem) => {
    const p = partes.filter((x) => x.polo === polo); const venceu = g.quem === quem; const metade = ["em parte", "acordo"].includes(g.quem);
    const dito = venceu ? "ganhou" : g.quem === "em parte" ? "em parte" : g.quem === "acordo" ? "fez acordo" : ["parte autora", "parte ré"].includes(g.quem) ? "perdeu" : "";
    return `<div class="lado ${venceu ? "venceu" : metade ? "metade" : ""}"><span>${nome}${dito ? `: <b>${dito}</b>` : ""}</span><strong>${esc(p[0]?.nome || "não informada")}</strong>${p.length > 1 ? `<span>e mais ${p.length - 1}</span>` : ""}</div>`;
  };
  const certeza = {lida: "", deduzida: '<span class="chip">deduzido</span>', "a conferir": '<span class="chip conflito">leia a decisão</span>'}[g.certeza];
  const firme = g.certeza === "a conferir" ? "" : g.definitivo ? '<span class="chip confirmado">definitivo</span>' : '<span class="chip conflito">ainda pode mudar</span>';
  return `<p class="dito">${esc(g.dito)}</p><div class="placar">${lado("ativo", "Autor", "parte autora")}<i aria-hidden="true">×</i>${lado("passivo", "Réu", "parte ré")}</div>
    <p>${firme}${certeza} ${esc(g.por_que)} <span class="apagado">${diaDe(g.data)}</span></p>${citacao(g.trecho)}`;
}

function aSeguir(a) {
  const prazos = a.prazos.map((p) => `<li><b>${esc(p.prazo)}${p.para ? `, para ${esc(p.para)}` : ""}</b> <span class="apagado">publicado em ${diaDe(p.publicado_em)}</span>${citacao(p.trecho)}</li>`);
  const audiencias = a.audiencias.map((x) => `<li><b>Audiência${x.tipo ? ` de ${esc(x.tipo.toLowerCase())}` : ""} em ${diaDe(x.data)}${x.hora ? `, ${esc(x.hora)}` : ""}</b>${/^https:\/\//.test(x.link || "") ? ` <a href="${esc(x.link)}" target="_blank" rel="noopener noreferrer">abrir a sala</a>` : ""}<div class="apagado">${esc([x.modo, x.local].filter(Boolean).join(", "))}</div></li>`);
  if (!prazos.length && !audiencias.length) return '<p class="apagado">Nenhum prazo publicado há pouco e nenhuma audiência marcada.</p>';
  return `<ul class="pendente">${audiencias.join("")}${prazos.join("")}</ul>${prazos.length ? `<p class="apagado">${AVISO_PRAZO}</p>` : ""}`;
}

// Quanto tempo a etapa costuma levar onde o processo está (D-340): a régua vai até 3 de cada 4.
function oQueEsperar(e) {
  if (!e) return "";
  const fim = e.tres_quartos_em_dias, meio = e.metade_em_dias; const ate = Math.max(fim || 0, e.ha_dias || 0) || 1; const pos = (n) => `${Math.min(100, (100 * n) / ate).toFixed(1)}%`;
  const regua = fim && meio != null && e.ha_dias != null ? `<div class="regua${e.demorando ? " passou" : ""}" aria-hidden="true"><i style="width:${pos(e.ha_dias)}"></i><b style="left:${pos(meio)}"></b><b style="left:${pos(fim)}"></b></div>` : "";
  return `${e.demorando ? '<p><span class="chip conflito">demora mais que o comum</span></p>' : ""}<p>${esc(e.dito)}</p>${regua}
    <p class="apagado">${regua ? "Barra: o tempo deste processo. Riscos: quando metade, e depois 3 de cada 4, já saíram da etapa. " : ""}Comparado com ${plural(e.casos, "processo", "processos")} de ${esc(e.onde)}. É o que já aconteceu, e não um prazo.</p>`;
}

function linhaDoTempo(r) {
  const t = r.totais; const lidos = [t.andamentos && plural(t.andamentos, "andamento", "andamentos"), t.publicacoes && plural(t.publicacoes, "publicação", "publicações")].filter(Boolean).join(" e ");
  if (!r.historico.length) return `<p class="apagado">${lidos ? `Li ${lidos}, e nada ali muda o rumo do processo.` : "Nenhum andamento na base ainda."}</p>`;
  return `<p class="apagado">Li ${lidos}. ${r.historico.length === 1 ? "Ficou 1, o que importa" : `Ficaram ${r.historico.length}, os que importam`}.</p>
    <ol class="tempo">${r.historico.map((f) => `<li class="${f.tipo}"><time>${diaDe(f.data)}</time><div><b>${esc(f.o_que)}</b>${f.publicado_em && f.publicado_em !== f.data ? ` <span class="apagado">no diário em ${diaDe(f.publicado_em)}</span>` : ""}${citacao(f.trecho)}</div></li>`).join("")}</ol>`;
}

function asPartes(r) {
  const nomes = {ativo: "Autor", passivo: "Réu"};
  const coluna = (polo) => r.partes.filter((p) => (nomes[p.polo] ? p.polo : "outros") === polo).map((p) => `<div class="pessoa"><b>${esc(p.nome || "sem nome")}</b>${p.papel && !["autor", "reu", "réu"].includes(p.papel.toLowerCase()) ? ` <span class="apagado">${esc(p.papel)}</span>` : ""}
      ${(p.advogados || []).map((a) => `<div class="apagado">${esc(a.nome || "advogado")}${a.oab ? `, OAB ${esc(a.oab)}` : ""}</div>`).join("")}</div>`).join("");
  const colunas = [["ativo", "Autor"], ["passivo", "Réu"], ["outros", "Outros"]].map(([k, n]) => [n, coluna(k)]).filter(([, html]) => html);
  const resto = r.totais.partes - r.partes.length;
  return colunas.length ? `<div class="colunas">${colunas.map(([n, html]) => `<div><h4>${n}</h4>${html}</div>`).join("")}</div>${resto > 0 ? `<p class="apagado">e mais ${resto} na ficha completa</p>` : ""}` : "";
}

function daParaConfiar(r) {
  const [cor, texto] = CONFIA[(r.confianca || {}).situacao] || ["", "Ainda sem captura para julgar"];
  const linhas = [...((r.confianca || {}).motivos || []).filter((m) => !m.startsWith("ficha incompleta")).map(esc), r.falta.length && `falta: ${esc(nomesDosDados(r.falta))}`, r.discordam.length && `as fontes discordam em: ${esc(nomesDosDados(r.discordam))}`].filter(Boolean);
  return `<p><span class="chip ${cor}">${texto}</span></p>${linhas.length ? `<ul>${linhas.map((l) => `<li>${l}</li>`).join("")}</ul>` : ""}`;
}

function desenharResumida(r) {
  const s = r.situacao; const nome = (polo) => { const p = r.partes.filter((x) => x.polo === polo); return p.length ? esc(p[0].nome) + (p.length > 1 ? ` <small>e mais ${p.length - 1}</small>` : "") : ""; };
  const lados = [nome("ativo"), nome("passivo")].filter(Boolean); const passos = r.caminho.length ? r.caminho : s.fase ? [{etapa: faseESituacao(s.fase, s.situacao)}] : [];
  const onde = [r.orgao_julgador, r.comarca && !(r.orgao_julgador || "").toLowerCase().includes(r.comarca.toLowerCase()) ? r.comarca : "", r.tribunal, [s.sistema, s.instancia].filter(Boolean).join(", ")].filter(Boolean);
  $("detalhe").innerHTML = `<div class="resumida">
    ${escolherVista("resumida")}
    <div class="capa" data-grupo="Identificação"><p>${esc(r.numero)}</p>
      <h2>${lados.join(' <i>×</i> ') || "Partes ainda não informadas"}</h2>
      <p>${esc([r.classe, r.distribuido_em && `distribuído em ${diaDe(r.distribuido_em)}`].filter(Boolean).join(", "))}</p><p>${esc(onde.join(" · "))}</p>
      ${passos.length ? `<ol class="passos">${passos.map((p, i) => `<li ${i === passos.length - 1 ? 'aria-current="step"' : ""}><b>${esc(p.etapa || "sem etapa")}</b><span>${p.desde ? diaDe(p.desde) : ""}</span></li>`).join("")}</ol>` : ""}
      <button class="mini opinar" data-opinar="1" aria-expanded="false">opinar</button></div>
    <div class="par">${grupo("Quem ganhou", "ganhou", placar(r.ganhou, r.partes))}${grupo("A seguir", "a_seguir", aSeguir(r.a_seguir))}</div>
    ${grupo("O que esperar", "esperar", oQueEsperar(r.esperar))}
    ${grupo("O que aconteceu", "historico", linhaDoTempo(r))}
    ${grupo("Partes e advogados", "partes", asPartes(r))}
    <div class="par">${grupo("Valores", "valores", r.valores.map((v) => `<div class="quantia"><span>${esc(v.o_que)}${v.data ? `, ${diaDe(v.data)}` : ""}</span><b>${esc(emReais(v.valor))}</b></div>`).join(""))}${grupo("Posso confiar?", "confianca", daParaConfiar(r))}</div>
    ${r.ligados.length ? grupo("Processos ligados", "ligados", r.ligados.map((x) => `<div class="quantia"><a href="#" data-abrir="${esc(x.numero)}">${esc(x.numero)}</a><span>${esc(RELACOES[x.relacao] || x.relacao || "")}</span></div>`).join("")) : ""}
    <div class="cartao entrega"><h3>O que o software recebe</h3><p>Isto mesmo, em JSON: ${(new Blob([JSON.stringify(r)]).size / 1024).toLocaleString("pt-BR", {maximumFractionDigits: 1})} KB por processo. <button class="mini" data-json="1" aria-expanded="false">Ver o JSON</button> <button class="mini" data-copiar-json="1">Copiar</button></p><div id="entregaJson" hidden></div></div></div>`;
  $("detalhe").firstElementChild.dados = r;
}

const OPINIOES = {errado: ["Está errado", "dado_errado"], falta: ["Faltou algo", "dado_faltando"], sobra: ["Não preciso disto", "sugestao"]};
async function naResumida(b) {
  const d = b.dataset; const tela = b.closest(".resumida");
  if (d.vista) { localStorage.setItem("datalake-vista", d.vista); return abrir(atual); }
  if (d.copiarJson) { await navigator.clipboard.writeText(JSON.stringify(tela.dados, null, 2)); b.textContent = "Copiado"; return; }
  if (d.json) {
    const alvo = $("entregaJson"), abre = alvo.hidden;
    if (abre) alvo.innerHTML = `<p class="apagado">GET ${esc(location.origin)}/v1/entidades/${esc(atual)}?formato=resumida</p>${codigoHtml(JSON.stringify(tela.dados, null, 2))}`;
    alvo.hidden = !abre; tela.classList.toggle("com-chaves", abre); b.setAttribute("aria-expanded", abre); b.textContent = abre ? "Esconder o JSON" : "Ver o JSON"; return;
  }
  const casa = b.closest("[data-grupo]");
  if (d.opinar) {
    const aberta = casa.querySelector(".opiniao"); b.setAttribute("aria-expanded", !aberta); if (aberta) return aberta.remove();
    casa.insertAdjacentHTML("beforeend", `<div class="opiniao"><div>${Object.entries(OPINIOES).map(([k, [t]]) => `<label><input type="radio" name="op-${esc(casa.dataset.grupo)}" value="${k}"> ${t}</label>`).join("")}</div>
      <textarea maxlength="1000" aria-label="O que você mudaria" placeholder="O que você mudaria aqui?"></textarea><button class="mini primario" data-mandar-opiniao="1">Enviar</button></div>`);
    casa.querySelector(".opiniao input").focus(); return;
  }
  const caixa = b.closest(".opiniao"), qual = caixa.querySelector("input:checked"), texto = caixa.querySelector("textarea").value.trim();
  if (!qual && !texto) return erro("Marque uma opção ou escreva o que mudaria.");
  const [rotulo, categoria] = OPINIOES[qual?.value] || ["Opinião", "sugestao"]; b.disabled = true; erro();
  try {
    const s = await enviar("/v1/sinais", {categoria, texto: `Ficha resumida, ${casa.dataset.grupo}: ${rotulo.toLowerCase()}. ${texto}`.trim(), entidade: atual, contexto: {via: "painel", grupo: casa.dataset.grupo}});
    casa.querySelector("[data-opinar]").setAttribute("aria-expanded", false); caixa.outerHTML = `<p class="aviso info">Obrigado. Sua opinião ficou anotada com o número ${s.id}.</p>`;
  } catch (e) { b.disabled = false; throw e; }
}
