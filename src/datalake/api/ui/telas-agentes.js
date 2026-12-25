// Acessos dos agentes de IA da equipe (D-176): o que cada um pode, onde, quanto por dia e o que fez.
const PODE = {
  operar: ["Cuidar do dia a dia", "consulta tudo, organiza, pede captura e anota problemas; decidir continua com você"],
  capturar: ["Atender pedidos", "pega pedidos de captura, entrega ou devolve com o motivo"],
  enviar: ["Enviar meus dados", "manda arquivos, planilhas e dados de uma pasta sua, mostra como ficariam e desfaz o que mandou"],
  propor: ["Consertar parsers", "testa e envia propostas; quem aprova é você"],
  ler: ["Ler os textos", "vê todos os processos e responde o que o texto diz"],
  analisar: ["Só analisar", "manda uma página pela API e recebe a ficha dela; não vê a base nem grava. Vai sozinha"],
};
const GASTO = {solicitados: "capturas pedidas", pedidos: "pedidos", avulsas: "capturas avulsas", propostas: "scripts enviados", leituras: "leituras", analises: "análises"};
const marcarPode = (nome, marcadas) => Object.entries(PODE).map(([k, [rotulo, dica]]) =>
  `<label class="opcao"><input type="checkbox" name="${nome}" value="${k}" ${marcadas.includes(k) ? "checked" : ""}> ${rotulo} <span class="apagado">${dica}</span></label>`).join("");
const lerPode = (nome) => [...document.querySelectorAll(`input[name="${nome}"]:checked`)].map((c) => c.value);
const lerFontes = (id) => $(id).value.split(/[\s,;]+/).filter(Boolean);

Object.assign(OPERACAO, {
  async agentes() {
    const [{agentes}, {envios}] = await Promise.all([api("/v1/compartilhamentos"), api("/v1/envios?limite=20")]);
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
    op(`<p class="apagado">Um acesso por agente. Ele só alcança o que você marcar, e aqui aparece o que entregou.</p>
      ${agentes.map((a) => `<div class="grupo"><div><b>${esc(a.agente)}</b> ${a.permissoes.map((p) => `<span class="chip">${esc(PODE[p][0])}</span>`).join(" ")} ${a.vencido ? '<span class="chip conflito">vencido</span>' : ""}</div>
        <div class="apagado">${a.fontes.length ? `só em ${esc(a.fontes.join(", "))}` : "todas as fontes"} · ${esc(hoje(a))} · ${a.usos} chamadas · vale até ${new Date(a.expira * 1000).toLocaleDateString("pt-BR")}</div>
        ${feito(a).map((t) => `<div>${esc(t)}</div>`).join("") || (a.permissoes.includes("analisar") ? "" : '<div class="apagado">Nada feito nos últimos 30 dias.</div>')}
        ${a.aplicativos.map((c) => `<div>${esc(c.aplicativo)} <span class="apagado">${esc(c.destino)}</span> <button class="mini" data-desligar="${c.id}" data-nome="${esc(c.aplicativo)}">desligar</button></div>`).join("")}
        <div class="alt"><button class="mini" data-mudar="${a.id}">mudar</button> <button class="mini" data-renovar="${a.id}">renovar</button> <button class="mini" data-revogar="${a.id}" data-nome="${esc(a.agente)}">revogar</button></div></div>`).join("") || '<p class="apagado">Nenhum agente ainda: crie o primeiro acesso ao lado.</p>'}
      ${envios.length ? `<h3>Remessas</h3><p class="apagado">O que chegou junto de uma pasta. Desfazer tira da base só o que ela trouxe.</p>` : ""}
      ${envios.map((e) => `<div class="grupo"><div><b>${esc(e.nome)}</b> <span class="apagado">${esc(e.autor)} · ${data(e.criado_em)} · ${esc(e.codigo)}</span> ${e.desfeito_em ? '<span class="chip">desfeita</span>' : ""}</div>
        <div>${e.contagem.capturas} captura(s) de ${e.contagem.processos} processo(s): ${e.contagem.na_ficha} na ficha${e.contagem.pendentes ? `, ${e.contagem.pendentes} pendente(s)` : ""}${e.contagem.lendo ? `, ${e.contagem.lendo} sendo lida(s)` : ""}</div>
        ${e.contagem.capturas ? `<div class="alt"><button class="mini" data-desfazer="${esc(e.codigo)}">desfazer</button></div>` : ""}</div>`).join("")}`);
    const formulario = (a) => {
      det(`<div class="cartao"><h2>${a ? `Mudar ${esc(a.agente)}` : "Novo agente"}</h2>
        ${a ? "" : '<label>Nome <input id="agNome" size="20" maxlength="30" placeholder="robo-rn" autocomplete="off"></label>'}
        ${a ? "" : '<p><button class="mini" id="agOperador">Operador do dia a dia</button> <span class="apagado">marca o que um agente precisa para cadastrar, organizar e anotar problemas com você</span></p>'}
        ${marcarPode("agPode", a ? a.permissoes : ["capturar"])}
        <label>Fontes <input id="agFontes" size="26" placeholder="todas" value="${esc((a?.fontes || []).join(", "))}"></label>
        <p class="apagado">Separe por vírgula. <code>tjrn-*</code> vale para todas que começam assim. Limita pedidos, capturas e parsers.</p>
        <label>Limite por dia <input id="agDia" type="number" min="1" size="8" placeholder="sem limite" value="${a?.por_dia || ""}"></label>
        <p><button class="primario" id="agSalvar">${a ? "Salvar" : "Criar acesso"}</button>${a ? ' <button id="agNovo">Criar outro</button>' : ""}</p>
        <div id="segredo" aria-live="polite"></div></div>`);
      document.querySelectorAll('input[name="agPode"]').forEach((c) => { c.onchange = () => {
        if (c.checked) document.querySelectorAll('input[name="agPode"]').forEach((o) => { if (o !== c && (c.value === "analisar" || o.value === "analisar")) o.checked = false; });
      }; });
      if ($("agOperador")) $("agOperador").onclick = () => {
        document.querySelectorAll('input[name="agPode"]').forEach((c) => { c.checked = ["operar", "enviar", "ler"].includes(c.value); });
        $("agNome").value ||= "operador";
      };
      if ($("agNovo")) $("agNovo").onclick = () => formulario(null);
      $("agSalvar").onclick = async () => {
        erro();
        const permissoes = lerPode("agPode"), fontes = lerFontes("agFontes"), por_dia = Number($("agDia").value) || 0;
        if (!permissoes.length) return erro("Marque o que o agente pode fazer.");
        try {
          if (a) { await enviar("/v1/compartilhamentos/" + a.id, {permissoes, fontes, por_dia}, "PATCH"); return await OPERACAO.agentes(); }
          const agente = $("agNome").value.trim();
          if (!agente) return erro("Dê um nome ao agente.");
          const r = await enviar("/v1/compartilhamentos", {agente, permissoes, fontes, dias: 365, ...(por_dia ? {por_dia} : {})});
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
      const {mudar, renovar, revogar, desligar, desfazer, nome} = ev.target.dataset; erro();
      if (mudar) return formulario(agentes.find((a) => a.id === Number(mudar)));
      try {
        if (renovar) await enviar("/v1/compartilhamentos/" + renovar, {dias: 365}, "PATCH");
        else if (revogar) { if (!confirm(`Revogar o acesso de ${nome}?`)) return; await enviar(`/v1/compartilhamentos/${revogar}/revogar`); }
        else if (desligar) { if (!confirm(`Desligar ${nome}?`)) return; await api("/v1/conexoes/" + desligar, {method: "DELETE"}); }
        else if (desfazer) {
          const rota = `/v1/envios/${encodeURIComponent(desfazer)}/desfazer`, r = await enviar(rota);
          if (!confirm(`Desfazer ${r.nome}? Saem ${r.contagem.capturas} captura(s): ${r.somem} processo(s) somem da base e ${r.ficam} ficam com o que os outros trouxeram. Não tem volta.`)) return;
          ev.target.disabled = true;
          for (let restam = 1; restam;) { ({restam} = await enviar(rota, {aplicar: true})); ev.target.textContent = restam ? `faltam ${restam}` : "desfeita"; }
        }
        else return;
        await OPERACAO.agentes();
      } catch (e) { erro(e); }
    };
  },
});
