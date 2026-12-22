# Versão 0.9.0 • Leitura em pedaços, curadoria em lote

Decisões: D-110 a D-113.

## Para o cliente e o agente dele

| Quero | API | MCP |
| --- | --- | --- |
| Saber se dá para confiar na ficha | `confianca` na ficha | primeira linha de `ficha_processo` |
| Todos os andamentos ou publicações, com filtro | `GET /v1/entidades/{cnj}/andamentos` | `andamentos_processo` |
| Até 20 processos de uma vez | `GET /v1/fichas?numeros=a,b` | `fichas_processos` |
| Baixar a ficha só se mudou | `If-None-Match` com o `ETag` | |
| Resposta para programa ler | já é JSON | `formato="json"` nas ferramentas de lista |
| Saber quando o token vence | `X-Datalake-Token-Dias`, `/v1/quem-sou` | aviso no guia ao conectar |

Prontos para usar: [`/consumir.py`](../src/datalake/api/consumir.py) e o fluxo n8n, explicados em
[`examples/consumo`](../examples/consumo/README.md).

## Para o curador e a IA dele

| Quero | Painel | MCP |
| --- | --- | --- |
| Saber o que fazer hoje | aba **Hoje** | `o_que_fazer_hoje` |
| Decidir vários conflitos | **Hoje → ver e decidir** | `listar_conflitos`, `resolver_conflitos_em_lote` |
| Etiquetar e anotar | **Processos** (etiquetas) | `etiquetar_processos`, `anotar_processos` |
| Saber o que falta capturar | | `conferir_base` |
| Pedir captura em lote | **Hoje → pedir nova captura** (parciais) | `pedir_capturas` |

A IA simula conflitos; aplicar é do curador. `pedir_capturas` só grava com `aplicar=true`.

## O serviço está eficiente?

`GET /v1/eficiencia`, a aba **Hoje** ou `situacao_do_servico(resumida=true)`: uma cor, uma frase e
seis sinais. O CI passa a simular carga, queda e disputa no serviço com SQLite e publica os tempos no
resumo do job `estresse`.

## O que muda para quem já usa

- `POST /v1/entidades:frescor`: acervo histórico conta pela data da captura, não pela do envio, e
  captura descartada não conta. Alguns processos passam de `fresca` para `velha`.
- `GET /v1/entidades/{cnj}` ganha o campo `confianca`; nada saiu.
- Token vencido responde 401 com "token vencido em …"; antes, "token inválido".

## Atualização

- Não há migração. Nenhum token muda de permissão.
- Faça o backup, baixe a imagem e suba, como sempre.
- Voltar à 0.8.0 é trocar a imagem: o banco é o mesmo.
