# Versão 0.7.0 • Ninguém fica sem saída

Agentes e clientes veem só o que podem usar, e cada erro diz o próximo passo. Decisões: D-107 e
D-108.

## Para o cliente

- **Pedir vários processos**: cole um CNJ por linha no painel, use
  `solicitar_captura(numeros=[...], pecas=["dados"])` no MCP ou `POST /v1/solicitacoes:lote` na API.
  Até 100; número errado volta com o motivo e os outros seguem.
- **Saber que terminou**: `o_que_mudou(tipo="pedido_concluido")` ou
  `GET /v1/eventos?tipo=pedido_concluido&desde=<proximo>`. Cada um vê só os seus.
- **Não achou a ficha**: a resposta diz se falta dígito, se o número está errado ou como pedir.
- **Dado errado**: `reportar_problema`, `POST /v1/sinais` ou **avisar dado errado** na ficha;
  `acompanhar_sinal` mostra a resposta da equipe a quem avisou com o mesmo token.
- **Guia próprio**: `GET /v1/receitas` traz só o que serve ao cliente.

## Para você e suas IAs

- No painel, as solicitações aparecem por processo, as mais novas primeiro, e **Encaminhar os N da
  lista** decide todas. No MCP, `decidir_solicitacao(codigos=[...], liberar=true)`.
- Para gastar menos contexto, conecte o agente com o perfil do trabalho:

| Endereço | Para |
| --- | --- |
| `/mcp` | tudo o que o token pode |
| `/mcp?perfil=consulta` | ler e responder perguntas |
| `/mcp?perfil=curadoria` | clientes, pedidos, conflitos e envio de dados |
| `/mcp?perfil=parsers` | pendências, testes e propostas de script |

O perfil muda a lista e as instruções, não a permissão.

## Atualização

- A migração 0010 acrescenta uma coluna anulável em `eventos`. Roda ao subir.
- Nenhum token muda de permissão, com uma exceção: o de cliente passa a poder reportar problema.
- Mudou para agentes: `tools/list` mostra só o que o token pode usar. Chamar pelo nome uma
  ferramenta fora da lista responde como antes.
- Mudou no MCP: `listar_solicitacoes` sem argumentos traz as mais novas. Com `depois_de`, e na API
  sem `recentes`, a ordem é a da 0.6.0.
- Voltar à 0.6.0: restaure o backup de antes da atualização junto com a imagem anterior.
