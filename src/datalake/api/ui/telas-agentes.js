// Acessos dos agentes de IA da equipe (D-176): o que cada um pode, onde, quanto por dia e o que fez.
const PODE = {
  operar: ["Cuidar do dia a dia", "consulta tudo, organiza, pede captura e anota problemas; decidir continua com você"],
  capturar: ["Atender pedidos", "pega pedidos de captura, entrega ou devolve com o motivo"],
  enviar: ["Enviar meus dados", "manda arquivos, planilhas e dados de uma pasta sua, mostra como ficariam e desfaz o que mandou"],
  propor: ["Consertar parsers", "testa e envia propostas; quem aprova é você"],
  fiscalizar: ["Conferir a qualidade", "compara fichas com o original, mede o defeito na base e propõe a correção"],
  saude: ["Cuidar do serviço", "vê rapidez, disco, cópias e erros, sem ver processo nenhum, e pede cópia do banco"],
  ler: ["Ler os textos", "vê todos os processos e responde o que o texto diz"],
};
const GASTO = {solicitados: "capturas pedidas", pedidos: "pedidos", avulsas: "capturas avulsas", propostas: "scripts enviados", leituras: "leituras", conferidos: "conferidos"};
const marcarPode = (nome, marcadas) => Object.entries(PODE).map(([k, [rotulo, dica]]) =>
  `<label class="opcao"><input type="checkbox" name="${nome}" value="${k}" ${marcadas.includes(k) ? "checked" : ""}> ${rotulo} <span class="apagado">${dica}</span></label>`).join("");
const lerPode = (nome) => [...document.querySelectorAll(`input[name="${nome}"]:checked`)].map((c) => c.value);
const lerFontes = (id) => $(id).value.split(/[\s,;]+/).filter(Boolean);

// O que o fiscal rendeu, em um número, e o que está para entrar sozinho (D-326, D-327).
const quadroDoFiscal = ({parada, esperando, semana: s, mes: m}) => {
  const vistos = Object.values(s.conferidos).reduce((t, g) => t + g.vistos, 0), sorteio = s.conferidos.sorteado;
  return `<div class="cartao"><h3>Fiscal de qualidade</h3>
    <p><b style="font-size:1.6em">${fmt(s.corrigidos_sem_voce)}</b> processo(s) corrigido(s) sem você nos últimos 7 dias <span class="apagado">(${fmt(m.corrigidos_sem_voce)} em 30) e ${fmt(s.corrigidos_com_o_seu_sim)} com o seu sim.</span></p>
    <p>${fmt(s.achados)} defeito(s) apontado(s); ${s.nao_procedem ? `<b>${fmt(s.nao_procedem)}</b> não procediam` : "nenhum marcado como “não procede”"}. ${fmt(vistos)} processo(s) conferido(s)${sorteio ? `; dos ${fmt(sorteio.vistos)} sorteados, ${fmt(sorteio.com_defeito)} com defeito` : ""}.</p>
    ${parada ? `<p class="aviso alerta">A esteira está parada: ${esc(parada.por)}. ${fmt(esperando.length)} correção(ões) esperam.</p>` : ""}
    ${esperando.length ? naEsteira(esperando) : '<p class="apagado">Nenhuma correção com prazo correndo.</p>'}
    <div class="alt"><button class="mini" data-esteira="${parada ? "ligar" : "parar"}">${parada ? "religar a esteira" : "parar a esteira"}</button> <span class="apagado">A correção que só acrescenta entra sozinha em 3 dias. A que muda um valor espera você.</span></div></div>`;
};
// O caderno do assento (D-325): ler, corrigir e voltar a uma versão.
async function verCaderno(id, nome) {
  const mostrar = ({versoes: v}) => {
    det(`<div class="cartao"><h3>Caderno de ${esc(nome)}</h3><p class="apagado">O que ele já olhou e o que vai olhar. Ele lê no começo e reescreve no fim do dia. É do assento: trocar de IA não o perde.</p>
      <textarea id="cadTexto" rows="16" maxlength="4000" aria-label="caderno">${esc(v[0]?.texto || "")}</textarea>
      <p><button class="primario" id="cadSalvar">Salvar</button></p></div>
      ${v.length > 1 ? `<div class="cartao"><h3>Versões anteriores</h3>${v.slice(1).map((x, n) => `<details><summary>${data(x.quando)} <span class="apagado">${esc(x.quem)}</span></summary><p style="white-space:pre-wrap">${esc(x.texto)}</p><button class="mini" data-versao="${n + 1}">voltar a esta</button></details>`).join("")}</div>` : ""}`);
    const gravar = async (texto) => { erro(); try { mostrar(await enviar(`/v1/compartilhamentos/${id}/caderno`, {texto}, "PUT")); } catch (e) { erro(e); } };
    $("cadSalvar").onclick = () => gravar($("cadTexto").value);
    $("detalhe").querySelectorAll("[data-versao]").forEach((b) => { b.onclick = () => gravar(v[+b.dataset.versao].texto); });
  };
  mostrar(await api(`/v1/compartilhamentos/${id}/caderno`));
}

Object.assign(OPERACAO, {
  async agentes() {
    const [{agentes, esteira}, {envios}] = await Promise.all([api("/v1/compartilhamentos"), api("/v1/envios?limite=20")]);
    const feito = (a) => {
      const {pedidos: p, capturas: c, propostas: s} = a.em_30_dias;
      return [p.pegos ? `${p.entregues} de ${p.pegos} pedidos entregues${p.sem_resposta ? `, ${p.sem_resposta} sem resposta` : ""}` : "",
        c.total ? `${c.total} capturas${c.nao_entendidas ? `, ${c.nao_entendidas} que nenhum parser entendeu` : ""}` : "",
        s.enviadas ? `${s.enviadas} propostas: ${s.aprovadas} aprovadas, ${s.recusadas} recusadas` : ""].filter(Boolean);
    };
    const hoje = (a) => {
      const total = Object.values(a.hoje).reduce((t, n) => t + n, 0);
      return `${total}${a.por_dia ? ` de ${a.por_dia}` : ""} hoje${total ? ` (${Object.entries(a.hoje).map(([k, n]) => `${n} ${GASTO[k] || k}`).join(", ")})` : ""}`;
    };
    if (painel !== "agentes") return; // já é outra aba
    op(`<p class="apagado">Um acesso por agente. Ele só alcança o que você marcar, e aqui aparece o que entregou.</p>
      ${agentes.some((a) => a.permissoes.includes("fiscalizar")) || esteira.esperando.length ? quadroDoFiscal(esteira) : ""}
      ${agentes.map((a) => `<div class="grupo"><div><b>${esc(a.agente)}</b> ${a.permissoes.map((p) => `<span class="chip">${esc(PODE[p][0])}</span>`).join(" ")} ${a.vencido ? '<span class="chip conflito">vencido</span>' : ""}</div>
        <div class="apagado">${a.fontes.length ? `só em ${esc(a.fontes.join(", "))}` : "todas as fontes"} · ${esc(hoje(a))} · ${a.usos} chamadas em 30 dias · vale até ${new Date(a.expira * 1000).toLocaleDateString("pt-BR")}</div>${marcaDoAcesso(a)}
        ${feito(a).map((t) => `<div>${esc(t)}</div>`).join("") || '<div class="apagado">Nada feito nos últimos 30 dias.</div>'}
        ${a.aplicativos.map((c) => `<div>${esc(c.aplicativo)} <span class="apagado">${esc(c.destino)}</span> <button class="mini" data-desligar="${c.id}" data-nome="${esc(c.aplicativo)}">desligar</button></div>`).join("")}
        <div class="alt">${a.permissoes.includes("fiscalizar") ? `<button class="mini" data-caderno="${a.id}" data-nome="${esc(a.agente)}">caderno</button> ` : ""}<button class="mini" data-mudar="${a.id}">mudar</button> <button class="mini" data-renovar="${a.id}">renovar</button> <button class="mini" data-revogar="${a.id}" data-nome="${esc(a.agente)}">revogar</button></div></div>`).join("") || '<p class="apagado">Nenhum agente ainda: crie o primeiro acesso ao lado.</p>'}
      ${envios.length ? `<h3>Remessas</h3><p class="apagado">O que chegou junto de uma pasta. Desfazer tira da base só o que ela trouxe.</p>` : ""}
      ${envios.map((e) => `<div class="grupo"><div><b>${esc(e.nome)}</b> <span class="apagado">${esc(e.autor)} · ${data(e.criado_em)} · ${esc(e.codigo)}</span> ${e.desfeito_em ? '<span class="chip">desfeita</span>' : ""}</div>
        <div>${e.contagem.capturas} captura(s) de ${e.contagem.processos} processo(s): ${e.contagem.na_ficha} na ficha${e.contagem.pendentes ? `, ${e.contagem.pendentes} pendente(s)` : ""}${e.contagem.lendo ? `, ${e.contagem.lendo} sendo lida(s)` : ""}</div>
        ${e.contagem.capturas ? `<div class="alt"><button class="mini" data-desfazer="${esc(e.codigo)}">desfazer</button></div>` : ""}</div>`).join("")}`);
    $("painelOp").insertAdjacentHTML("beforeend", `<details style="margin-top:12px"><summary>Endereços para ligar um agente ou um robô</summary>
        <p class="apagado">O endereço escolhe a tarefa: o agente recebe só as ferramentas dela e gasta menos contexto. O token é o do acesso criado aqui.</p>
        <table><tbody>${[["Consultar e pedir", "/mcp?perfil=consulta"], ["Curadoria do dia (é o que vem sem perfil)", "/mcp"], ["Corrigir parsers", "/mcp?perfil=parsers"], ["Dia a dia, o que o cliente recebe", "/mcp?perfil=essencial"], ["Tudo", "/mcp?perfil=completo"], ["Programa da equipe: pasta, captura, parsers e trabalho, na sua máquina", "/datalake.py"], ["Rotas do cliente", "/docs/cliente"]].map(([t, u]) => `<tr><td>${t}</td><td><code>${location.origin}${u}</code></td></tr>`).join("")}</tbody></table></details>`);
    const formulario = (a) => {
      det(`<div class="cartao"><h2>${a ? `Mudar ${esc(a.agente)}` : "Novo acesso"}</h2>${a ? "" : botoesDeTipo()}
        ${a ? "" : '<label>Nome <input id="agNome" size="20" maxlength="30" placeholder="robo-rn" autocomplete="off"></label>'}
        ${marcarPode("agPode", a ? a.permissoes : ["capturar"])}
        <label>Fontes <input id="agFontes" size="26" placeholder="todas" value="${esc((a?.fontes || []).join(", "))}"></label>
        <p class="apagado">Separe por vírgula. <code>tjrn-*</code> vale para todas que começam assim. Limita pedidos, capturas e parsers.</p>
        <label>Limite por dia <input id="agDia" type="number" min="1" size="8" placeholder="sem limite" value="${a?.por_dia || ""}"></label>
        <label>Etiqueta automática <input id="agMarca" list="etiquetasConhecidas" size="22" placeholder="nenhuma" value="${esc(a?.etiqueta_automatica || "")}"></label>
        <p class="apagado">Marca tudo o que ele mandar. Deixe vazia no robô que atende todo mundo.</p>
        <p><button class="primario" id="agSalvar">${a ? "Salvar" : "Criar acesso"}</button>${a ? ' <button id="agNovo">Criar outro</button>' : ""}</p>
        <div id="segredo" aria-live="polite"></div></div>`);
      if (!a) ligarTipos("agentes", "robo", (_, t) => {
        document.querySelectorAll('input[name="agPode"]').forEach((c) => { c.checked = t.pode.includes(c.value); });
        $("agNome").placeholder = t.sugestao || "robo-rn";
      });
      if ($("agNovo")) $("agNovo").onclick = () => formulario(null);
      $("agSalvar").onclick = async () => {
        erro();
        const permissoes = lerPode("agPode"), fontes = lerFontes("agFontes"), por_dia = Number($("agDia").value) || 0, marca = $("agMarca").value.trim();
        if (!permissoes.length) return erro("Marque o que o agente pode fazer.");
        try {
          if (a) { await enviar("/v1/compartilhamentos/" + a.id, {permissoes, fontes, por_dia, etiqueta_automatica: marca}, "PATCH"); return await OPERACAO.agentes(); }
          const agente = $("agNome").value.trim();
          if (!agente) return erro("Dê um nome ao agente.");
          const r = await enviar("/v1/compartilhamentos", {agente, permissoes, fontes, dias: 365, ...(por_dia ? {por_dia} : {}), ...(marca ? {etiqueta_automatica: marca} : {})});
          await OPERACAO.agentes();
          $("segredo").innerHTML = `<p><b>Acesso de ${esc(agente)}.</b> O token aparece só agora.</p>
            <textarea readonly rows="15" id="agTexto"></textarea><button id="agCopiar" class="primario">Copiar</button>`;
          $("agTexto").value = instrucaoAgente(r);
          $("agCopiar").onclick = () => copiarDe($("agCopiar"), $("agTexto"));
        } catch (e) { erro(e); }
      };
    };
    formulario(null);
    $("painelOp").onclick = async (ev) => {
      const {mudar, renovar, revogar, desligar, desfazer, nome, caderno, troca, regra, esteira: ordem} = ev.target.dataset; erro();
      if (mudar) return formulario(agentes.find((a) => a.id === Number(mudar)));
      try {
        if (caderno) return await verCaderno(caderno, nome);
        if (troca) return await verProposta(+troca);
        if (regra) return trocar("regras", regra);
        if (ordem) await enviar("/v1/esteira", {ligada: ordem === "ligar"}, "PUT");
        else if (renovar) await enviar("/v1/compartilhamentos/" + renovar, {dias: 365}, "PATCH");
        else if (revogar) { if (!confirm(`Revogar o acesso de ${nome}?`)) return; await enviar(`/v1/compartilhamentos/${revogar}/revogar`); }
        else if (desligar) { if (!confirm(`Desligar ${nome}?`)) return; await api("/v1/conexoes/" + desligar, {method: "DELETE"}); }
        else if (desfazer) {
          const rota = `/v1/envios/${encodeURIComponent(desfazer)}/desfazer`, r = await enviar(rota);
          if (!digitar(`Desfazer ${r.nome}. Saem ${r.contagem.capturas} captura(s): ${r.somem} processo(s) somem da base e ${r.ficam} ficam com o que os outros trouxeram. Não tem volta.`, r.nome)) return;
          ev.target.disabled = true;
          for (let restam = 1; restam;) { ({restam} = await enviar(rota, {aplicar: true})); ev.target.textContent = restam ? `faltam ${restam}` : "desfeita"; }
        }
        else return;
        await OPERACAO.agentes();
      } catch (e) { erro(e); }
    };
  },
});
