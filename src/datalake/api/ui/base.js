// Token, chamada à API, abas e a primeira carga.
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt = (v) => typeof v === "boolean" ? (v ? "sim" : "não") : typeof v === "number" ? v.toLocaleString("pt-BR", {maximumFractionDigits: 2}) : (typeof v === "object" ? JSON.stringify(v) : String(v ?? ""));
const quando = (v) => String(v || "").replace("T", " ").slice(0, 16) || "sem data";
const idade = (s) => s == null ? "" : s < 3600 ? `${Math.round(s / 60)} min` : s < 172800 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} dias`;
// Token só nesta aba (D-77): fechar a aba ou "Sair" apaga. O localStorage antigo é limpo.
localStorage.removeItem("datalake-token");
let token = sessionStorage.getItem("datalake-token") || "";
let eu = null; // GET /v1/quem-sou
let comoCliente = null; // curador/ia: "ver como" este cliente na aba Carteiras
let cursor = null; let selecionadas = new Set(); let atual = null; let painel = "hoje"; let trocando = 0;

// Sem conexão, ou o proxy sem o serviço atrás (atualização, reinício): a leitura espera e continua
// sozinha. A gravação não se repete: pode ter chegado, e só quem mandou sabe conferir (D-261).
const SEM_SERVICO = (s) => s === 502 || s === 504 || s >= 520;
async function naRede(caminho, opcoes) {
  for (let n = 1; ; n++) {
    const r = await fetch(caminho, opcoes).catch(() => null);
    if (r && !SEM_SERVICO(r.status)) { $("rede").hidden = true; return r; }
    if (opcoes.method && opcoes.method !== "GET") throw new Error("Sem conexão com o Datalake. Não dá para saber se gravou: confira antes de repetir.");
    if (n === 40) { $("rede").hidden = true; throw new Error("O Datalake não respondeu. Confira a sua conexão e recarregue a página."); }
    $("rede").hidden = false;
    await new Promise((f) => setTimeout(f, Math.min(n, 5) * 1000));
  }
}
async function api(caminho, opcoes = {}, texto = false) {
  if (!token) throw new Error("Informe seu token.");
  const r = await naRede(caminho, {...opcoes, headers: {"Authorization": "Bearer " + token, "Content-Type": "application/json"}});
  if (!r.ok) {
    const corpo = await r.json().catch(() => ({}));
    const motivo = !corpo.detail ? `${r.status}: ${r.statusText}` : typeof corpo.detail === "string" ? corpo.detail : Array.isArray(corpo.detail) ? corpo.detail.map((e) => `${(e.loc || []).slice(1).join(".") || "pedido"}: ${e.msg}`).join("; ") : JSON.stringify(corpo.detail);
    throw Object.assign(new Error(motivo), {status: r.status, corpo});
  }
  return texto ? r.text() : r.json();
}
function erro(e) { $("erro").textContent = e ? String(e.message || e) : ""; }
// O que não tem volta pede o nome escrito: um clique distraído não basta (D-252).
function digitar(efeito, nome) {
  const escrito = prompt(`${efeito}\n\nPara continuar, escreva: ${nome}`);
  if (escrito === null) return false;
  if (escrito.trim() === nome) return true;
  erro("O nome não confere. Nada mudou."); return false;
}
// Repete a chamada depois do sim quando ela responde quem passa a ver o quê.
async function comAviso(chamar) {
  try { return await chamar({}); }
  catch (e) {
    const n = /confirmar=(\d+)/.exec(e.message);
    if (e.status !== 409 || !(n || e.message.includes("avisar_clientes=false"))) throw e;
    if (!confirm(`${e.message.split(". Nada foi gravado")[0]}.\n\nÉ isso mesmo?`)) return null;
    return chamar(n ? {confirmar: Number(n[1])} : {avisar_clientes: false});
  }
}
const daEtiqueta = async (nome) => (await api("/v1/etiquetas?so=" + encodeURIComponent(nome))).etiquetas[0] || {etiqueta: nome, entidades: 0, clientes: []};
function etapa(id, numero, sub, atencao) {
  const el = $(id); el.querySelector(".numero").textContent = numero; el.querySelector(".sub").textContent = sub; el.classList.toggle("atencao", !!atencao);
}

async function supervisionar() {
  const alvo = $("relatorio");
  alvo.textContent = "Atualizando…";
  $("reler").disabled = true;
  try {
    const resumo = await api("/v1/operacao/resumo");
    $("resumo").textContent = resumo.texto;
    const {falhas} = await api("/v1/operacao/falhas");
    const {sinais} = await api("/v1/sinais?limite=30");
    const {propostas} = await api("/v1/propostas?estado=avaliada");
    const {scripts} = await api("/v1/biblioteca");
    alvo.replaceChildren();
    function lista(titulo, itens, rotulo, carregar) {
      const h = document.createElement("h3");
      h.textContent = titulo;
      alvo.append(h);
      if (!itens.length) alvo.append("Nenhum registro.");
      for (const item of itens) {
        const d = document.createElement("details");
        const nome = document.createElement("summary");
        nome.textContent = rotulo(item);
        const texto = document.createElement("pre");
        d.append(nome, texto);
        alvo.append(d);
        d.ontoggle = async () => {
          if (!d.open || texto.textContent) return;
          texto.textContent = "Consultando…";
          try {
            const dado = await carregar(item);
            texto.textContent = typeof dado === "string" ? dado : JSON.stringify(dado, null, 2);
          } catch (e) { texto.textContent = e.message; }
        };
      }
    }
    lista("Pendências recebidas nas últimas 24 h · até 50 grupos", falhas,
      f => [f.itens + " capturas", f.fonte, f.tipo, f.motivo, f.script || "sem script identificado", "grupo " + f.grupo_id].join(" · "),
      f => api("/v1/pendencias/exportar?limite=1&grupo_id=" + f.grupo_id, {}, true));
    lista("Sinais abertos (" + resumo.sinais_abertos + ") · últimos 30", sinais, s => "#" + s.id + " · " + s.categoria, async s => ({relato:s.texto, ...(await api("/v1/sinais/" + s.id))}));
    lista("Propostas aguardando decisão (" + resumo.propostas_avaliadas + ")", propostas, p => p.nome + " v" + p.versao,
      p => api("/v1/propostas/" + p.id));
    lista("Scripts ativos", scripts, s => s.nome + " v" + s.versao,
      s => api("/v1/operacao/scripts/" + encodeURIComponent(s.nome)));
  } catch (e) { alvo.textContent = e.message; }
  finally { $("reler").disabled = false; }
}

// O link que o agente dá à pessoa (D-220): /ui#processo=NÚMERO abre a ficha, já com o acesso.
function doLink() {
  const numero = new URLSearchParams(location.hash.slice(1)).get("processo");
  if (numero) history.replaceState(null, "", location.pathname + location.search);
  return numero && /^[\d.\-\/]{15,30}$/.test(numero) ? numero : "";
}

async function iniciar() {
  erro();
  if (!token || !token.trim()) return;
  try { eu = await api("/v1/quem-sou"); }
  catch (e) {
    if (![401, 403].includes(e.status)) return erro(e);  // o serviço falhou, e não o código
    sessionStorage.removeItem("datalake-token"); token = ""; $("resumo").textContent = "Código de acesso não reconhecido."; return;
  }
  sessionStorage.setItem("datalake-token", token);
  $("token").value = "";
  document.body.classList.add("autenticado");
  $("papel").hidden = false; $("papel").textContent = eu.cliente ? `leitor@${eu.cliente}` : eu.papel;
  $("sair").hidden = false; $("token").hidden = true; $("entrar").hidden = true;
  if (eu.papel === "supervisor") {
    document.body.classList.add("supervisor");
    $("papel").textContent = "supervisor@" + eu.nome;
    $("supervisao").hidden = false;
    $("reler").onclick = supervisionar;
    return supervisionar();
  }
  document.body.classList.toggle("curador", eu.papel === "curador");
  document.body.classList.toggle("equipe", eu.papel !== "leitor");
  document.body.classList.toggle("cliente", eu.papel === "leitor");
  if (eu.papel === "leitor") return iniciarCliente();
  const pedido = doLink();
  trocar(pedido ? "base" : painel); contadores();
  if (pedido) abrir(pedido);
  try {
    const r = await api("/v1/resumo"); $("resumo").textContent = r.texto;
    etapa("eEntrada", r.recebidos, r.na_fila ? `${r.na_fila} na fila agora` : "fila vazia");
    etapa("ePadronizacao", r.grupos_abertos, `${r.itens_parados} itens parados${r.formatos_novos ? ` · ${r.formatos_novos} formato(s) novo(s)` : ""}`, r.grupos_abertos > 0);
    etapa("eLimpos", r.publicados, `${r.sem_mudanca} sem mudança${r.percentual_sem_intervencao != null ? ` · ${r.percentual_sem_intervencao}% sem intervenção` : ""}`);
    etapa("eBase", r.entidades, r.entidades_com_conflito ? `processos · ${r.entidades_com_conflito} com conflito` : "processos · nenhum conflito", r.entidades_com_conflito > 0);
  } catch (e) { $("resumo").textContent = "resumo indisponível para este token"; }
  try {
    const p = await api("/v1/pedidos/resumo");
    const abertos = p.por_estado.aberto + p.por_estado.reservado;
    const velho = Math.max(0, ...p.filas.map((f) => f.mais_antigo_seconds));
    const at = p.atendidos;
    etapa("ePedidos", abertos, abertos ? `em aberto · mais antigo ${duracao(velho)}` : (at.total ? `${at.total} atendidos em ${p.janela_dias} dias` : "fila vazia"), velho > 86400);
  } catch (e) { /* papel sem acesso à fila */ }
  try {
    const { indicadores } = await api("/v1/analises/colunas");
    const atualTem = $("tem").value;
    $("tem").innerHTML = '<option value="">qualquer indicador</option>' + indicadores.filter((i) => !["fase", "situacao"].includes(i)).map((i) => `<option value="${esc(i)}">${esc(i.replaceAll("_", " "))}</option>`).join("");
    $("tem").value = atualTem;
  } catch (e) { /* papel sem acesso às análises */ }
  try {
    const { etiquetas } = await api("/v1/etiquetas?limite=1000"); // sugestões do campo: passou disso, basta digitar
    $("etiquetasConhecidas").innerHTML = etiquetas.map((e) =>
      `<option value="${esc(e.etiqueta)}">${esc(e.etiqueta)} (${e.entidades}${e.clientes.length ? " · " + esc(e.clientes.join(", ")) : ""})</option>`).join("");
  } catch (e) { erro(e); }
}

const segundos = (ms) => `${(ms / 1000).toLocaleString("pt-BR", {maximumFractionDigits: 1})} s`;
function duracao(s) {
  if (s == null) return "–";
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} dias`;
}

async function verPedidos() {
  atual = null; erro();
  try {
    const p = await api("/v1/pedidos/resumo"); const at = p.atendidos;
    const filas = p.filas.map((f) => `<tr><td>${esc(f.sistema)}${f.tribunal ? ` <span class="chip">${esc(f.tribunal)}</span>` : ""}</td><td>${f.aberto}</td><td>${f.reservado}</td><td>${duracao(f.mais_antigo_seconds)}</td></tr>`).join("");
    const estados = Object.entries(p.por_estado).filter(([, n]) => n).map(([e, n]) => `<div>${esc(e.replaceAll("_", " "))}<b>${n}</b></div>`).join("");
    const pecas = Object.entries(at.por_peca).map(([k, v]) => `<li>${esc(k)}: ${v.total} · mediana ${duracao(v.mediana_seconds)}</li>`).join("");
    $("detalhe").innerHTML = `<h2 style="margin:0 0 4px">Pedidos aos robôs</h2>
      <p class="apagado">O worker logado num sistema reserva os pedidos dele; a captura que chega fecha o pedido sozinha.</p>
      <div class="cartao"><h3>Por estado</h3><div class="numeros">${estados || "<div>nenhum pedido<b>0</b></div>"}</div></div>
      <div class="cartao"><h3>Filas em aberto por sistema</h3>${filas ? `<table><thead><tr><th>Sistema</th><th>Abertos</th><th>Reservados</th><th>Mais antigo</th></tr></thead><tbody>${filas}</tbody></table>` : '<p class="apagado">nada em aberto</p>'}</div>
      <div class="cartao"><h3>Atendidos (${p.janela_dias} dias)</h3>
        <p>${at.total} atendidos${at.taxa != null ? ` · ${Math.round(at.taxa * 100)}% dos encerrados` : ""} · mediana ${duracao(at.mediana_seconds)} · p95 ${duracao(at.p95_seconds)}</p>
        <p class="apagado">por rota: ${Object.entries(at.por_rota).map(([k, v]) => `${esc(k)} ${v}`).join(" · ") || "–"}</p><ul>${pecas}</ul></div>`;
  } catch (e) { erro(e); }
}

// Uma aba vale para a área dela; "cliente" é a barra única do token de cliente.
const areaDe = (b) => b.dataset.area.split(" ");
const abas = () => [...document.querySelectorAll("#abas button")];
const permitida = (b) => !(["visoes", "agentes", "amostras"].includes(b.dataset.aba) && eu.papel !== "curador") && !(b.dataset.aba === "trabalhos" && !["ia", "curador"].includes(eu.papel)) && !(b.dataset.aba === "sql" && semSql);
const daArea = (area) => {
  const visiveis = abas().filter((b) => areaDe(b).includes(area) && permitida(b));
  return area === "cliente" ? visiveis : visiveis.sort((a, b) => ORDEM.indexOf(a.dataset.aba) - ORDEM.indexOf(b.dataset.aba));
};
let semSql = false;
const ultimaAba = {};

// Quem administra vê uma aba por assunto e, dentro dela, as telas (D-173). O cliente vê as telas direto.
const CONJUNTOS = {
  "O que fazer": ["hoje"], Pedidos: ["solicitacoes", "trabalhos"],
  Processos: ["base", "relatorio"], Novidades: ["eventos"], Acompanhar: ["manter", "vigias", "faltas"],
  Acessos: ["visoes", "agentes", "carteira"], "Integração": ["formato", "webhook"],
  Parsers: ["parsers", "pendencias", "propostas", "regras"], Coletores: ["coletores", "roteiros"],
  "Como fazer": ["como"], "Saúde": ["saude", "sinais", "ferramentas"], "Manutenção": ["manutencao", "amostras", "auditoria", "sql"],
};
const ORDEM = Object.values(CONJUNTOS).flat();
const conjuntoDe = (aba) => Object.keys(CONJUNTOS).find((c) => CONJUNTOS[c].includes(aba));
function desenharConjuntos(visiveis, nome) {
  const nomes = [...new Set(visiveis.map((b) => conjuntoDe(b.dataset.aba)))];
  $("conjuntos").innerHTML = nomes.map((c) => {
    // O número da aba é a soma do que espera nas telas dela.
    const conts = CONJUNTOS[c].flatMap((a) => [...document.querySelectorAll(`#abas [data-aba="${a}"] .cont`)]);
    const n = conts.reduce((t, e) => t + (parseInt(e.textContent, 10) || 0), 0);
    return `<button data-conjunto="${esc(c)}" class="${conjuntoDe(nome) === c ? "ativa" : ""}">${esc(c)}${n ? ` <span class="cont${conts.some((e) => e.classList.contains("alerta")) ? " alerta" : ""}">${n}</span>` : ""}</button>`;
  }).join("");
}

// Telas em que o detalhe é parte do trabalho (formulário, relatório): não se fecha.
const FORMULARIOS = ["visoes", "agentes", "formato", "webhook", "saude", "manutencao", "sql", "amostras"];
const trocarConjuntos = () => { if (eu.papel !== "leitor" && painel) desenharConjuntos(daArea(areaAtual), painel); };
let areaAtual = "hoje";

function trocar(nome, item) { // item: o que a tela abre já escolhido
  painel = nome; erro(); trocando++;
  document.body.classList.toggle("formulario", FORMULARIOS.includes(nome));
  atual = null; // sem isto, um botão da tela nova reabriria a ficha da tela anterior por cima
  const cliente = eu.papel === "leitor";
  const area = cliente ? "cliente" : areaDe(document.querySelector(`#abas [data-aba="${nome}"]`)).find((a) => a !== "cliente");
  ultimaAba[area] = nome; areaAtual = area;
  let visiveis = daArea(area);
  if (!cliente) {
    ultimaAba[conjuntoDe(nome)] = nome;
    desenharConjuntos(visiveis, nome);
    visiveis = visiveis.filter((b) => conjuntoDe(b.dataset.aba) === conjuntoDe(nome));
    document.querySelector(`#areas [data-area="${area}"]`).after($("conjuntos"));
    $("titulo").textContent = conjuntoDe(nome);
  }
  $("titulo").hidden = cliente || nome === "hoje"; // Hoje abre com o estado do dia
  $("abas").hidden = !cliente && visiveis.length < 2;
  abas().forEach((b) => { b.hidden = !visiveis.includes(b); b.style.order = cliente ? 0 : ORDEM.indexOf(b.dataset.aba); b.classList.toggle("ativa", b.dataset.aba === nome); });
  document.querySelectorAll("#areas [data-area]").forEach((b) => b.classList.toggle("ativa", b.dataset.area === area));
  $("esteira").hidden = cliente || conjuntoDe(nome) !== "Saúde";
  $("painelBase").hidden = nome !== "base"; $("painelPendencias").hidden = nome !== "pendencias"; $("painelOp").hidden = !(nome in OPERACAO);
  $("eBase").classList.toggle("ativa", nome === "base"); $("ePadronizacao").classList.toggle("ativa", nome === "pendencias");
  $("segredo")?.replaceChildren(); $("painelOp").onclick = null;
  $("detalhe").innerHTML = "";
  if (nome === "base") buscar(true).finally(() => trocando--); else if (nome === "pendencias") pendencias().finally(() => trocando--);
  else { op('<p class="apagado">Carregando…</p>'); OPERACAO[nome](item).catch(erro).finally(() => trocando--); }
}
// “Recursal, suspenso”. Em andamento é o esperado, e não se diz.
const faseESituacao = (fase, situacao) => [fase, situacao && situacao !== "Em andamento" ? situacao.toLowerCase() : ""].filter(Boolean).join(", ");
