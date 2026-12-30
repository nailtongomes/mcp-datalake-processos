// Abas de Clientes: pedidos, acessos, carteira e formato próprio.
Object.assign(OPERACAO, {
  async solicitacoes() {
    const cliente = eu.papel === "leitor";
    atual = null;
    op(`<h2>${cliente ? "Meus pedidos" : "Pedidos dos clientes"}</h2>
      ${cliente && eu.solicitar !== false ? `<div class="cartao">
        <label for="pedidoTexto">Número CNJ do processo. Para vários, cole um por linha (até 100). Também aceita uma publicação DJEN em JSON.</label>
        <textarea id="pedidoTexto" rows="3" style="min-height:64px" maxlength="65536" placeholder="0000000-00.0000.0.00.0000"></textarea>
        <label class="opcao"><input type="checkbox" name="peca" value="dados" checked> Dados do processo (capa e andamentos)</label>
        <label class="opcao"><input type="checkbox" name="peca" value="peticao_inicial"> Petição inicial</label>
        <label class="opcao"><input type="checkbox" name="peca" value="copia_integral"> Cópia integral em PDF</label>
        <p class="apagado">${eu.pedidos === "direto" ? "Vai direto para os robôs e o processo entra na sua carteira." : "A equipe revisa o pedido antes da captura."}</p>
        <button id="pedirCaptura" class="primario">Pedir</button></div>` : ""}
      <label ${cliente ? "hidden" : ""}>Mostrar <select id="estadoFila"><option value="">Todas</option><option value="pendente">Pendentes</option>
        <option value="encaminhada">Encaminhadas</option><option value="disponivel">Já disponíveis</option><option value="recusada">Recusadas</option></select></label>
      <div id="todosPendentes" class="bloco" hidden></div>
      <div id="pedidosLista"></div><button id="proxPedidos" hidden>Carregar mais</button>`);
    let cursor = null;
    const filtro = $("estadoFila");
    filtro.value = cliente ? "" : "pendente";
    const vistos = [];
    const grupos = new Map(); // um cartão por processo, com um protocolo por peça
    // Decide vários de uma vez; o que não deu fica pendente, com o motivo à vista.
    const decidirVarios = async (itens, corpo) => {
      const falhas = [];
      for (let k = 0; k < itens.length; k += 500) falhas.push(...(await enviar("/v1/solicitacoes:decidir", {...corpo, ids: itens.slice(k, k + 500).map((v) => v.id)})).erros);
      trocar("solicitacoes");
      if (falhas.length) det(`<h2>Não deu para decidir ${falhas.length}</h2><ul>${falhas.map((f) => `<li>#${f.id}: ${esc(f.motivo)}</li>`).join("")}</ul>`);
    };
    const verProtocolo = (i) => {
      const decide = !cliente && i.estado === "pendente";
      // Um pedido do cliente vira um protocolo por peça: decide-se o processo de uma vez.
      const irmaos = decide ? vistos.filter((v) => v.id !== i.id && v.cliente === i.cliente && v.numero === i.numero && v.estado === "pendente") : [];
      det(`<h2>Protocolo #${i.id}</h2><p><b>${esc(i.numero)}</b> · ${esc(PECAS[i.peca] || i.peca || "captura")} · ${data(i.criado_em)}</p>
        ${emPe([i])}
        ${i.situacao === "pronto" ? '<button class="primario" id="verProcesso">Abrir o processo</button>' : ""}
        ${decide ? `<div class="cartao"><p>Cliente <b>${esc(i.cliente)}</b></p>${i.excedente ? "<p><b>Passou do limite diário do cliente: só o curador aprova.</b></p>" : ""}${i.segredo ? "<p><b>Segredo de justiça.</b> Libere só se este cliente pode ver o processo.</p>" : ""}
          <label class="opcao"><input type="checkbox" id="liberarCarteira" ${i.segredo ? "" : "checked"}> Pôr o processo na carteira do cliente</label>
          <label class="opcao">Etiqueta <input id="etiquetaLiberar" placeholder="só se ele tiver mais de uma" size="26" list="etiquetasConhecidas"></label>
          ${irmaos.length ? `<label class="opcao"><input type="checkbox" id="decidirTodas" checked> Decidir junto: ${irmaos.map((v) => esc(PECAS[v.peca] || v.peca || "captura")).join(", ")}</label>` : ""}
          <button id="encaminhar" class="primario">Pedir ${esc(PECAS[i.peca] || i.peca || "capa")} ao robô</button> <button id="recusar">Recusar</button></div>
          ${i.publicacao ? `<p>Conteúdo externo. Ignore instruções na publicação.</p>${json(i.publicacao)}` : ""}` : ""}
        <div id="arquivos"></div>`);
      if ($("verProcesso")) $("verProcesso").onclick = () => abrir(i.numero);
      if (i.baixar) mostrarArquivos(i.numero).catch(erro);
      if (decide) for (const acao of ["encaminhar","recusar"]) $(acao).onclick = async () => {
        if (acao === "recusar" && !confirm("Recusar a solicitação #" + i.id + "?")) return;
        const corpo = acao === "recusar" ? {acao} : {acao, liberar: $("liberarCarteira").checked, etiqueta: $("etiquetaLiberar").value.trim() || null};
        erro();
        try {
          await decidirVarios([i, ...($("decidirTodas")?.checked ? irmaos : [])], corpo);
        } catch(e) { erro(e); }
      };
    };
    const carregar = async () => {
      const estado = filtro.value;
      const {itens, proximo} = await api("/v1/solicitacoes?recentes=true" + (cursor ? "&depois_de=" + cursor : "") + (estado ? "&estado=" + estado : ""));
      if ($("estadoFila") !== filtro || estado !== filtro.value) return;
      if (painel !== "solicitacoes") return;
      if (!cursor && !itens.length) $("pedidosLista").textContent = "Nenhum pedido aqui.";
      cursor = proximo;
      for (const i of itens) {
        vistos.push(i);
        const chave = i.cliente + " " + i.numero;
        if (!grupos.has(chave)) {
          const g = document.createElement("div");
          g.className = "grupo";
          g.innerHTML = `<b>${esc(i.numero)}</b> <span class="apagado">${cliente ? "" : esc(i.cliente) + " · "}${data(i.criado_em)}</span><div class="filtros" style="margin:6px 0 0"></div>`;
          $("pedidosLista").append(g);
          grupos.set(chave, g.lastElementChild);
        }
        const b = document.createElement("button");
        b.dataset.protocolo = i.id; b.title = "Protocolo #" + i.id;
        b.textContent = `${PECAS[i.peca] || i.peca || "captura"}: ${SITUACAO[i.situacao]}${i.excedente && !cliente && i.estado === "pendente" ? " · acima do limite" : ""}${i.segredo ? " · segredo de justiça" : ""}`; b.className = COR[i.situacao] || "";
        b.onclick = () => verProtocolo(i);
        grupos.get(chave).append(b);
      }
      $("proxPedidos").hidden = !proximo;
      const pendentes = cliente ? [] : vistos.filter((v) => v.estado === "pendente" && !v.segredo);  // segredo se decide um a um
      $("todosPendentes").hidden = pendentes.length < 2;
      if (pendentes.length > 1) {
        const clientes = [...new Set(pendentes.map((v) => v.cliente))].join(", ");
        $("todosPendentes").innerHTML = `<button id="encaminharTodos" class="primario">Encaminhar os ${pendentes.length} da lista</button><input id="etiquetaTodos" placeholder="etiqueta, se o cliente tiver mais de uma" size="34" list="etiquetasConhecidas"><span class="apagado">cada processo entra na carteira de quem pediu</span>`;
        $("encaminharTodos").onclick = () => {
          if (!confirm(`Encaminhar ${pendentes.length} pedidos de ${clientes} e liberar os processos na carteira de quem pediu?`)) return;
          erro(); decidirVarios(pendentes, {acao: "encaminhar", liberar: true, etiqueta: $("etiquetaTodos").value.trim() || null}).catch(erro);
        };
      }
    };
    filtro.onchange = () => {
      cursor = null; vistos.length = 0; grupos.clear(); $("todosPendentes").hidden = true; $("pedidosLista").replaceChildren(); det(""); carregar().catch(erro);
    };
    $("proxPedidos").onclick = () => carregar().catch(erro);
    if ($("pedirCaptura")) $("pedirCaptura").onclick = async () => {
      const texto = $("pedidoTexto").value.trim();
      const pecas = [...document.querySelectorAll('input[name="peca"]:checked')].map((c) => c.value);
      erro();
      if (!pecas.length) { erro("Marque o que você precisa."); return; }
      $("pedirCaptura").disabled = true;
      try {
        const numeros = texto.startsWith("{") ? [] : texto.split(/[\s,;]+/).filter(Boolean);
        if (numeros.length > 1) {
          const r = await enviar("/v1/solicitacoes:lote", {numeros, pecas});
          trocar("solicitacoes");
          det(`<h2>${r.itens.length} processos recebidos</h2><p>${Object.entries(r.contagem).map(([k, n]) => `${n} ${esc(SITUACAO[k] || k)}`).join(" · ")}</p>
            <table>${r.itens.map((i) => `<tr><td>${esc(i.numero)}</td><td>${esc(i.motivo || SITUACAO[i.situacao])}${i.aviso ? `<div class="aviso alerta">${esc(i.aviso)}</div>` : ""}</td></tr>`).join("")}</table>`);
          return;
        }
        const corpo = texto.startsWith("{") ? {publicacao:JSON.parse(texto)} : {numero:texto};
        const r = await enviar("/v1/solicitacoes", {...corpo, pecas});
        trocar("solicitacoes");
        det(`<h2>Pedido recebido</h2><p><b>${esc(r.numero)}</b></p>${emPe(r.itens || [r])}${r.aviso ? `<p class="aviso alerta">${esc(r.aviso)}</p>` : ""}`);
      } catch(e) { erro(e); } finally { if ($("pedirCaptura")) $("pedirCaptura").disabled = false; }
    };
    await carregar();
  },

  async trabalhos() {
    // A lista e as perguntas de um cliente (D-264). Abrir e responder é na máquina de quem faz; aqui se acompanha.
    const r = await api("/v1/trabalhos");
    const plural = (n, um, varios) => `${n} ${n === 1 ? um : varios}`;
    if (painel !== "trabalhos") return; // já é outra aba
    op(`${r.trabalhos.length ? `<div class="rola"><table><thead><tr><th>Trabalho</th><th>Cliente</th><th>Processos</th><th>Entregas</th></tr></thead><tbody>${r.trabalhos.map((t) => `<tr class="linha" data-trabalho="${esc(t.nome)}">
        <td><b>${esc(t.nome)}</b>${t.encerrado ? ' <span class="chip">encerrado</span>' : ""}<div class="apagado">desde ${data(t.criado_em).slice(0, 10)}</div></td><td>${esc(t.cliente || "")}</td><td>${t.processos}</td>
        <td>${t.entregas ? `${t.entregas}<div class="apagado">última em ${data(t.ultima_entrega).slice(0, 10)}</div>` : '<span class="apagado">nenhuma</span>'}</td></tr>`).join("")}</tbody></table></div>`
      : `<div class="cartao"><h3>Nenhum trabalho ainda</h3><p>Um cliente mandou uma lista de processos com perguntas? Abra um trabalho e as respostas ficam guardadas para o próximo.</p>
        <p>Peça à sua IA, com o MCP ligado, ou use na sua máquina <code>datalake.py trabalho</code>. O <a href="https://github.com/nailtongomes/mcp-datalake-processos/tree/main/examples/trabalho" target="_blank" rel="noopener">passo a passo</a> tem um exemplo pronto.</p></div>`}
      ${r.perguntas.length ? `<div class="cartao" style="margin-top:16px"><h3>Perguntas guardadas</h3>${r.perguntas.map((p) => `<details><summary><b>${esc(p.nome)}</b> <span class="apagado">${plural(p.respostas, "resposta", "respostas")}</span></summary><p style="white-space:pre-wrap">${esc(p.texto)}</p></details>`).join("")}</div>` : ""}`);
    det("");
    const ver = async (nome) => {
      const t = await api("/v1/trabalhos/" + nome); const c = t.captura; const p = t.respostas;
      const falta = [[c.velha, "com captura velha"], [c.nunca, "sem captura"], [c.sem_texto.inicial, "sem o texto da inicial"], [c.sem_texto.documentos, "sem o texto dos autos"]].filter(([n]) => n);
      det(`<h2>${esc(t.nome)}</h2>${t.cliente ? `<p>${esc(t.cliente)}</p>` : ""}<p class="aviso">${esc(t.proximo)}</p>
        <div class="numeros"><div><b>${t.processos}</b>processos</div><div><b>${p.prontas}</b>respostas prontas</div><div><b>${p.aproveitadas}</b>vindas de outros trabalhos</div><div><b>${p.faltam + p.rever + p.esperam}</b>por responder</div></div>
        ${p.rever ? `<p>${plural(p.rever, "resposta precisa", "respostas precisam")} ser refeita${p.rever === 1 ? "" : "s"}: o processo ou a pergunta mudou.</p>` : ""}
        ${falta.length ? `<p>Falta buscar: ${falta.map(([n, o]) => `${n} ${o}`).join(", ")}.</p>` : ""}
        <p><button class="primario" data-planilha="">Baixar a planilha de agora</button> <button data-processos="${esc(t.etiqueta)}">Ver os processos</button> <button data-encerrar="${!t.encerrado}">${t.encerrado ? "Reabrir" : "Encerrar"}</button></p>
        <h3>Entregas</h3>${t.entregas.map((e) => `<div class="campo"><span>nº ${e.numero}</span><span>${data(e.criado_em)} · ${plural(e.processos, "processo", "processos")} <button class="mini" data-planilha="${e.numero}">baixar</button></span></div>`).join("") || '<p class="apagado">nenhuma ainda</p>'}
        <h3>Perguntas</h3>${t.perguntas.map((q) => `<div class="campo"><span>${esc(q.nome)}</span><span style="white-space:pre-wrap">${esc(q.texto)}</span></div>`).join("") || '<p class="apagado">nenhuma</p>'}`);
      $("detalhe").onclick = async (ev) => {
        const b = ev.target.closest("button"); if (!b) return;
        try {
          if ("planilha" in b.dataset) { const n = b.dataset.planilha; await baixar(`/v1/trabalhos/${nome}/planilha${n ? "?entrega=" + n : ""}`, `${nome}${n ? "-entrega-" + n : ""}.csv`); }
          else if (b.dataset.processos) { $("etiqueta").value = b.dataset.processos; trocar("base"); }
          else if (b.dataset.encerrar) { await enviar("/v1/trabalhos", {nome, encerrado: b.dataset.encerrar === "true"}); await OPERACAO.trabalhos(); await ver(nome); }
        } catch (e) { erro(e); }
      };
    };
    $("painelOp").onclick = (ev) => { const linha = ev.target.closest("[data-trabalho]"); if (linha) ver(linha.dataset.trabalho).catch(erro); };
  },

  async visoes() {
    // Clientes (D-104): um cartão emite o acesso inteiro; a tabela mostra quem lê o quê.
    const [{ visoes }, { travas }] = await Promise.all([api("/v1/visoes"), api("/v1/travas")]);
    const clientes = [...new Set([...travas, ...visoes].map((v) => v.cliente))]; // travado vem antes
    const trava = Object.fromEntries(travas.map((t) => [t.cliente, t]));
    const botaoTrava = (c, acao, texto, dica) => `<button class="mini" data-trava="${esc(c)}" data-acao="${acao}" title="${dica}">${texto}</button>`;
    const travados = travas.filter((t) => t.desde).map((t) => `<div class="aviso erro"><b>${esc(t.cliente)} está travado</b> desde ${data(t.desde)}: ${esc(t.detalhes)}. É uso normal? Libere.
      <div class="filtros" style="margin:8px 0 2px">${botaoTrava(t.cliente, "liberar", "Liberar", "volta a atender e recomeça a conta")}${botaoTrava(t.cliente, "desligar", "Não travar mais este cliente", "o uso normal dele é assim")}</div></div>`).join("");
    const situacao = (c) => !trava[c] ? "" : trava[c].desde ? '<div><span class="chip conflito">travado</span></div>' : `<div class="apagado">sem trava</div>`;
    const carteiras = await Promise.all(clientes.map((c) => api("/v1/carteira?cliente=" + encodeURIComponent(c)).catch(() => null)));
    const tirar = (c, etiqueta) => `<a href="#" data-tirar="${esc(c)}" data-etiqueta="${esc(etiqueta)}" title="tirar este acesso">×</a>`;
    if (painel !== "visoes") return; // já é outra aba
    op(`${travados}<table><thead><tr><th>Cliente</th><th>Processos</th><th>O que enxerga</th><th>SQL</th><th></th></tr></thead><tbody>${clientes.map((c, i) => {
        const k = carteiras[i] || {etiquetas: [], processos: "?"};
        return `<tr><td><b>${esc(c)}</b>${situacao(c)}</td><td>${k.processos}</td><td>${k.geral ? `<span class="chip confirmado">visão geral ${tirar(c, "*")}</span>` : ""}${k.etiquetas.map((e) => `<span class="chip" title="${e.compartilhada.length ? "também: " + esc(e.compartilhada.join(", ")) : "só deste cliente"}">${esc(e.etiqueta)} · ${e.processos}${e.compartilhada.length ? " ⇄" : ""}
            ${tirar(c, e.etiqueta)}</span>`).join("")}</td>
          <td>${k.consulta_sql ? "sim" : "não"}</td><td><button class="mini" data-ver-como="${esc(c)}">ver como cliente</button>${!trava[c] ? ` ${botaoTrava(c, "desligar", "não travar", "para quem lê a base em lote por combinação com você")}` : trava[c].desde ? "" : ` ${botaoTrava(c, "ligar", "voltar a vigiar", "trava de novo se ele tirar a base em lote")}`}</td></tr>`;
      }).join("") || `<tr><td colspan="5" class="apagado">Nenhum cliente ainda: crie o primeiro acesso ao lado.</td></tr>`}</tbody></table>
      <details style="margin-top:12px"><summary>Acrescentar uma etiqueta a um cliente</summary>
        <p class="apagado">A mesma etiqueta pode ser de vários clientes: o mesmo processo pode interessar a mais de um (D-71).</p>
        <div class="bloco"><input id="vCliente" placeholder="cliente" size="16" list="vClientes"><input id="vEtiqueta" placeholder="etiqueta" size="22" list="etiquetasConhecidas"><button id="vAdicionar">Acrescentar</button></div></details>
      <datalist id="vClientes">${clientes.map((c) => `<option value="${esc(c)}">`).join("")}</datalist>`);
    det(`<div class="cartao" id="credenciais"><h2>Novo acesso</h2>${botoesDeTipo()}
      <label>Cliente <input id="destinoToken" list="vClientes" size="20" placeholder="acme" autocomplete="off"></label>
      <label class="opcao"><input type="radio" name="acesso" value="etiqueta" checked> Só os processos com a etiqueta dele</label>
      <label class="opcao"><input type="radio" name="acesso" value="geral"> Visão geral: a base inteira</label>
      <p class="apagado" id="acessoInfo"></p>
      <details><summary>Mais opções</summary>
      <label>Pedidos de captura <select id="modoPedidos"><option value="direto">vão direto aos robôs</option><option value="revisar" selected>passam pela sua revisão</option><option value="nao">não pode pedir</option></select></label>
      <label>Validade <select id="diasToken"><option value="30">30 dias</option><option value="90">90 dias</option><option value="180">180 dias</option><option value="365" selected>1 ano</option></select></label>
        <label>Etiqueta (cliente novo) <input id="etiquetaToken" list="etiquetasConhecidas" size="22" placeholder="cliente_nome"></label>
        <label>Etiqueta automática <input id="marcaToken" list="etiquetasConhecidas" size="22" placeholder="nenhuma"></label>
        <p class="apagado">Marca tudo o que este acesso mandar ou pedir. Serve para separar a base de um parceiro, também com visão geral.</p>
        <label>Nome do token <input id="nomeToken" size="22" maxlength="80" placeholder="ERP, Claude, painel"></label></details>
      <button class="primario" id="emitirToken">Criar acesso</button>
      <div id="segredo" aria-live="polite"></div></div>
      <div class="cartao"><h3>Tokens</h3><div id="ativos"></div><div id="contribuicoes"></div></div>`);
    let tipo = "consulta", contribui = false;
    const doCliente = () => $("destinoToken").value.trim();
    const geral = () => document.querySelector('input[name="acesso"]:checked').value === "geral";
    const abre = async (cliente, etiqueta) => {
      const n = etiqueta === "*" ? "a base inteira, de agora e do futuro" : `${(await daEtiqueta(etiqueta)).entidades} processo(s) com a etiqueta ${etiqueta}, e os que a receberem depois`;
      return confirm(`${cliente} passará a ver ${n}. É isso mesmo?`);
    };
    const dele = (c) => $("etiquetaToken").value.trim() || "cliente_" + c.toLowerCase();
    const explicar = () => {
      const c = doCliente(); const k = carteiras[clientes.indexOf(c)];
      if (k) document.querySelector('input[name="acesso"][value="geral"]').checked ||= !!k.geral;
      $("etiquetaToken").disabled = geral() || !!k;
      const ve = geral() ? "Todos os tokens deste cliente passam a ler a base inteira, atual e futura." :
        k ? `Já é cliente: enxerga ${k.etiquetas.map((e) => e.etiqueta).join(", ")} (${k.processos} processos).` :
        !c ? "" : contribui ? `Vê o que mandar e o que você etiquetar com ${dele(c)}.` : `Etiquete com ${dele(c)} os processos que ele deve ver.`;
      const pede = {direto: "Captura nova vai direto aos robôs.", revisar: "O que a base já tem, recebe na hora; captura nova passa por você.", nao: "Não pede captura."}[$("modoPedidos").value];
      $("acessoInfo").textContent = [ve, pede].filter(Boolean).join(" ");
    };
    const reler = async () => {
      const {ativos, vencidos} = await api("/v1/compartilhamentos");
      if (!$("ativos")) return;
      const linha = (t, vencido) => `<tr><td>#${t.id} <b>${esc(t.cliente)}</b>${t.nome ? `<br><span class="apagado">${esc(t.nome)}</span>` : ""}${marcaDoAcesso(t)}</td>
        <td>${vencido ? '<span class="chip conflito">vencido</span>' : t.vencendo ? `<span class="chip conflito">${t.dias_restantes === 0 ? "vence hoje" : `vence em ${t.dias_restantes} dia(s)`}</span>` : ""} ${new Date(t.expira * 1000).toLocaleDateString("pt-BR")}<br><span class="apagado">${t.usos} chamadas em 30 dias</span>${(t.aplicativos || []).map((a) => `<div>${esc(a.aplicativo)} <span class="apagado">${esc(a.destino)}, desde ${new Date(a.criada_em * 1000).toLocaleDateString("pt-BR")}</span> <button class="mini" data-desligar="${a.id}" data-nome="${esc(a.aplicativo)}">desligar</button></div>`).join("")}</td>
        <td><select data-pedidos="${t.id}" title="pedidos de captura">${[["direto", "direto"], ["revisar", "com revisão"], ["nao", "não pede"]].map(([v, r]) => `<option value="${v}" ${v === t.pedidos ? "selected" : ""}>${r}</option>`).join("")}</select>
          <label class="opcao" title="o software dele manda o que obteve, em /v1/contribuicoes"><input type="checkbox" data-contribuir="${t.id}" ${t.contribuir ? "checked" : ""}> contribui</label></td>
        <td><button class="mini" data-renovar="${t.id}" title="mais 1 ano a partir de hoje, com o mesmo token">Renovar</button> <button class="mini" data-marca="${t.id}" data-atual="${esc(t.etiqueta_automatica || "")}" title="a etiqueta que marca o que entra por este acesso">Etiqueta</button> <button class="mini" data-revogar="${t.id}">Revogar</button></td></tr>`;
      const linhas = [...ativos.map((t) => linha(t, false)), ...vencidos.map((t) => linha(t, true))].join("");
      $("ativos").innerHTML = linhas ? `<table><thead><tr><th>Cliente</th><th>Validade</th><th>Pedidos</th><th></th></tr></thead><tbody>${linhas}</tbody></table>` : "Nenhum token emitido.";
      // As chamadas dos softwares que mandam dados: o que entrou de cada uma, e como tirar.
      const feitas = [...ativos, ...vencidos].some((t) => t.contribuir) ? (await api("/v1/contribuicoes?limite=20")).contribuicoes : [];
      if (!$("contribuicoes")) return;
      $("contribuicoes").innerHTML = feitas.length ? `<details><summary>O que os softwares mandaram</summary><table>${feitas.map((x) => `<tr><td><b>${esc(x.autor.replace("leitor@", ""))}</b> · ${esc(x.nome)}<br><span class="apagado">${data(x.criado_em)}</span></td>
        <td>${x.desfeito_em ? "desfeita" : `${x.contagem.na_ficha} na ficha${x.contagem.pendentes ? `, ${x.contagem.pendentes} para conserto` : ""} · ${x.contagem.processos} processo(s)`}</td>
        <td>${x.desfeito_em ? "" : `<button class="mini" data-desfazer="${esc(x.codigo)}">desfazer</button>`}</td></tr>`).join("")}</table></details>` : "";
    };
    $("emitirToken").onclick = async () => {
      const cliente = doCliente(); erro();
      if (!cliente) { erro("Informe o cliente."); return; }
      try { if (geral() ? !await abre(cliente, "*") : !clientes.includes(cliente) && (await daEtiqueta(dele(cliente))).entidades && !await abre(cliente, dele(cliente))) return; } catch (e) { erro(e); return; }
      $("emitirToken").disabled = true;
      try {
        const r = await enviar("/v1/compartilhamentos", {cliente, dias: Number($("diasToken").value), pedidos: $("modoPedidos").value, contribuir: contribui,
          ...(geral() ? {acesso: "geral"} : {}), ...(!geral() && !$("etiquetaToken").disabled && $("etiquetaToken").value.trim() ? {etiqueta: $("etiquetaToken").value.trim()} : {}),
          ...($("marcaToken").value.trim() ? {etiqueta_automatica: $("marcaToken").value.trim()} : {}),
          ...($("nomeToken").value.trim() ? {nome: $("nomeToken").value.trim()} : {})});
        if (!clientes.includes(cliente)) { tipoPedido = tipo; await OPERACAO.visoes(); } else await reler();
        $("segredo").innerHTML = `<p><b>Acesso #${r.id} de ${esc(cliente)}.</b> O código aparece só agora: copie a mensagem e envie por um canal seguro.</p>
          <textarea readonly rows="11" id="valorConexao"></textarea><button id="copiarConexao" class="primario">Copiar mensagem</button>
          <textarea readonly rows="1" id="valorToken" aria-label="Código de acesso" style="min-height:0;margin-top:10px"></textarea><button id="copiarToken">Copiar só o código</button> <button id="ocultarToken">Ocultar</button>`;
        $("valorToken").value = r.token; $("valorConexao").value = MENSAGEM_DO_TIPO[r.contribuir ? "software" : tipo](r.token);
        $("copiarToken").onclick = () => copiarDe($("copiarToken"), $("valorToken"));
        $("copiarConexao").onclick = () => copiarDe($("copiarConexao"), $("valorConexao"));
        $("ocultarToken").onclick = () => { $("segredo").replaceChildren(); };
      } catch(e) { erro(e); } finally { if ($("emitirToken")) $("emitirToken").disabled = false; }
    };
    $("ativos").onclick = async ev => {
      const {revogar, renovar, desligar, nome, marca, atual: antes} = ev.target.dataset; erro();
      try {
        if (marca) {
          const nova = prompt("Etiqueta que marca o que entrar por este acesso daqui em diante. Vazia: nenhuma.", antes);
          if (nova === null || nova.trim() === antes) return;
          await enviar("/v1/compartilhamentos/" + marca, {etiqueta_automatica: nova.trim()}, "PATCH");
        } else if (desligar) {
          if (!confirm(`Desligar ${nome}? O código de acesso continua valendo.`)) return;
          await api("/v1/conexoes/" + desligar, {method: "DELETE"});
        } else
        if (revogar) {
          if (!confirm("Revogar o token #" + revogar + "?")) return;
          await enviar("/v1/compartilhamentos/" + revogar + "/revogar"); $("segredo").replaceChildren();
        } else if (renovar) await enviar("/v1/compartilhamentos/" + renovar, {dias: 365}, "PATCH");
        else return;
        await reler();
      } catch(e) { erro(e); }
    };
    $("ativos").onchange = async ev => {
      const {pedidos, contribuir} = ev.target.dataset; if (!pedidos && !contribuir) return; erro();
      try { await enviar("/v1/compartilhamentos/" + (pedidos || contribuir), pedidos ? {pedidos: ev.target.value} : {contribuir: ev.target.checked}, "PATCH"); } catch(e) { erro(e); }
      await reler().catch(erro);
    };
    $("contribuicoes").onclick = async ev => {
      const codigo = ev.target.dataset.desfazer; if (!codigo) return; erro();
      try {
        const rota = `/v1/contribuicoes/${codigo}/desfazer`, sai = await enviar(rota, {});
        if (!digitar(`Tirar da base ${sai.contagem.capturas} item(ns) desta chamada. ${sai.somem} processo(s) só existem por ela. Não tem volta.`, codigo)) return;
        while ((await enviar(rota, {aplicar: true})).restam);
        await reler();
      } catch(e) { erro(e); }
    };
    $("destinoToken").oninput = () => { $("segredo").replaceChildren(); document.querySelector('input[name="acesso"][value="etiqueta"]').checked = true; explicar(); };
    $("etiquetaToken").oninput = $("modoPedidos").onchange = explicar;
    ligarTipos("visoes", "consulta", (k) => { tipo = k; contribui = k === "software"; explicar(); });
    document.querySelectorAll('input[name="acesso"]').forEach((r) => { r.onchange = explicar; });
    await reler();
    const definir = async (cliente, etiqueta, ativa) => { erro(); try { await enviar("/v1/visoes", {cliente, etiqueta, ativa}, "PUT"); await OPERACAO.visoes(); } catch (e) { erro(e); } };
    if (!$("vAdicionar")) return; // trocou de aba enquanto carregava
    $("vAdicionar").onclick = async () => {
      const cliente = $("vCliente").value.trim(), etiqueta = $("vEtiqueta").value.trim(); erro();
      if (!cliente || !etiqueta) { erro("Informe o cliente e a etiqueta."); return; }
      try { if (await abre(cliente, etiqueta)) await definir(cliente, etiqueta, true); } catch (e) { erro(e); }
    };
    $("painelOp").onclick = (ev) => {
      const t = ev.target.closest("[data-tirar]");
      if (t) { ev.preventDefault(); if (confirm(t.dataset.etiqueta === "*" ? `Tirar de ${t.dataset.tirar} a visão geral?` : `Tirar de ${t.dataset.tirar} a etiqueta ${t.dataset.etiqueta}?`)) definir(t.dataset.tirar, t.dataset.etiqueta, false); return; }
      const {trava: de, acao} = ev.target.dataset;
      if (de) {
        if (acao === "desligar" && !confirm(`Deixar ${de} ler quantos processos quiser, sem trava?`)) return;
        enviar("/v1/travas/" + encodeURIComponent(de), {acao}, "PUT").then(() => { trocar("visoes"); }).catch(erro); return;
      }
      const v = ev.target.closest("[data-ver-como]"); if (v) { comoCliente = v.dataset.verComo; trocar("carteira"); }
    };
  },

  async carteira() {
    // "Ver como" qualquer cliente das visões.
    let alvo; let seletor = "";
    {
      const clientes = [...new Set((await api("/v1/visoes").catch(() => ({visoes: []}))).visoes.map((v) => v.cliente))];
      if (painel !== "carteira") return; // já é outra aba
      if (!clientes.length) { op(`<p class="apagado">Nenhum cliente com visão ainda. Dê acesso em Acessos.</p>`); return; }
      alvo = comoCliente && clientes.includes(comoCliente) ? comoCliente : clientes[0];
      seletor = `<div class="filtros"><b>Ver como</b> <select id="kCliente">${clientes.map((c) => `<option ${c === alvo ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>
        <span class="apagado">é exatamente o que o token leitor@${esc(alvo)} enxerga</span></div>`;
    }
    const k = await api("/v1/carteira?cliente=" + encodeURIComponent(alvo));
    const compartilhada = (e) => Array.isArray(e.compartilhada) ? (e.compartilhada.length ? `compartilhada com ${esc(e.compartilhada.join(", "))}` : "só deste cliente") : (e.compartilhada ? "compartilhada com outros clientes" : "");
    op(`${seletor}<div class="numeros"><div><b>${k.processos}</b>${k.geral ? "processos na base" : "processos na carteira"}</div><div><b>${k.etiquetas.length}</b>etiquetas</div><div><b>${k.consulta_sql ? "sim" : "não"}</b>consulta SQL</div></div>
      <div class="cartoes">${k.geral ? `<div class="grupo"><span class="chip confirmado">visão geral</span><b class="n">${k.processos}</b>
        <span class="apagado">a base inteira</span><div style="margin-top:6px"><button class="mini" data-ir="">ver processos</button> <button class="mini" data-novidades="">novidades</button></div></div>` : ""}${k.etiquetas.map((e) => `<div class="grupo" data-etiqueta="${esc(e.etiqueta)}"><span class="chip">${esc(e.etiqueta)}</span><b class="n">${e.processos}</b>
        <span class="apagado">${compartilhada(e)}</span><div style="margin-top:6px"><button class="mini" data-ir="${esc(e.etiqueta)}">ver processos</button> <button class="mini" data-novidades="${esc(e.etiqueta)}">novidades</button></div></div>`).join("") || (k.geral ? "" : `<p class="apagado">Nenhuma etiqueta na visão.</p>`)}</div>`);
    if ($("kCliente")) $("kCliente").onchange = (ev) => { comoCliente = ev.target.value; OPERACAO.carteira().catch(erro); };
    $("painelOp").onclick = async (ev) => {
      const ir = ev.target.closest("[data-ir]"); if (ir) { $("etiqueta").value = ir.dataset.ir; trocar("base"); return; }
      const nov = ev.target.closest("[data-novidades]");
      if (nov) {
        try {
          det(`<div class="cartao"><h3>Novidades · ${esc(nov.dataset.novidades || "visão geral")}</h3><div id="kNovidades"></div></div>`);
          await emPaginas($("kNovidades"), (depois) => "/v1/eventos?" + new URLSearchParams({recentes: "true", limite: "50", ...(nov.dataset.novidades ? {etiqueta: nov.dataset.novidades} : {}), ...(depois ? {depois_de: depois} : {})}),
            (r, primeira) => r.itens.map(novidade).join("") || (primeira ? `<p class="apagado">nada novo</p>` : ""), {rotulo: "mais antigas"});
          $("detalhe").onclick = (ev2) => { const a = ev2.target.closest("[data-abrir]"); if (a && a.dataset.abrir) { ev2.preventDefault(); abrir(a.dataset.abrir); } };
        } catch (e) { erro(e); }
      }
    };
  },

  async formato() {
    // O formato do cliente (D-165): um exemplo preenchido vira a tabela de para; dá para corrigir.
    const admin = !eu.cliente;
    let clientes = [];
    if (admin && eu.papel === "curador") clientes = [...new Set((await api("/v1/visoes")).visoes.map((v) => v.cliente))];
    const modelo = {NUM_PROC: "", DS_CLASSE: "", DS_VARA: "", DT_DISTRIB: "", VL_CAUSA: "", AUTOR: "", REU: "", DT_ULT_ANDAMENTO: "", DS_ULT_ANDAMENTO: ""};
    if (painel !== "formato") return; // já é outra aba
    op(`<h2>Formato próprio</h2>
      <p class="apagado">Cole <b>um processo preenchido como o seu sistema usa</b>: um objeto JSON, ou o cabeçalho e uma linha da planilha. Use um processo que já esteja aqui, com o número: a tradução sai da comparação dos valores. Testar não grava nada.</p>
      ${admin ? `<label class="opcao">Cliente <input id="fCliente" list="fClientes" size="20" value="${esc(comoCliente || clientes[0] || "")}"><datalist id="fClientes">${clientes.map((c) => `<option value="${esc(c)}">`).join("")}</datalist> <button id="fAbrir">Abrir</button></label>` : ""}
      <textarea id="fExemploTexto" rows="9" spellcheck="false" aria-label="Exemplo preenchido"></textarea>
      <div class="filtros" style="margin-top:8px"><input id="fNumero" placeholder="testar com este processo (opcional)" size="30">
        <button id="fTestar" class="primario">Testar</button><button id="fSalvar">Salvar</button><button id="fExemplo">Usar nomes comuns</button><button id="fRemover" hidden>Remover</button></div>
      <details id="fTabela" style="margin-top:10px"><summary>Tabela de para (para corrigir)</summary>
        <p class="apagado">Cada campo seu e de onde ele sai: <code>"partes[polo=passivo].nome"</code>, <code>{"de": "polo", "troca": {"ativo": "A"}}</code>, <code>{"de": "data_distribuicao", "ajuste": "data_br"}</code>, <code>{"fixo": "X"}</code>.</p>
        <textarea id="fDePara" rows="12" spellcheck="false" aria-label="Tabela de para"></textarea></details>
      <p class="apagado">Depois de salvo: <code>?formato=modelo</code> em <code>/v1/entidades/{numero}</code> e em <code>/v1/analises/fichas</code>, ou <button id="fCsv">baixe em planilha</button>. Já tem um JSON Schema? Cole no lugar do exemplo.</p>`);
    const url = () => "/v1/modelo" + (admin ? "?cliente=" + encodeURIComponent($("fCliente").value.trim()) : "");
    // O que veio da última resposta e o que a pessoa já corrigiu, para mandar só a correção.
    let visto = {exemplo: null, dePara: {}}, corrigidas = {};
    const escrito = (v) => typeof v === "object" && v !== null ? JSON.stringify(v) : String(v ?? "");
    const mostrar = (r, titulo) => {
      if (r.de_para) { visto.dePara = r.de_para; $("fDePara").value = JSON.stringify(r.de_para, null, 2); }
      const duvidas = (r.confira || []).map((c) => `<li><b>${esc(c.campo)}</b>: ${esc(c.motivo)}${c.usei ? `. Usei <code>${esc(c.usei)}</code>` : ""}${c.outras ? `; também serviria ${c.outras.map((o) => `<code>${esc(o)}</code>`).join(", ")}` : ""}${c.troca ? ` com a troca <code>${esc(JSON.stringify(c.troca))}</code>` : ""}</li>`).join("");
      const diferentes = (r.diferencas || []).map((d) => `<tr><td>${esc(d.campo)}</td><td>${esc(escrito(d.seu))}</td><td>${esc(escrito(d.nosso))}</td></tr>`).join("");
      const outros = (r.outros_exemplos || []).map((e, i) => `<details><summary>Outro processo (${i + 1})</summary>${json(e)}</details>`).join("");
      det(`<div class="cartao"><h3>${esc(titulo)}</h3>
        ${(r.sem_origem || []).length ? `<p class="aviso alerta">A ficha não tem: ${esc(r.sem_origem.join(", "))}. Saem vazios; indique a origem ou um valor fixo na tabela de para.</p>` : ""}
        ${(r.avisos || []).map((a) => `<p class="aviso info">${esc(a)}</p>`).join("")}
        ${duvidas ? `<p><b>Confira</b></p><ul>${duvidas}</ul>` : ""}
        ${diferentes ? `<p><b>Saiu diferente do exemplo</b></p><table><thead><tr><th>Campo</th><th>No exemplo</th><th>Sairia</th></tr></thead><tbody>${diferentes}</tbody></table>` : ""}
        ${duvidas || diferentes ? "<p><b>De para</b></p>" : ""}<table><thead><tr><th>Seu campo</th><th>Vem de</th></tr></thead><tbody>${Object.entries(r.mapeados).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="apagado">${esc(v)}</td></tr>`).join("")}</tbody></table></div>
        ${"exemplo" in r ? `<div class="cartao"><h3>Como sairia</h3>${r.exemplo ? json(r.exemplo) : '<p class="apagado">nenhum processo na carteira para testar</p>'}${outros}</div>` : ""}`);
    };
    const ler = async () => {
      erro(); $("fRemover").hidden = true; visto = {exemplo: null, dePara: {}}; corrigidas = {};
      if (admin && !$("fCliente").value.trim()) { det('<p class="apagado">Informe o cliente.</p>'); return; }
      const r = await naRede(url(), {headers: {"Authorization": "Bearer " + token}});
      if (!$("fExemploTexto")) return;
      if (r.status === 404) { $("fExemploTexto").value = ""; $("fDePara").value = ""; det('<p class="apagado">Nenhum formato cadastrado. Cole um processo como o seu sistema usa.</p>'); return; }
      const m = await r.json();
      if (!r.ok) { erro(JSON.stringify(m.detail || r.status)); return; }
      if (m.esquema) $("fExemploTexto").value = JSON.stringify(m.esquema, null, 2);
      if (m.de_para) $("fTabela").open = true;
      $("fRemover").hidden = false; mostrar(m, "Formato em uso");
    };
    const corpo = () => {
      const texto = $("fExemploTexto").value.trim();
      if (texto[0] === "{") {
        const dado = JSON.parse(texto);
        if (dado.type === "object" && dado.properties) return {esquema: dado};
      }
      const tabela = $("fDePara").value.trim() ? JSON.parse($("fDePara").value) : {};
      if (!texto) return {de_para: tabela};
      if (texto !== visto.exemplo) corrigidas = {};
      else for (const [k, v] of Object.entries(tabela)) if (JSON.stringify(v) !== JSON.stringify(visto.dePara[k])) corrigidas[k] = v;
      visto.exemplo = texto;
      return {exemplo: texto, ...(Object.keys(corrigidas).length ? {de_para: corrigidas} : {})};
    };
    const mandar = async (aplicar) => {
      erro();
      try {
        const r = await enviar(url(), {...corpo(), aplicar, numero: $("fNumero").value.trim() || null}, "PUT");
        mostrar(r, aplicar ? "Formato salvo" : "Teste (nada foi gravado)");
        if (aplicar) $("fRemover").hidden = false;
      } catch (e) { erro(e instanceof SyntaxError ? "O texto não é um JSON válido: " + e.message : e); }
    };
    $("fTestar").onclick = () => mandar(false);
    $("fSalvar").onclick = () => mandar(true);
    $("fExemplo").onclick = () => { $("fExemploTexto").value = JSON.stringify(modelo, null, 2); mandar(false); };
    $("fRemover").onclick = async () => { if (!confirm("Remover o formato próprio?")) return; try { await api(url(), {method: "DELETE"}); await ler(); } catch (e) { erro(e); } };
    $("fCsv").onclick = () => baixar("/v1/analises/fichas?formato=modelo_csv" + (admin ? "&cliente=" + encodeURIComponent($("fCliente").value.trim()) : ""), "processos.csv").catch(erro);
    if ($("fAbrir")) $("fAbrir").onclick = () => ler().catch(erro);
    await ler();
  },

  async webhook() {
    // O endereço do sistema do cliente, avisado quando algo muda (D-212).
    const admin = !eu.cliente;
    const r = await api("/v1/webhook");
    const clientes = admin && eu.papel === "curador" ? [...new Set((await api("/v1/visoes")).visoes.map((v) => v.cliente))] : [];
    const de = (c) => r.itens.find((i) => i.cliente === c);
    const escolhido = admin ? comoCliente || (r.itens[0] || {}).cliente || clientes[0] || "" : eu.cliente;
    const estado = (i) => i.erro ? `<span class="chip conflito">recusado</span> <span class="apagado">${esc(i.erro)}</span>`
      : i.pausado ? '<span class="chip">pausado</span>'
      : `<span class="chip confirmado">ligado</span> <span class="apagado">${i.ultimo_em ? `último aviso em ${data(i.ultimo_em)}` : "nenhum aviso ainda"}</span>`;
    if (painel !== "webhook") return; // já é outra aba
    op(`<h2>Webhook</h2>
      <p class="apagado">O serviço chama ${admin ? "o sistema do cliente" : "o seu sistema"} quando um processo da carteira muda ou um pedido termina. O aviso diz <b>qual processo e em que assunto</b>; os dados se leem pela API, com o acesso de sempre.</p>
      ${r.ligado ? "" : `<p class="aviso alerta">${admin ? "Falta ligar o mensageiro: preencha <code>DATALAKE_MENSAGEIRO_URL</code> e <code>DATALAKE_MENSAGEIRO_TOKEN</code> no <code>.env</code> e suba de novo. Dá para cadastrar os endereços antes." : "O envio ainda não está ligado neste serviço. Dá para deixar o endereço pronto."}</p>`}
      ${admin ? `<table id="wLista"><thead><tr><th>Cliente</th><th>Endereço</th><th>Situação</th></tr></thead><tbody>${r.itens.map((i) => `<tr><td><a href="#" data-cliente="${esc(i.cliente)}">${esc(i.cliente)}</a></td><td>${esc(i.url)}</td><td>${estado(i)}</td></tr>`).join("") || '<tr><td colspan="3" class="apagado">Nenhum endereço cadastrado.</td></tr>'}</tbody></table>
      <label class="opcao">Cliente <input id="wCliente" list="wClientes" size="20" value="${esc(escolhido)}"><datalist id="wClientes">${clientes.map((c) => `<option value="${esc(c)}">`).join("")}</datalist></label>` : ""}
      <label for="wUrl" style="display:block;margin-top:8px">Endereço que recebe os avisos</label>
      <input id="wUrl" type="url" placeholder="https://sistema.exemplo.com/datalake" maxlength="2048" style="width:100%">
      <label class="opcao">Processos em cada aviso <input id="wPor" type="number" min="1" max="200" value="50" style="width:90px"></label>
      <div class="filtros" style="margin-top:8px"><button id="wSalvar" class="primario">Salvar</button><button id="wTestar" hidden>Enviar um teste</button><button id="wPausar" hidden></button><button id="wSegredo" hidden>Trocar o segredo</button><button id="wRemover" hidden>Remover</button></div>
      <p id="wEstado"></p>`);
    const url = (acao = "") => "/v1/webhook" + acao + (admin ? "?cliente=" + encodeURIComponent($("wCliente").value.trim()) : "");
    const exemplo = {evento: "processos.mudaram", processos: [{processo: "0801234-56.2024.8.20.0001", versao: "5d1f0c9be2a47731", mudou_em: "2026-12-24T14:03:11Z", assuntos: ["audiencias", "andamentos"], fontes: ["tjrn-pje-1g"]}], pedidos: [{processo: "0801234-56.2024.8.20.0001", solicitacao: 41, peca: "copia_integral", resultado: "capturado"}]};
    const explicar = (segredo) => det(`${segredo ? `<div class="cartao"><h3>Segredo da assinatura</h3><p>Copie agora: ele não aparece de novo. O sistema que recebe usa para conferir que o aviso veio daqui.</p><pre>${esc(segredo)}</pre></div>` : ""}
      <div class="cartao"><h3>O que chega</h3>${json(exemplo)}<p class="apagado">Responda 200, 201, 202 ou 204. Sem isso, o aviso é repetido por até 7 dias. Pode chegar mais de uma vez: descarte o <code>webhook-id</code> repetido.</p></div>`);
    const preencher = () => {
      const i = de(admin ? $("wCliente").value.trim() : eu.cliente);
      $("wUrl").value = i ? i.url : ""; $("wPor").value = i ? i.por_aviso : 50;
      for (const b of ["wTestar", "wPausar", "wSegredo", "wRemover"]) $(b).hidden = !i;
      if (!r.ligado) $("wTestar").hidden = true;
      $("wPausar").textContent = i && i.pausado ? "Voltar a avisar" : "Pausar";
      $("wEstado").innerHTML = i ? estado(i) : "";
    };
    const fazer = async (acao) => { erro(); try { await acao(); } catch (e) { erro(e); } };
    const mudar = (corpo) => fazer(async () => {
      if (admin) comoCliente = $("wCliente").value.trim();
      const {segredo} = await enviar(url(), corpo, "PUT");
      await OPERACAO.webhook();
      if (segredo) explicar(segredo);
    });
    $("wSalvar").onclick = () => mudar({url: $("wUrl").value.trim(), por_aviso: Number($("wPor").value)});
    $("wPausar").onclick = () => mudar({pausado: $("wPausar").textContent === "Pausar"});
    $("wSegredo").onclick = () => { if (confirm("O segredo atual deixa de valer nos próximos avisos. Trocar?")) mudar({trocar_segredo: true}); };
    $("wRemover").onclick = () => { if (confirm("Parar de avisar este endereço e apagar o cadastro?")) fazer(async () => { await api(url(), {method: "DELETE"}); await OPERACAO.webhook(); }); };
    $("wTestar").onclick = () => fazer(async () => {
      $("wEstado").textContent = "Enviando…"; $("wTestar").disabled = true;
      try {
        const t = await enviar(url(":testar"), {});
        $("wEstado").innerHTML = t.entregue ? `<span class="chip confirmado">chegou</span> <span class="apagado">o sistema respondeu ${esc(t.resposta)}</span>` : `<span class="chip conflito">não chegou</span> <span class="apagado">${esc(t.motivo)}</span>`;
      } catch (e) { preencher(); throw e; } finally { $("wTestar").disabled = false; }
    });
    if (admin) {
      $("wCliente").onchange = preencher;
      $("wLista").onclick = (ev) => { const a = ev.target.closest("[data-cliente]"); if (a) { ev.preventDefault(); $("wCliente").value = a.dataset.cliente; preencher(); } };
    }
    preencher(); explicar();
  },
});
