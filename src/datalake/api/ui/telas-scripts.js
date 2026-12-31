// Abas de Scripts: parsers, propostas, coletores, roteiros, regras e amostras.
const nota = (n) => n.toLocaleString("pt-BR", {minimumFractionDigits: 1});

// A nota de cada fonte (D-162): o que piorou vem primeiro e já aberto.
const notasHtml = (r) => !r.itens.length ? "" : `<details ${r.piorou ? "open" : ""}><summary>Nota por fonte, últimos ${r.dias} dias${r.piorou ? `: ${r.piorou} ${r.piorou === 1 ? "piorou" : "pioraram"}` : ""}</summary>
  <table><thead><tr><th>Fonte</th><th>Nota</th><th>Por quê</th></tr></thead><tbody>${r.itens.map((i) => `<tr class="linha" data-fonte="${esc(i.fonte)}"><td><b>${esc(i.fonte)}</b></td>
    <td><span class="chip ${i.piorou ? "conflito" : i.nota >= 8 ? "confirmado" : ""}">${nota(i.nota)}</span>${i.antes === null ? "" : ` <span class="apagado">era ${nota(i.antes)}</span>`}</td><td>${esc(i.por_que.slice(0, 2).join("; ")) || '<span class="apagado">preenche tudo o que se espera</span>'}</td></tr>`).join("")}</tbody></table></details>`;

const notaDaFonteHtml = (i, dias) => `<div class="cartao"><h3 class="nome">${esc(i.fonte)}: ${nota(i.nota)}</h3>
  <p class="apagado">${i.capturas} capturas em ${dias} dias, ${i.pendentes} sem parser que entenda. A nota junta o que foi entendido e o quanto preencheu da ficha.</p>
  ${i.por_que.length ? `<ul>${i.por_que.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : ""}
  ${i.tipos.map((t) => `<h4>${esc(t.tipo)} <span class="chip">${t.leituras} lidas</span></h4>${t.campos.map((c) => `<div class="campo"><span>${esc(c.campo)}</span><span><span class="chip ${c.caiu ? "conflito" : c.pct >= 80 ? "confirmado" : ""}">${c.pct}%</span>${c.antes === undefined ? "" : ` <span class="apagado">eram ${c.antes}%</span>`}</span></div>`).join("")}
    ${t.nunca_traz.length ? `<div class="campo"><span>nunca traz</span><span class="apagado">${esc(t.nunca_traz.join(", "))}</span></div>` : ""}<div class="campo"><span>parser</span><span>${esc(t.parsers.join(", "))}</span></div>`).join("")}</div>`;

// O que mudou nos parsers e o que as primeiras capturas mostraram (D-182, D-183).
const SITUACAO_DA_TROCA = {observando: ["", "observando as primeiras capturas"], ok: ["confirmado", "lê tão bem ou melhor"], piorou: ["conflito", "lê pior"], desfeita: ["conflito", "desfeita"]};
const trocasHtml = (trocas) => !trocas.length ? "" : `<details ${trocas.some((t) => t.em_uso && t.situacao === "piorou") ? "open" : ""}><summary>Trocas dos últimos 30 dias (${trocas.length})</summary>${trocas.map((t) => { const [cor, texto] = SITUACAO_DA_TROCA[t.desfeita ? "desfeita" : t.situacao] || ["", t.em_uso ? "em uso" : "já substituída"];
  return `<div class="campo"><span><b>${esc(t.script)}</b> v${t.versao}<br><span class="apagado">${data(t.em)}</span></span><span><span class="chip ${cor}">${texto}</span>${t.automatica ? ' <span class="chip">entrou sozinha</span>' : ""} <button class="mini" data-troca="${t.id}">ver</button>${t.piora ? `<br>${esc(t.piora)}` : ""}</span></div>`; }).join("")}</details>`;

Object.assign(OPERACAO, {
  // Parsers: o que lê cada captura. O código aparece como está valendo agora.
  async parsers() {
    const [{scripts}, saude, locais, notas, mudancas, mapa] = await Promise.all([api("/v1/biblioteca"), api("/v1/operacao/saude-parsers"), api("/v1/biblioteca/locais"), api("/v1/qualidade/fontes"), api("/v1/trocas"), api("/v1/operacao/parsers")]);
    const sistema = Object.fromEntries(mapa.parsers.map((p) => [p.nome, mapa.sistemas.find((x) => x.sistema === p.sistema)?.nome || ""]));
    const faltam = mapa.sistemas.filter((x) => !x.tem_parser).map((x) => `${x.nome} (${x.tribunais})`);
    const sozinhos = Object.fromEntries(mudancas.automaticas.map((a) => [a.script, a]));
    const SITUACAO = {ignorado: (s) => `parado: a imagem já usa ${s.passa_a_valer}`, substitui: (s) => `em uso no lugar de ${s.passa_a_valer}`, so_local: () => "só existe aqui", defeito: (s) => `com defeito, fora de uso: ${s.passa_a_valer}`};
    const parados = locais.scripts.filter((s) => s.situacao === "ignorado");
    const uso = {}; for (const s of saude.itens) if (!uso[s.script] || s.script_versao > uso[s.script].script_versao) uso[s.script] = s;
    const soAqui = scripts.filter((s) => s.pacote === "pacote-local").map((s) => s.nome);
    if (painel !== "parsers") return; // já é outra aba
    op(`<p class="apagado">O que transforma cada captura em dado da ficha. Escolha um para ver o código. Mudança entra por proposta, com teste. Para ler no seu computador sem gravar aqui: <code>uv run .datalake/datalake.py parsers ler pasta/</code>, na pasta que você ligou (em Agentes de IA).</p>
      ${faltam.length ? `<p class="apagado">Sistemas sem parser, com os tribunais que usam: ${esc(faltam.join(", "))}.</p>` : ""}
      ${soAqui.length ? `<p class="aviso alerta">Só na produção, sem teste no repositório: ${esc(soAqui.join(", "))}.</p>` : ""}
      ${locais.scripts.length ? `<details ${locais.scripts.some((s) => ["ignorado", "defeito"].includes(s.situacao)) ? "open" : ""}><summary>Scripts locais (${locais.scripts.length})</summary>${locais.scripts.map((s) => `<div class="campo"><span><b>${esc(s.script)}</b>${s.versao ? ` v${s.versao}` : ""}</span><span>${esc(SITUACAO[s.situacao](s))}${s.disputa.length ? `; disputa o layout com ${esc(s.disputa.join(", "))}` : ""} ${eu.papel === "curador" ? `<button class="mini" data-arquivar="${esc(s.script)}">Arquivar</button>` : ""}</span></div>`).join("")}${eu.papel === "curador" && parados.length > 1 ? `<p><button class="mini" id="arquivarParados">Arquivar os ${parados.length} parados</button> <span class="apagado">a imagem já tem versão igual ou mais nova: nada muda na leitura</span></p>` : ""}</details>` : ""}
      ${trocasHtml(mudancas.trocas)}${notasHtml(notas)}
      <table><thead><tr><th>Parser</th><th>Sistema</th><th>Lê</th><th>24 h</th></tr></thead><tbody>${[...scripts].sort((a, b) => (!sistema[a.nome] - !sistema[b.nome]) || sistema[a.nome].localeCompare(sistema[b.nome]) || a.nome.localeCompare(b.nome)).map((s) => { const u = uso[s.nome]; return `<tr class="linha" data-parser="${esc(s.nome)}"><td><b>${esc(s.nome)}</b> v${s.versao}${soAqui.includes(s.nome) ? ' <span class="chip conflito">só na produção</span>' : ""}${sozinhos[s.nome] ? (sozinhos[s.nome].parada_em ? ' <span class="chip conflito">parou de aprovar sozinho</span>' : ' <span class="chip">aprova sozinho</span>') : ""}</td>
        <td>${esc(sistema[s.nome]) || '<span class="apagado">–</span>'}</td><td>${esc(s.tipo)} <span class="apagado">${esc((s.formatos || []).join(", "))}${s.motores.length ? " · " + esc(s.motores.join(", ")) : ""}</span></td><td>${u ? `${u.total} · <span class="chip ${u.falhas ? "conflito" : "confirmado"}">${u.sucesso_pct}%</span>` : '<span class="apagado">–</span>'}</td></tr>`; }).join("")}</tbody></table>`);
    $("painelOp").onclick = async (ev) => {
      const arq = ev.target.closest("[data-arquivar]");
      if (arq) {
        const s = locais.scripts.find((x) => x.script === arq.dataset.arquivar);
        if (!confirm(`Tirar ${s.script}${s.versao ? ` v${s.versao}` : ""} de uso?\n${s.situacao === "defeito" ? "Ele já não é usado: tem defeito." : s.passa_a_valer ? `Passa a valer ${s.passa_a_valer}.` : "Capturas que só ele lê viram pendência."}\nO arquivo fica guardado em arquivados.`)) return;
        erro(); try { await enviar(`/v1/biblioteca/locais/${encodeURIComponent(s.script)}/arquivar`, {aplicar: true}); await OPERACAO.parsers(); contadores(); } catch (e) { erro(e); }
        return;
      }
      if (ev.target.id === "arquivarParados") {
        if (!confirm(`Arquivar ${parados.map((s) => s.script).join(", ")}?\nNenhum está em uso. Os arquivos ficam guardados em arquivados.`)) return;
        ev.target.disabled = true; erro();
        try { for (const s of parados) await enviar(`/v1/biblioteca/locais/${encodeURIComponent(s.script)}/arquivar`, {aplicar: true}); } catch (e) { erro(e); }
        await OPERACAO.parsers(); contadores(); return;
      }
      const troca = ev.target.closest("[data-troca]");
      if (troca) { erro(); try { await verProposta(+troca.dataset.troca); } catch (e) { erro(e); } return; }
      const fonte = ev.target.closest("[data-fonte]");
      if (fonte) return det(notaDaFonteHtml(notas.itens.find((i) => i.fonte === fonte.dataset.fonte), notas.dias));
      const tr = ev.target.closest("[data-parser]"); if (!tr) return; erro();
      try {
        const s = await api("/v1/operacao/scripts/" + encodeURIComponent(tr.dataset.parser));
        const campos = Object.keys(s.schema.properties || {});
        det(`<div class="cartao"><h3 class="nome">${esc(s.nome)} v${s.versao}</h3>
            <div class="campo"><span>entrega</span><span>${campos.map((c) => `<span class="chip">${esc(c)}</span>`).join("")}</span></div>
            <div class="campo"><span>versões</span><span>${s.historico.map((v) => `v${v.versao} <span class="apagado">${data(v.registrado_em)}</span>`).join(" · ")}</span></div>
            <div class="filtros" style="margin-top:8px"><button id="cBaixar">Baixar ${esc(s.nome)}.py</button></div>
            <label class="opcao"><input type="checkbox" id="cSozinho" ${sozinhos[s.nome] && !sozinhos[s.nome].parada_em ? "checked" : ""} ${eu.papel === "curador" ? "" : "disabled"}> Aprovar sozinho o que é seguro</label>
            <p class="apagado">Vale só para a correção que lê mais sem tirar nem mudar nada do que a ficha já tem. O resto espera você. Se piorar nas primeiras capturas, volta ao anterior.${sozinhos[s.nome]?.parada_em ? ` <b>Parou em ${data(sozinhos[s.nome].parada_em)}: ${esc(sozinhos[s.nome].parada_por)}.</b> Marque para religar.` : ""}</p></div>${codigoHtml(s.codigo)}`);
        $("cBaixar").onclick = () => salvarArquivo(s.codigo, s.nome + ".py");
        $("cSozinho").onchange = async (e) => {
          const ligada = e.target.checked; erro();
          try { await enviar("/v1/trocas/automaticas/" + encodeURIComponent(s.nome), {ligada}, "PUT"); await OPERACAO.parsers(); document.querySelector(`#painelOp [data-parser="${CSS.escape(s.nome)}"]`)?.click(); } catch (x) { e.target.checked = !ligada; erro(x); }
        };
      } catch (e) { erro(e); }
    };
  },

  async propostas() {
    op(`<div class="filtros"><select id="estadoProposta"><option value="avaliada">aguardando decisão</option><option value="aprovada">aprovadas</option><option value="recusada">recusadas</option><option value="">todas</option></select></div><div id="listaPropostas"></div>`);
    const desenharLista = async () => {
      const { propostas } = await api("/v1/propostas?" + new URLSearchParams($("estadoProposta").value ? {estado: $("estadoProposta").value} : {}));
      $("listaPropostas").innerHTML = propostas.length ? `<table><thead><tr><th>#</th><th>Script</th><th>Autor</th><th>Estado</th><th>Criada</th></tr></thead><tbody>${propostas.map((p) => `
        <tr class="linha" data-proposta="${p.id}"><td>${p.id}</td><td>${esc(p.nome)}@${p.versao} <span class="apagado">${esc(p.tipo)}</span></td><td>${esc(p.autor)}</td>
        <td><span class="chip ${p.aprovavel ? "confirmado" : "conflito"}">${esc(p.estado)}${p.estado === "avaliada" ? (p.aprovavel ? " · aprovável" : p.so_perda ? " · tira dado" : " · bloqueada") : ""}</span></td><td class="apagado">${data(p.criado_em)}</td></tr>`).join("")}</tbody></table>`
        : `<p class="apagado">Nenhuma proposta neste estado.</p>`;
    };
    $("estadoProposta").onchange = () => desenharLista().catch(erro);
    $("listaPropostas").onclick = (ev) => { const tr = ev.target.closest("[data-proposta]"); if (tr) verProposta(+tr.dataset.proposta).catch(erro); };
    await desenharLista();
  },

  // Coletores (D-121): scripts que rodam fora daqui. O serviço guarda, mostra e entrega.
  async coletores(aberto) {
    const curador = eu.papel === "curador";
    const {coletores} = await api("/v1/coletores");
    if (painel !== "coletores") return; // já é outra aba
    op(`<p class="apagado">Scripts que buscam dados e rodam na sua máquina, com o seu .env. Seu agente pede pela ferramenta <code>coletores</code>. O serviço não os executa.
        Para rodar e entregar tudo o que falta: <code>uv run .datalake/datalake.py capturar</code>, na pasta que você ligou (em Agentes de IA).
        Para um job que consulta as fontes escolhidas: <a href="https://github.com/nailtongomes/mcp-datalake-processos/tree/main/examples/coleta" target="_blank" rel="noopener">exemplo de coleta</a>. Só a equipe vê estes scripts.</p>
      <div class="filtros"><button class="primario" id="colNovo">Novo coletor</button></div>
      ${coletores.map((c) => `<div class="grupo" data-coletor="${esc(c.nome)}" style="cursor:pointer"><b>${esc(c.nome)}</b> v${c.versao} <span class="chip">${c.acesso === "publica" ? "API pública" : "API privada"}</span>${c.origem === "padrao" ? ' <span class="chip">padrão</span>' : ""}${c.rascunho ? ` <span class="chip conflito">rascunho v${c.rascunho}</span>` : ""}
        <div class="apagado">${esc(c.descricao)}</div>${c.saude ? `<div>${saudeHtml(c.saude)}</div>` : ""}</div>`).join("")}`);
    const BUSCAS = {oab: "OAB", cpf: "CPF da parte", cnpj: "CNPJ", nome: "nome da parte", cpf_representante: "CPF do representante", nome_representante: "nome do representante"};
    // ``c``: ponto de partida. Sem ``c.nome`` é um coletor novo (em branco ou cópia de um padrão).
    const editar = (c) => {
      det(`<div class="cartao"><h3${c?.nome ? ' class="nome"' : ""}>${c?.nome ? `Nova versão de ${esc(c.nome)}` : "Novo coletor"}</h3>
        <div class="filtros"><input type="file" id="colArquivo" aria-label="arquivo do script"><span class="apagado">ou cole o código abaixo</span></div>
        <label>Nome<br><input id="colNome" size="30" value="${esc(c?.nome || "")}" ${c?.nome ? "readonly" : ""} placeholder="minha_api"></label>
        <label style="display:block;margin-top:8px">O que busca e de onde<br><input id="colDescricao" style="width:100%" value="${esc(c?.descricao || "")}"></label>
        <div class="filtros" style="margin-top:8px"><select id="colAcesso"><option value="publica">API pública</option><option value="privada" ${c?.acesso === "privada" ? "selected" : ""}>API privada (credencial no .env)</option></select>
          <input id="colFonte" placeholder="fonte (ex.: datajud)" value="${esc(c?.fonte || "")}"></div>
        <label>Como rodar<br><input id="colUso" style="width:100%" value="${esc(c?.uso || "")}" placeholder="uv run minha_api.py NUMERO"></label>
        <details style="margin-top:8px" ${c?.pecas?.length || c?.buscas ? "open" : ""}><summary>Atender pedidos de captura e vigias</summary>
          <label style="display:block;margin-top:8px">Peças que ele traz<br><input id="colPecas" style="width:100%" value="${esc((c?.pecas || []).join(", "))}" placeholder="capa, movimentos, publicacoes, documentos, peticao_inicial"></label>
          <label style="display:block;margin-top:8px">Comando para um pedido<br><input id="colComando" style="width:100%" value="${esc(c?.comando || "")}" placeholder="uv run minha_api.py {numero} --pecas {pecas}"></label>
          <label style="display:block;margin-top:8px">Só destes sistemas (vazio: qualquer um)<br><input id="colSistemas" style="width:100%" value="${esc((c?.sistemas || []).join(", "))}" placeholder="tjrn-1g-pje"></label>
          <fieldset style="margin-top:8px"><legend>Comando para uma vigia (vazio: não busca assim)</legend>${Object.entries(BUSCAS).map(([b, nome]) => `<label style="display:block;margin-top:4px">${nome}<br><input data-busca="${b}" style="width:100%" value="${esc(c?.buscas?.[b] || "")}" placeholder="uv run minha_api.py --${b.replace("_", "-")} {valor} --desde {desde}"></label>`).join("")}</fieldset></details>
        <label style="display:block;margin-top:8px">Código<br><textarea id="colCodigo" class="sql" spellcheck="false" style="min-height:320px">${esc(c?.codigo || "")}</textarea></label>
        <p class="apagado">Senha, token e chave ficam no .env da sua máquina. Código com segredo escrito é recusado.</p>
        <button class="primario" id="colSalvar">Salvar${curador ? "" : " rascunho"}</button></div>`);
      let arquivo = c?.arquivo || null;
      const lista = (id) => $(id).value.split(",").map((x) => x.trim()).filter(Boolean);
      $("colArquivo").onchange = async (ev) => { const f = ev.target.files[0]; if (!f) return; arquivo = f.name; $("colCodigo").value = await f.text(); if (!$("colNome").value) $("colNome").value = f.name.replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9_-]+/g, "_"); };
      $("colSalvar").onclick = async () => {
        erro(); $("colSalvar").disabled = true;
        const nome = $("colNome").value.trim();
        try {
          await enviar("/v1/coletores/" + encodeURIComponent(nome), {codigo: $("colCodigo").value, descricao: $("colDescricao").value.trim(), acesso: $("colAcesso").value, fonte: $("colFonte").value.trim() || null, uso: $("colUso").value.trim(), arquivo, versao_base: c?.versao_base ?? null,
            pecas: lista("colPecas"), sistemas: lista("colSistemas"), comando: $("colComando").value.trim(),
            buscas: Object.fromEntries([...$("detalhe").querySelectorAll("[data-busca]")].map((i) => [i.dataset.busca, i.value.trim()]).filter(([, v]) => v))}, "PUT");
          await OPERACAO.coletores(nome);
        } catch (e) { erro(e); $("erro").scrollIntoView({block: "nearest"}); $("colSalvar").disabled = false; }
      };
    };
    const ver = async (nome, versao) => {
      const c = await api(`/v1/coletores/${encodeURIComponent(nome)}${versao ? "?versao=" + versao : ""}`);
      const rascunho = c.situacao === "rascunho";
      const t = c.teste;
      det(`<div class="cartao"><h3 class="nome">${esc(c.nome)} v${c.versao}${rascunho ? ' <span class="chip conflito">rascunho</span>' : c.versao !== c.versao_em_uso ? ` <span class="chip">em uso: v${c.versao_em_uso}</span>` : ""}</h3>
          <p>${esc(c.descricao)}</p>
          ${c.uso ? `<div class="campo"><span>como rodar</span><code>${esc(c.uso)}</code></div>` : ""}
          ${c.pecas.length ? `<div class="campo"><span>atende pedidos de</span><span>${c.pecas.map((p) => `<span class="chip">${esc(p)}</span>`).join("")} ${c.sistemas.length ? `<span class="apagado">só em ${esc(c.sistemas.join(", "))}</span>` : ""}<br><code>${esc(c.comando)}</code></span></div>` : ""}
          ${Object.keys(c.buscas || {}).length ? `<div class="campo"><span>atende vigias por</span><span>${Object.entries(c.buscas).map(([por, cmd]) => `<span class="chip">${esc(BUSCAS[por] || por)}</span> <code>${esc(cmd)}</code>`).join("<br>")}</span></div>` : ""}
          <div class="campo"><span>lê do .env</span><span>${c.variaveis.map((v) => `<span class="chip">${esc(v)}</span>`).join("") || "nada"}</span></div>
          ${t ? `<div class="campo"><span>amostra testada</span><span><span class="chip ${t.entendidas === t.total ? "confirmado" : "conflito"}">${t.entendidas} de ${t.total} entendida(s)</span> <span class="apagado">${esc([...t.parsers, ...t.motivos.map((m) => m === "sem_script" ? "nenhum parser lê este formato" : m.replaceAll("_", " "))].join(", "))}</span></span></div>` : ""}
          ${c.roteiros.length ? `<div class="campo"><span>roteiros</span><span>${c.roteiros.map((r) => `<b>${esc(r.nome)}</b> <span class="apagado">${esc(r.titulo)}</span>`).join("<br>")}</span></div>` : ""}
          <div class="campo"><span>saúde</span><span>${saudeHtml(c.saude)}</span></div>
          ${c.versoes.length ? `<div class="campo"><span>versões</span><span>${versoesHtml(c, curador, true)}</span></div>` : ""}
          <div class="filtros" style="margin-top:8px">${rascunho && curador ? '<button class="primario" id="vAprovar">Aprovar esta versão</button><button id="vRecusar">Recusar</button>' : ""}
            <button id="colEditar">${c.origem === "padrao" ? "Copiar e adaptar" : "Nova versão"}</button><button id="colBaixar">Baixar</button>
            ${c.origem === "seu" && curador ? '<button id="vArquivar">Arquivar</button>' : ""}</div></div><div id="mudancas"></div>${codigoHtml(c.codigo)}`);
      $("colEditar").onclick = () => editar(c.origem === "padrao" ? {...c, nome: "", arquivo: null, uso: ""} : {...c, versao_base: c.versao});
      $("colBaixar").onclick = () => salvarArquivo(c.codigo, c.arquivo);
      ligarVersoes("/v1/coletores", c, ver, (n) => OPERACAO.coletores(n));
      // Quem vai aprovar vê primeiro o que mudou.
      if (rascunho && c.versao_em_uso) $("mudancas").innerHTML = ladoHtml(await api(`/v1/coletores/${encodeURIComponent(nome)}/diferencas?versao=${c.versao}`));
    };
    $("colNovo").onclick = () => editar(null);
    $("painelOp").onclick = (ev) => { const g = ev.target.closest("[data-coletor]"); if (g) { erro(); const c = coletores.find((x) => x.nome === g.dataset.coletor); ver(c.nome, c.situacao === "rascunho" ? c.versao : null).catch(erro); } };
    const mostrar = coletores.find((c) => c.nome === aberto);
    if (mostrar) await ver(mostrar.nome, mostrar.rascunho || null);
  },

  // Roteiros (D-127): como usar os coletores na prática.
  async roteiros(aberto) {
    const curador = eu.papel === "curador";
    const {roteiros} = await api("/v1/roteiros");
    if (painel !== "roteiros") return; // já é outra aba
    op(`<p class="apagado">O que se aprendeu usando os coletores: comandos, células de Jupyter, filtros e cuidados de cada fonte. Vai junto quando seu agente pede o coletor.</p>
      <div class="filtros"><button class="primario" id="rotNovo">Novo roteiro</button></div>
      ${roteiros.map((r) => `<div class="grupo" data-roteiro="${esc(r.nome)}" style="cursor:pointer"><b>${esc(r.nome)}</b> v${r.versao}${r.rascunho ? ` <span class="chip conflito">rascunho v${r.rascunho}</span>` : ""}
        <div class="apagado">${esc(r.titulo)}</div><div>${r.coletores.map((c) => `<span class="chip">${esc(c)}</span>`).join("")}</div></div>`).join("") || '<p class="apagado">Nenhum ainda.</p>'}`);
    const editar = (r) => {
      det(`<div class="cartao"><h3${r ? ' class="nome"' : ""}>${r ? `Nova versão de ${esc(r.nome)}` : "Novo roteiro"}</h3>
        <label>Nome<br><input id="rotNome" size="30" value="${esc(r?.nome || "")}" ${r ? "readonly" : ""} placeholder="djen_monitorar"></label>
        <label style="display:block;margin-top:8px">Título<br><input id="rotTitulo" style="width:100%" value="${esc(r?.titulo || "")}"></label>
        <label style="display:block;margin-top:8px">Serve a estes coletores<br><input id="rotColetores" style="width:100%" value="${esc((r?.coletores || []).join(", "))}" placeholder="djen, datajud"></label>
        <label style="display:block;margin-top:8px">Fonte<br><input id="rotFonte" value="${esc(r?.fonte || "")}" placeholder="djen"></label>
        <label style="display:block;margin-top:8px">Texto (Markdown)<br><textarea id="rotTexto" class="sql" spellcheck="false" style="min-height:360px">${esc(r?.texto || "")}</textarea></label>
        <p class="apagado">Senha, token e chave não entram: diga só o nome da variável do .env.</p>
        <button class="primario" id="rotSalvar">Salvar${curador ? "" : " rascunho"}</button></div>`);
      $("rotSalvar").onclick = async () => {
        erro(); $("rotSalvar").disabled = true; const nome = $("rotNome").value.trim();
        try {
          await enviar("/v1/roteiros/" + encodeURIComponent(nome), {titulo: $("rotTitulo").value.trim(), texto: $("rotTexto").value, coletores: $("rotColetores").value.split(",").map((x) => x.trim()).filter(Boolean), fonte: $("rotFonte").value.trim() || null, versao_base: r?.versao ?? null}, "PUT");
          await OPERACAO.roteiros(nome); contadores();
        } catch (e) { erro(e); $("erro").scrollIntoView({block: "nearest"}); $("rotSalvar").disabled = false; }
      };
    };
    const ver = async (nome, versao) => {
      const r = await api(`/v1/roteiros/${encodeURIComponent(nome)}${versao ? "?versao=" + versao : ""}`);
      const rascunho = r.situacao === "rascunho";
      det(`<div class="cartao"><h3>${esc(r.titulo)}${rascunho ? ' <span class="chip conflito">rascunho</span>' : ""}</h3>
          <div class="campo"><span>coletores</span><span>${r.coletores.map((c) => `<span class="chip">${esc(c)}</span>`).join("") || "nenhum"}</span></div>
          <div class="campo"><span>versões</span><span>${versoesHtml(r, curador, false)}</span></div>
          <div class="filtros" style="margin-top:8px">${rascunho && curador ? '<button class="primario" id="vAprovar">Aprovar esta versão</button><button id="vRecusar">Recusar</button>' : ""}<button id="rotEditar">Nova versão</button>${curador ? '<button id="vArquivar">Arquivar</button>' : ""}</div></div>
          <div id="mudancas"></div><pre class="texto" style="white-space:pre-wrap">${esc(r.texto)}</pre>`);
      $("rotEditar").onclick = () => editar(r);
      ligarVersoes("/v1/roteiros", r, ver, (n) => OPERACAO.roteiros(n));
      if (rascunho && r.versao_em_uso) $("mudancas").innerHTML = ladoHtml(await api(`/v1/roteiros/${encodeURIComponent(nome)}/diferencas?versao=${r.versao}`));
    };
    $("rotNovo").onclick = () => editar(null);
    $("painelOp").onclick = (ev) => { const g = ev.target.closest("[data-roteiro]"); if (g) { erro(); const r = roteiros.find((x) => x.nome === g.dataset.roteiro); ver(r.nome, r.situacao === "rascunho" ? r.versao : null).catch(erro); } };
    const mostrar = roteiros.find((r) => r.nome === aberto);
    if (mostrar) await ver(mostrar.nome, mostrar.rascunho || null);
  },

  // Regras de indicador (D-125): o que o texto precisa dizer para virar desfecho, liminar...
  async regras(aberto) {
    const curador = eu.papel === "curador";
    const [{indicadores}, {sugestoes}] = await Promise.all([api("/v1/indicadores/regras"), api("/v1/indicadores/sugestoes")]);
    const daIa = (s, n) => `<div class="cartao"><h3>${esc(s.indicador)}: ${esc(s.valor === true ? "sim" : s.valor)} <span class="chip">${s.processos} processos</span></h3>
        <p>A IA leu isto do mesmo jeito em vários processos. ${s.regra ? `A regra abaixo acerta ${s.teste.acertou} de ${s.teste.total} e dispensa a IA nos próximos.` : esc(s.por_que) + "."}</p>
        ${s.regra ? `<p><code style="overflow-wrap:anywhere">${esc(s.regra.padrao)}</code></p>` : ""}
        <details><summary>O que a IA citou</summary>${s.casos.map((c) => `<div class="campo"><span class="apagado">${esc(c.entidade)}</span><span>${esc(c.trecho)}</span></div>`).join("")}</details>
        ${s.regra ? `<div class="filtros"><button class="primario" data-da-ia="${n}">Medir na base e propor</button></div>` : ""}</div>`;
    if (painel !== "regras") return; // já é outra aba
    op(`<p class="apagado">O que o serviço procura nos textos para dizer desfecho, liminar, acordo. Seu agente testa e propõe pela ferramenta <code>propor_regra_de_indicador</code>; você decide aqui.</p>
      <div class="filtros"><button id="semRegra">Ver andamentos sem regra</button></div>
      ${sugestoes.map(daIa).join("")}
      <table><thead><tr><th>Indicador</th><th>Regras</th><th>Em uso</th></tr></thead><tbody>${indicadores.map((i) => `<tr class="linha" data-indicador="${esc(i.indicador)}"><td><b>${esc(i.indicador)}</b>${i.rascunhos.length ? ` <span class="chip conflito">${i.rascunhos.length} proposta(s)</span>` : ""}${i.avisos.length ? ' <span class="chip conflito">conferir</span>' : ""}</td><td>${i.regras}</td><td>${i.origem === "producao" ? `<span class="chip">produção v${i.versao}</span>` : "pacote"}</td></tr>`).join("")}</tbody></table>`);
    const regrasHtml = (d) => d ? `<div class="rola"><table><thead><tr><th>Valor</th><th>Procura</th><th>Onde</th></tr></thead><tbody>${d.regras.map((r) => `<tr><td>${esc(r.valor ?? "sim")}</td><td><code style="overflow-wrap:anywhere">${esc(r.padrao)}</code>${r.ignorar ? `<div class="apagado">menos: <code style="overflow-wrap:anywhere">${esc(r.ignorar)}</code></div>` : ""}</td><td>${esc((r.em || ["todas"]).join(", "))}${r.trecho ? `<div class="apagado">${esc(r.trecho)}</div>` : ""}</td></tr>`).join("")}</tbody></table></div>` : "";
    const achado = (a) => a ? `<b>${esc(a.valor === true ? "sim" : a.valor)}</b> <span class="apagado">${esc(a.evidencia)}</span>` : '<span class="apagado">nada</span>';
    const nosCasos = (c) => c ? `<p>Nos processos que a IA já leu: acerta <b>${c.acertou}</b> de <b>${c.total}</b>.</p>${c.erros.map((e) => `<div class="campo"><span class="apagado">${esc(e.entidade)}</span><span>a IA leu <b>${esc(e.a_ia_leu)}</b>, a regra diria <b>${esc(e.a_regra_diria ?? "nada")}</b><br><span class="apagado">${esc(e.trecho)}</span></span></div>`).join("")}` : "";
    const medida = (a) => a?.fichas == null ? "" : `${nosCasos(a.casos)}<p>Em ${fmt(a.fichas)}${a.na_base ? ` de ${fmt(a.na_base)}` : ""} ficha(s): ganham <b>${a.ganham}</b>, perdem <b>${a.perdem}</b>, mudam <b>${a.mudam}</b>.</p>${Object.entries(a.exemplos || {}).map(([g, itens]) => itens.map((i) => `<div class="campo"><span>${esc(g)}<br><span class="apagado">${esc(i.entidade)}</span></span><span>${achado(i.antes)}<br>→ ${achado(i.depois)}</span></div>`).join("")).join("")}`;
    const ver = async (nome) => {
      const d = await api("/v1/indicadores/regras/" + encodeURIComponent(nome));
      const estado = {ativa: ["confirmado", "em uso"], rascunho: ["conflito", "esperando decisão"], substituida: ["", "já usada"], recusada: ["", "recusada"]};
      det(`<div class="cartao"><h3>${esc(nome)}</h3>${d.avisos.map((a) => `<p class="aviso alerta">${esc(a)}</p>`).join("")}
          <p>${!d.em_uso ? "Indicador novo: ainda não procura nada." : `Em uso: ${d.origem === "producao" ? `regra de produção, v${d.versao}` : "a que veio no pacote"}.`}</p>${regrasHtml(d.em_uso)}
          ${d.origem === "producao" && curador ? '<div class="filtros"><button id="regPacote">Voltar à do pacote</button></div>' : ""}</div>
        ${d.versoes.map((v) => `<div class="cartao"><h3>V${v.versao} <span class="chip ${estado[v.estado][0]}">${estado[v.estado][1]}</span></h3><p>${esc(v.motivo)} <span class="apagado">${data(v.criado_em)}</span></p>${v.estado === "rascunho" && v.avaliacao?.esteira ? `<p class="aviso">${esc(prazoDaEsteira(v.avaliacao.esteira))}</p>` : ""}${v.decidido_por === "esteira do fiscal" ? '<p class="apagado">Entrou sozinha: três dias sem recusa. Para desfazer, volte à versão anterior ou à do pacote.</p>' : ""}${v.estado === "rascunho" ? medida(v.avaliacao) : ""}
          <details ${v.estado === "rascunho" ? "open" : ""}><summary>Regras</summary>${regrasHtml(v.definicao)}</details>
          ${curador && v.estado === "rascunho" ? `<div class="filtros"><button class="primario" data-decidir="aprovar" data-codigo="${v.id}">Aprovar</button><button data-decidir="recusar" data-codigo="${v.id}">Recusar</button></div>` : ""}${curador && v.estado === "substituida" ? `<div class="filtros"><button data-decidir="aprovar" data-codigo="${v.id}">Voltar a esta</button></div>` : ""}</div>`).join("")}`);
      const depois = async (r) => { await OPERACAO.regras(nome); contadores(); if ("fichas_refeitas" in r) $("detalhe").insertAdjacentHTML("afterbegin", `<p class="aviso">${r.fichas_refeitas == null ? "As fichas ainda estão sendo refeitas." : `${r.fichas_refeitas} ficha(s) refeita(s).`}</p>`); };
      if ($("regPacote")) $("regPacote").onclick = async () => { if (!confirm(`Voltar ${nome} às regras do pacote?`)) return; erro(); try { await depois(await enviar(`/v1/indicadores/regras/${encodeURIComponent(nome)}/voltar-ao-pacote`)); } catch (e) { erro(e); } };
      $("detalhe").onclick = async (ev) => { const b = ev.target.closest("[data-decidir]"); if (!b) return; erro(); b.disabled = true; try { await depois(await enviar(`/v1/indicadores/propostas/${b.dataset.codigo}/decidir`, {acao: b.dataset.decidir})); } catch (e) { erro(e); b.disabled = false; } };
    };
    $("semRegra").onclick = async (ev) => {
      const b = ev.target; erro(); b.disabled = true; b.textContent = "Lendo a base…";
      try {
        const s = await api("/v1/indicadores/sem-regra?limite=100");
        det(`<div class="cartao"><h3>Andamentos sem regra</h3><p>De ${fmt(s.andamentos)} andamentos em ${fmt(s.fichas)} de ${fmt(s.na_base)} ficha(s), <b>${fmt(s.sem_regra)}</b> nenhuma regra entende. Boa parte é rotina e pode ficar assim; o que muda o rumo do processo vale uma regra.</p>
          <div class="rola"><table><thead><tr><th style="white-space:nowrap">Processos</th><th>Andamento</th></tr></thead><tbody>${s.itens.map((i) => `<tr><td>${fmt(i.processos)}</td><td>${esc(i.exemplo)}</td></tr>`).join("")}</tbody></table></div></div>`);
      } catch (e) { erro(e); }
      b.disabled = false; b.textContent = "Ver andamentos sem regra";
    };
    $("painelOp").onclick = async (ev) => {
      const b = ev.target.closest("[data-da-ia]");
      if (b) {
        const s = sugestoes[Number(b.dataset.daIa)];
        erro(); b.disabled = true; b.textContent = "Medindo…";
        try { await enviar(`/v1/indicadores/regras/${encodeURIComponent(s.indicador)}`, {da_ia: true}); contadores(); return await OPERACAO.regras(s.indicador); }
        catch (e) { erro(e); b.disabled = false; b.textContent = "Medir na base e propor"; return; }
      }
      const g = ev.target.closest("[data-indicador]"); if (g) { erro(); ver(g.dataset.indicador).catch(erro); }
    };
    const alvo = aberto || indicadores.find((i) => i.rascunhos.length)?.indicador;
    if (alvo) await ver(alvo);
  },

  // Amostras (D-120): o link do dia, para o ambiente de desenvolvimento.
  async amostras() {
    op(`<div class="cartao"><h3>Link do dia</h3>
        <p>Os problemas anotados e processos reais, um de cada formato, com os parsers que valem aqui. Cole a mensagem no chat do agente que vai programar: ele lê os problemas, baixa, reproduz e compara sem tocar na produção.</p>
        <p class="aviso alerta">Vai sem máscara: quem tiver o link baixa os dados até ele vencer.</p>
        <div class="filtros"><select id="amHoras" aria-label="validade"><option value="8">8 horas</option><option value="24" selected>24 horas</option><option value="72">3 dias</option></select><button class="primario" id="amGerar">Gerar link</button></div>
        <div id="segredo"></div></div>
      <div class="cartao"><h3>Links valendo</h3><div id="amLinks"></div></div>`);
    det("");
    const reler = async () => {
      const {links} = await api("/v1/amostras/links");
      $("amLinks").innerHTML = links.map((l) => `<div class="campo"><span>nº ${l.id}</span><span>vence ${data(l.expira)} · ${l.usos ? `baixado ${l.usos} vez(es), a última ${data(l.ultimo_uso)}` : "ainda não usado"} <button class="mini" data-revogar="${l.id}">Cancelar</button></span></div>`).join("") || '<p class="apagado">Nenhum.</p>';
    };
    $("amGerar").onclick = async () => {
      erro();
      try {
        const l = await enviar("/v1/amostras/links", {horas: +$("amHoras").value});
        await reler();
        $("segredo").innerHTML = `<textarea id="amTexto" readonly rows="6">${mensagemDoLink(l)}</textarea><button id="amCopiar">Copiar mensagem</button>`;
        $("amCopiar").onclick = () => copiarDe($("amCopiar"), $("amTexto"));
      } catch (e) { erro(e); }
    };
    $("amLinks").onclick = async (ev) => { const b = ev.target.closest("[data-revogar]"); if (!b) return; try { await enviar(`/v1/amostras/links/${b.dataset.revogar}/revogar`); $("segredo").replaceChildren(); await reler(); } catch (e) { erro(e); } };
    await reler();
  },
});
