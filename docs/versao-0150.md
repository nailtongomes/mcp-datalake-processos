# Versão 0.15.0 • Um MCP para qualquer agente

Decisões: D-140 a D-144.

## Conectar

Mande ao cliente o endereço e o **código de acesso** (o token que o painel gera em **Clientes → Criar
acesso**; a mensagem já sai pronta). Ele cola o endereço no agente, digita o código numa página do serviço
e aprova. Não precisa mexer em cabeçalho.

O passo a passo de Claude, ChatGPT, Grok, Muse, Nod, Hermes, n8n e outros está em `/conectar`.

Em **Clientes**, cada acesso mostra os aplicativos conectados, com um botão para desligar só aquele. Quem usa
o token no cabeçalho não muda nada.

## O que o agente do cliente vê

Nove ferramentas em vez de vinte e três: ler, buscar, pessoa, andamentos, documentos, novidades, pedir,
acompanhar pedidos e vigiar. O resto continua em `/mcp?perfil=completo`. A lista e as instruções juntas
custam cerca de 3,5 mil tokens; antes, só a lista passava de 5 mil.

| Mudou | Antes | Agora |
| --- | --- | --- |
| `obter_processos`, no MCP | lia e pedia captura | só lê; `solicitar_captura` pede |
| Argumento que não existe | ignorado em silêncio | erro, com o nome certo |
| Números por chamada | 20 para ler, 100 para pedir | 100 nos dois |
| `formato="json"` | só texto | texto e dado estruturado |

Na API, `POST /v1/processos` continua pedindo o que falta. Para só ler, mande `"pedir": false`. Filtro que
não existe agora responde 422 ao token de cliente.

## Limites e aprovação

O cliente que pode pedir captura também pode vigiar OAB, CPF, CNPJ ou nome, na carteira dele.

| Limite | Padrão | Acima dele |
| --- | --- | --- |
| Vigias por cliente | 5 | espera o curador |
| Processos trazidos por vigia | 300 | a vigia para e espera o curador |
| Pedidos de captura por dia | 100 | espera o curador |

O que espera aparece em **Hoje**. Nesses casos só o curador aprova; a IA não. Os valores mudam no `.env`.

## Parser

`djen_captura_json` veio da produção para o repositório, na versão 2. A mesma publicação que chega por dois
caminhos passa a ser um item só. Depois de atualizar, arquive a cópia local, que aparece em **Hoje**.

## Manutenção

- Cada ferramenta do MCP é declarada num lugar só. `docs/ferramentas.md` sai do código, e um teste confere.
- Doze tarefas típicas rodam no CI com teto de chamadas e de tokens.

## Atualização

- Há uma migração (`0016`), rápida: cria a tabela das conexões e refaz a das vigias, sem perder as que
  existem. Ela roda ao subir.
- Nada a configurar. Se o endereço que aparece em `/conectar` não for o público, defina
  `DATALAKE_URL_PUBLICA`.
- Voltar à versão anterior: restaure o backup junto com a imagem anterior.
