# Versão 0.11.0 • Pedir e receber numa chamada

Decisões: D-115 a D-118.

## Para quem consome

| Quero | Painel | API | MCP |
| --- | --- | --- | --- |
| Um processo, tenha ou não | busca do **Início** | `POST /v1/processos` | `obter_processos` |
| Saber como está o pedido | **Meus pedidos** | repita a mesma chamada | repita a mesma chamada |
| Ver o que falta e pedir só isso | **Pedir o que falta**, na ficha | `GET /v1/faltas` | `o_que_falta` |
| Uma ficha curta com as fontes | não se aplica | `?formato=simples` | `ficha_processo(formato="simples")` |
| Só as rotas que uso | link no Início | `/docs/cliente` | `/mcp?perfil=consulta` |

```bash
curl -X POST "$URL/v1/processos" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"numeros": ["0801234-56.2024.8.20.0001"]}'
```

A situação é uma só: `pronto`, `capturando`, `em_analise`, `nao_deu` ou `invalido`. Vem com o motivo e,
quando já há entregas para medir, com a previsão.

## Para a equipe

- **Painel em quatro áreas:** Hoje, Processos, Clientes e Operação. Funciona no celular.
- **O que falta:** quantos processos estão sem cada dado, com o botão para pedir. Na API,
  `POST /v1/pedidos:lote` com `{"falta": "valor_causa", "etiqueta": "cliente_a"}`.
- **Manter atualizado:** captura de novo a cada tantos dias, por processo ou etiqueta. A simulação diz
  quantos pedidos por dia a regra gera.
- **Ligar um agente:** Hoje mostra o endereço MCP de cada tarefa.
- **Robô modelo:** baixe `/robo.py` e escreva só a função que captura.

## O que muda para quem já usa

- As respostas de `/v1/solicitacoes` trazem `situacao` no lugar de `estado`. O cliente não vê mais
  `estado` nem `captura`.
- Número com dígito verificador errado responde 422, e não 404.
- "Em dia" passa a contar da última captura. Fichas reanalisadas ou de acervo antigo podem aparecer
  como desatualizadas: é o correto.

## Atualização

- Há uma migração (`0012`), rápida: cria a tabela das regras e um índice. Ela roda ao subir. Faça o
  backup antes, como sempre.
- Voltar à versão anterior: restaure o backup de antes da atualização junto com a imagem anterior. A
  0.10.0 não sobe com o banco já migrado.
