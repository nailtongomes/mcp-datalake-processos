// Hoje e as abas de Operação: saúde, avisos, manutenção e auditoria.
const CATEGORIA = {dado_errado: "dado errado", dado_faltando: "dado faltando", desatualizado: "desatualizado", erro: "erro", lento: "lento", sugestao: "sugestão", situacao_incomum: "situação incomum"};
const CONTROLE = {ok: "como sempre", diferente: "mudou", nao_lida: "não foi lida", sem_captura: "sem captura", esperando: "esperando a primeira captura"};
Object.assign(OPERACAO, {
  async hoje() {
    const h = await api("/v1/curadoria/hoje");
    contador("cHoje", h.itens.length, h.itens.some((i) => i.prioridade === 1));
    const curador = eu.papel === "curador";
    const exemplo = (e) => typeof e === "string" && !/^\w*[a-z]\w*$/i.test(e) ? `<button class="mini" data-processo="${esc(e)}">${esc(e)}</button>` : `<span class="chip">${esc(e?.script ? `${e.script} v${e.versao}` : typeof e === "object" ? Object.values(e).filter((v) => v != null).join(" · ") : typeof e === "number" ? "#" + e : e)}</span>`;
    const acao = (i) => i.tipo === "conflitos" ? '<button class="mini" data-conflitos="1">ver e decidir</button>'
      : i.tipo === "releituras" || i.tipo === "sem_captura" ? '<button class="mini" data-releituras="1">ver o que sai</button>'
      : i.tipo === "parciais" ? '<button class="mini" data-parciais="1">pedir nova captura</button>'
      : i.argumentos?.reabrir ? `<button class="mini" data-reabrir="${esc(JSON.stringify(i.argumentos.reabrir))}">${i.tipo === "tarefas_devolvidas" ? "oferecer de novo" : "já voltou: retomar"}</button>`
      : i.tipo.startsWith("troca") ? `<button class="mini" data-troca="${i.exemplos[0].id}">${i.tipo === "trocas_desfeitas" ? "ver" : "ver e desfazer"}</button>`
      : `<button class="mini" data-ir="${ABA_DO_ITEM[i.tipo] || "saude"}" ${ABA_DO_ITEM[i.tipo] === "visoes" && !curador ? "disabled" : ""}>abrir</button>`;
    const config = (e) => `<div style="margin-top:8px">${esc(e.aviso)}.<br>${/^DATALAKE_\w+=/.test(e.correcao) ? `<code>${esc(e.correcao)}</code>` : esc(e.correcao)} <span class="chip">${esc(e.codigo)}</span></div>`;
    const v = h.atualizacao;
    op(`${v ? `<div class="cartao" id="avisoVersao"><b>${esc(v.texto)}</b>${v.exemplos.length ? `<div class="alt">${v.exemplos.map(exemplo).join(" ")}</div>` : ""}
        <div class="alt">${v.em_espera || v.sem_captura ? '<button class="mini" data-releituras="1">ver o que espera</button> ' : ""}<button class="mini so-curador" data-visto="1">entendi</button></div></div>` : ""}
      <div class="cartao"><h2>${BOLA[h.eficiencia.situacao]} ${esc(h.eficiencia.frase)}</h2>
        <table><tbody>${h.eficiencia.sinais.map((s) => `<tr title="Meta: ${esc(s.meta)}"><td>${BOLA[s.situacao]}</td><td><b>${esc(s.pergunta)}</b><br><span class="apagado">${esc(s.texto)}</span></td></tr>`).join("")}</tbody></table></div>
      <h3>O que fazer hoje</h3>
      ${h.itens.length ? h.itens.map((i) => `<div class="grupo${i.prioridade === 1 ? " gravidade-alta" : ""}"><div><b>${esc(i.titulo)}</b> <span class="chip">${i.total}</span>${i.quem_decide === "curador" && !curador ? ' <span class="chip">só curador decide</span>' : ""}</div>
        ${i.tipo === "configuracao" ? `${i.exemplos.map(config).join("")}<div class="alt">Aceita o risco? Ponha o código em <code>DATALAKE_AVISOS_ACEITOS</code>, no mesmo <code>.env</code>, e ele sai daqui.</div>`
          : `<div class="alt">${i.exemplos.map(exemplo).join(" ")}</div><div class="alt">${acao(i)}</div>`}</div>`).join("") : '<p class="apagado">Nada esperando decisão.</p>'}
      <details style="margin-top:12px"><summary>Ligar um agente de IA ou um robô</summary>
        <p class="apagado">O endereço escolhe a tarefa: o agente recebe só as ferramentas dela e gasta menos contexto. O token é o mesmo de sempre. Para um agente que trabalha sozinho, crie um acesso só dele em Clientes › Acessos › Agentes de IA.</p>
        <table><tbody>${[["Consultar e pedir", "/mcp?perfil=consulta"], ["Curadoria do dia (é o que vem sem perfil)", "/mcp"], ["Corrigir parsers", "/mcp?perfil=parsers"], ["Dia a dia, o que o cliente recebe", "/mcp?perfil=essencial"], ["Tudo", "/mcp?perfil=completo"], ["Capturar o que falta, na sua máquina", "/captura.py"], ["Consertar um parser, na sua máquina", "/reparo.py"], ["Robô modelo (Python)", "/robo.py"], ["Rotas do cliente", "/docs/cliente"]].map(([t, u]) => `<tr><td>${t}</td><td><code>${location.origin}${u}</code></td></tr>`).join("")}</tbody></table></details>`);
    det('<p class="apagado">Escolha um item da fila para resolver aqui.</p>');
    $("painelOp").onclick = async (ev) => {
      const b = ev.target.closest("button"); if (!b) return;
      if (b.dataset.ir) return trocar(b.dataset.ir);
      try {
        if (b.dataset.processo) await abrir(b.dataset.processo);
        if (b.dataset.reabrir) { await enviar("/v1/tarefas:devolver", {reabrir: JSON.parse(b.dataset.reabrir)}); return await OPERACAO.hoje(); }
        if (b.dataset.visto) { await enviar("/v1/curadoria/hoje:visto", {}); return await OPERACAO.hoje(); }
        if (b.dataset.troca) await verProposta(+b.dataset.troca);
        if (b.dataset.conflitos) await conflitosEmLote();
        if (b.dataset.releituras) await fichasEmEspera();
        if (b.dataset.parciais) {
          const pedido = {parciais: true, pecas: ["dados"]};
          const s = await enviar("/v1/pedidos:lote", {...pedido, simular: true});
          if (!s.criados) return alert("Nada a pedir: as parciais já têm pedido em aberto.");
          if (confirm(`Criar ${s.criados} pedido(s) de captura para os robôs?`)) { await enviar("/v1/pedidos:lote", pedido); await OPERACAO.hoje(); }
        }
      } catch (e) { erro(e); }
    };
  },

  async saude() {
    const parsers = await api("/v1/operacao/saude-parsers");
    const t = await api("/v1/telemetria");
    const { itens: controles } = await api("/v1/controles");
    const cor = {ok: "confirmado", atencao: "conflito", critico: "conflito"}[t.estado] || "";
    op(`<div class="filtros"><b>Estado geral</b> <span class="chip ${cor}">${esc(t.estado)}</span>
        <button class="mini" data-op="saude">atualizar</button></div>
      ${memoriaHtml(t.infra.memoria)}
      <h3>Processo de controle por fonte</h3>
      <p class="apagado">Um processo que você conhece, recapturado todo dia. Se ele deixar de sair como sempre, a página da fonte pode ter mudado.</p>
      ${controles.map((c) => `<div class="grupo${c.problemas.length ? " gravidade-alta" : ""}"><b>${esc(c.fonte)}</b> <span class="chip ${c.problemas.length ? "conflito" : c.situacao === "ok" ? "confirmado" : ""}">${esc(CONTROLE[c.situacao])}</span> <a href="#" data-processo="${esc(c.numero)}">${esc(c.numero)}</a>
        ${c.problemas.map((p) => `<div>${esc(p)}</div>`).join("")}<div class="apagado">esperado: ${c.esperado.campos.length} campos da capa, ${c.esperado.partes} partes, andamentos de ${c.esperado.horarios_de_andamento} horários · última captura ${c.ultima_captura ? data(c.ultima_captura) : "nenhuma"}</div>
        <div class="alt so-curador">${c.situacao === "diferente" ? `<button class="mini" data-aceitar="${esc(c.fonte)}">aceitar como está agora</button> ` : ""}<button class="mini" data-tirar="${esc(c.fonte)}">deixar de conferir</button></div></div>`).join("")}
      <div class="filtros"><input id="ctFonte" placeholder="fonte (ex.: pje)" size="14"><input id="ctNumero" placeholder="número do processo" size="28"><button id="ctDefinir">Usar como controle</button></div>
      <h3>Saúde dos parsers · últimas 24 horas</h3>
      ${parsers.itens.length ? parsers.itens.map(p => `<div class="grupo"><b>${esc(p.script)}@${esc(p.script_versao)}</b> · ${esc(p.falhas)} falhas em ${esc(p.total)} · ${esc(p.sucesso_pct)}% de sucesso<div class="apagado">Última execução ${esc(new Date(p.ultima*1000).toLocaleString("pt-BR"))}</div></div>`).join("") : "<p>Sem execuções recentes.</p>"}
      ${t.melhorias.length ? t.melhorias.map((m, i) => `
        <div class="grupo gravidade-${esc(m.gravidade)}" data-melhoria="${i}" style="cursor:pointer">
          <div><b>${esc(m.titulo)}</b> <span class="chip">${esc(m.gravidade)}</span> <span class="chip">${esc(m.codigo)}</span></div>
          <div class="apagado">${esc(m.acao)}</div>${m.onde ? `<div class="apagado">onde: <code>${esc(m.onde)}</code></div>` : ""}
        </div>`).join("") : `<p class="apagado">Nada a fazer: nenhuma melhoria sugerida.</p>`}`);
    $("painelOp").onclick = async (ev) => {
      const { aceitar, tirar, processo } = ev.target.dataset;
      if (processo) { ev.preventDefault(); return abrir(processo); }
      try {
        if (ev.target.id === "ctDefinir") await enviar("/v1/controles", {fonte: $("ctFonte").value.trim(), numero: $("ctNumero").value.trim()}, "PUT");
        else if (aceitar) { if (!confirm(`Aceitar o que ${aceitar} trouxe na última captura como o esperado?`)) return; await enviar("/v1/controles", {fonte: aceitar}, "PUT"); }
        else if (tirar) { if (!confirm(`Deixar de conferir ${tirar}?`)) return; await api("/v1/controles/" + encodeURIComponent(tirar), {method: "DELETE"}); }
        if (ev.target.id === "ctDefinir" || aceitar || tirar) return trocar("saude");
      } catch (e) { return erro(e); }
      const g = ev.target.closest("[data-melhoria]"); if (g) det(`<div class="cartao"><h3>evidência</h3>${json(t.melhorias[+g.dataset.melhoria].evidencia)}</div>`);
      if (ev.target.dataset.op) trocar(ev.target.dataset.op);
    };
    const { melhorias, ...retrato } = t;
    let consumo = "";
    try {
      const c = await api("/v1/telemetria/consumo"), u = c.uso, nunca = [...u.sem_uso.ferramentas, ...u.sem_uso.rotas];
      consumo = `<div class="cartao"><h3>o que cada acesso usa · ${u.dias} dias</h3><p class="apagado">Só contagem, desde ${esc(u.contando_desde.split("-").reverse().join("/"))}. Nunca o número do processo nem a pergunta.</p>
        <div class="rola"><table><thead><tr><th>Quem</th><th>Chamadas</th><th>Com erro</th><th>Mais usados</th></tr></thead><tbody>${u.acessos.map((a) =>
          `<tr><td>${esc(a.nome || a.quem)}${a.nome ? `<br><span class="apagado">${esc(a.quem)}</span>` : ""}</td><td>${a.n}</td><td>${a.erros}</td><td class="apagado">${a.mais_usados.map((i) => `${esc(i.nome)} (${i.n})`).join("<br>")}</td></tr>`).join("")}</tbody></table></div>
        <details><summary>${nunca.length} que ninguém chamou</summary><p class="apagado">${nunca.map(esc).join("<br>")}</p></details></div>
        <div class="cartao"><h3>consumo por token desde ${esc(quando(c.desde))} · teto ${c.limite_por_minuto || "desligado"}/min</h3>
        <table><thead><tr><th>Quem</th><th>Token</th><th>Requisições</th><th>Pico/min</th><th>Barrados</th><th>IPs</th></tr></thead><tbody>${c.tokens.map((t) =>
          `<tr><td>${esc(t.quem)}</td><td class="apagado">${esc(t.token)}</td><td>${t.n}</td><td>${t.pico_minuto}</td><td>${t.barrados ? `<span class="chip conflito">${t.barrados}</span>` : 0}</td><td class="apagado">${Object.keys(t.ips).map(esc).join(", ")}</td></tr>`).join("")}</tbody></table>
        ${Object.keys(c.falhas_autenticacao).length ? `<p class="apagado">tokens inválidos por IP: ${Object.entries(c.falhas_autenticacao).map(([ip, n]) => `${esc(ip)} ${n}`).join(" · ")}</p>` : ""}</div>`;
    } catch (e) { /* só ia/curador */ }
    let config = "";
    try {
      const c = await api("/v1/configuracao");
      config = `<div class="cartao"><h3>configuração · ${esc(c.versao)} · ${esc(c.imagem)} · ${esc(c.commit)}</h3>${c.avisos.map((a) =>
        `<div class="aviso ${esc(a.nivel)}"><b>${esc(a.codigo)}</b> ${esc(a.mensagem)}</div>`).join("") || `<p class="apagado">nada a apontar</p>`}</div>`;
    } catch (e) { /* só curador */ }
    det(`${config}<div class="cartao"><h3>retrato</h3><details><summary>ver JSON</summary>${json(retrato)}</details></div>${consumo}`);
  },

  // Os problemas anotados por clientes, agentes e equipe (D-216), uma página por vez.
  async sinais(estado = "aberto", categoria = "") {
    const aberto = estado === "aberto";
    const pagina = (depois) => api("/v1/sinais?limite=30&estado=" + estado + (categoria ? "&categoria=" + categoria : "") + (depois ? "&depois_de=" + depois : ""));
    const {sinais, total, proximo} = await pagina();
    let cursor = proximo;
    const desenho = (s) => `
      <div class="grupo" data-sinal="${s.id}">
        <b>#${s.id}</b> <span class="chip">${esc(CATEGORIA[s.categoria] || s.categoria)}</span> <span class="chip">${esc(s.quem || s.papel)}</span> ${data(s.criado_em)}${s.vezes > 1 ? ` · <b>${s.vezes} vezes</b>, a última ${data(s.visto_em)}` : ""}
        <div>${esc(s.texto)}</div>${s.contexto && s.contexto.pior_ms ? `<div class="apagado">${s.contexto.vezes} vezes em ${s.contexto.em_minutos} min: média de ${segundos(s.contexto.media_ms)}, a pior com ${segundos(s.contexto.pior_ms)}, na versão ${esc(s.contexto.versao)}</div>` : ""}${s.entidade ? `<a href="#" data-abrir="${esc(s.entidade)}">${esc(s.entidade)}</a>` : ""}
        <button class="mini" data-historico>Histórico</button>
        <div class="filtros">
          <input data-nota placeholder="Nota interna ou motivo" size="30">
          ${aberto ? `<button data-fase="investigando">Investigar</button>
            <button data-fase="diagnosticado">Registrar diagnóstico</button>
            <button data-fase="validacao">Validar</button>
            <input data-resposta placeholder="Resposta ao cliente (opcional)" size="32">
            <button data-fase="resolvido">Resolver</button>` : '<button data-fase="reaberto">Reabrir</button>'}
        </div>
      </div>`;
    op(`<p class="apagado">O que clientes, agentes e equipe anotaram de errado ou incomum. ${total} ${aberto ? "em aberto" : "resolvido(s)"}.</p>
      <div class="filtros"><select id="sCategoria" aria-label="categoria"><option value="">todas as categorias</option>${Object.entries(CATEGORIA).map(([k, v]) => `<option value="${k}" ${k === categoria ? "selected" : ""}>${v}</option>`).join("")}</select>
        <button id="alternarSinais">Ver ${aberto ? "resolvidos" : "abertos"}</button>
        ${aberto && eu.papel === "curador" ? '<button id="sLink">Link para a IA de desenvolvimento</button>' : ""}</div><div id="segredo"></div>
      <div id="sLista">${sinais.map(desenho).join("") || "<p>Nenhum problema aqui.</p>"}</div><button id="sMais" ${cursor ? "" : "hidden"}>Mostrar mais</button>`);
    $("alternarSinais").onclick = () => OPERACAO.sinais(aberto ? "resolvido" : "aberto", categoria).catch(erro);
    $("sCategoria").onchange = () => OPERACAO.sinais(estado, $("sCategoria").value).catch(erro);
    $("sMais").onclick = async () => {
      $("sMais").disabled = true;
      try { const p = await pagina(cursor); $("sLista").insertAdjacentHTML("beforeend", p.sinais.map(desenho).join("")); cursor = p.proximo; $("sMais").hidden = !cursor; }
      catch (e) { erro(e); }
      $("sMais").disabled = false;
    };
    if ($("sLink")) $("sLink").onclick = async () => {
      erro();
      try {
        const l = await enviar("/v1/amostras/links", {horas: 24});
        $("segredo").innerHTML = `<p class="aviso alerta">Vale 24 horas e abre dados reais: cole só no chat de quem vai programar. Para cancelar: Manutenção, Amostras.</p><textarea id="sTexto" readonly rows="6">${mensagemDoLink(l)}</textarea><button id="sCopiar">Copiar mensagem</button>`;
        $("sCopiar").onclick = () => copiarDe($("sCopiar"), $("sTexto"));
      } catch (e) { erro(e); }
    };
    $("painelOp").onclick = async (ev) => {
      const el = ev.target;
      const bloco = el.closest("[data-sinal]");
      if (!bloco) return;
      if (el.dataset.abrir) { ev.preventDefault(); abrir(el.dataset.abrir); return; }
      const caminho = "/v1/sinais/" + bloco.dataset.sinal;
      const fase = el.dataset.fase;
      try {
        erro();
        if (fase) {
          const nota = bloco.querySelector("[data-nota]").value.trim();
          if (nota.length < 3) return erro("Escreva uma nota interna de pelo menos 3 caracteres.");
          el.disabled = true;
          if (fase === "resolvido") {
            const resposta = bloco.querySelector("[data-resposta]").value.trim();
            await enviar(caminho + "/resolver", {resolucao:nota, resposta_cliente:resposta || null});
          } else {
            await enviar(caminho + "/andamentos", {fase, nota});
          }
          if (fase === "resolvido" || fase === "reaberto") {
            bloco.remove();
          } else {
            bloco.querySelector("[data-nota]").value = "";
          }
          contadores();
        } else if (!el.hasAttribute("data-historico")) return;
        const {historico} = await api(caminho);
        $("detalhe").innerHTML = "<h3>Histórico #" + bloco.dataset.sinal + "</h3>" +
          (historico.map(e => `<p><b>${esc(e.fase)}</b> · ${data(e.quando)} · ${esc(e.responsavel || e.autor)}<br>${esc(e.nota)}
            ${e.resposta ? "<br>Resposta ao cliente: " + esc(e.resposta) : ""}</p>`).join("") || "Sem registros anteriores.");
      } catch (e) { erro(e); }
      finally { if (fase) el.disabled = false; }
    };
  },

  async manutencao() {
    op(`<p class="apagado">Descarta o corpo de brutos já incorporados (o resultado limpo fica) e libera espaço; também roda sozinha no agendamento. Fica registrada na auditoria.</p>
      <div class="bloco"><button class="primario" id="mRodar">Rodar manutenção agora</button><button id="mPedidos">Ver pedidos aos robôs</button></div><div id="mResultado"></div>`);
    $("mRodar").onclick = async () => { if (!confirm("Rodar a manutenção agora?")) return; try { $("mResultado").innerHTML = `<div class="cartao"><h3>resultado</h3>${json(await enviar("/v1/manutencao"))}</div>`; } catch (e) { erro(e); } };
    $("mPedidos").onclick = verPedidos;
    try { const { itens } = await api("/v1/auditoria?acao=manutencao&limite=10"); det(`<div class="cartao"><h3>últimas manutenções</h3>${itens.map((i) => `<div class="campo"><span>${data(i.quando)}</span><span class="apagado">${esc(JSON.stringify(i.detalhes))}</span></div>`).join("") || `<p class="apagado">nenhuma ainda</p>`}</div>`); } catch (e) { /* curador */ }
  },

  async auditoria() {
    op(`<div class="filtros"><input id="aAcao" placeholder="ação (ex.: aprovar_proposta, consulta_sql)" size="34"><input id="aAlvo" placeholder="alvo" size="20"><button id="aBuscar">Filtrar</button></div>
      <table><thead><tr><th>Quando</th><th>Quem</th><th>Ação</th><th>Alvo</th></tr></thead><tbody id="aLista"></tbody></table>`);
    let itens = [];
    const carregar = async () => {
      const p = new URLSearchParams({limite: "300"}); if ($("aAcao").value.trim()) p.set("acao", $("aAcao").value.trim()); if ($("aAlvo").value.trim()) p.set("alvo", $("aAlvo").value.trim());
      itens = (await api("/v1/auditoria?" + p)).itens;
      $("aLista").innerHTML = itens.map((i, n) => `<tr class="linha" data-a="${n}"><td class="apagado">${data(i.quando)}</td><td>${esc(i.quem)}</td><td><span class="chip">${esc(i.acao)}</span></td><td>${esc(i.alvo || "")}</td></tr>`).join("") || `<tr><td colspan="4" class="apagado">Nada registrado.</td></tr>`;
    };
    $("aBuscar").onclick = () => carregar().catch(erro);
    $("aLista").onclick = (ev) => { const tr = ev.target.closest("[data-a]"); if (tr) { const i = itens[+tr.dataset.a]; det(`<div class="cartao"><h3>${esc(i.acao)} · ${data(i.quando)}</h3>${json(i)}</div>`); } };
    await carregar();
  },
});
