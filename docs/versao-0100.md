# Versão 0.10.0 • Relação de processos sem formato

Decisão: D-114.

## Vários processos de uma vez, como vierem

| Quero | Painel | API | MCP |
| --- | --- | --- | --- |
| Cadastrar uma planilha, CSV, array ou dataframe | **Processos → Colar relação de processos** | `POST /v1/relacoes` | `enviar_relacao` |
| Conferir antes de gravar | **Conferir** | `simular: true` | é o padrão |
| Saber o que apareceu de novo | lista **Novos** | `novos`, `novas_buscas` | na resposta |
| Capturar o resto depois | **pedir aos robôs** | `POST /v1/pedidos:lote` com a etiqueta | `pedir_capturas` |

Basta o número do processo. O que foi pesquisado (CPF, CNPJ, OAB ou nome) e a fonte (certidão, site)
podem vir em colunas ou valer para a relação inteira, e aparecem na ficha em **De onde veio**.

Processo em segredo de justiça pode ter só o número e a origem: a ficha diz isso e não sugere pedir
captura.

## Correção: a segunda busca apagava a primeira

O processo achado pelo CPF e depois pela OAB perdia a classe, as partes e a ligação com o CPF. Agora
as descobertas se somam. Só acontecia em ficha mínima, sem captura.

Para recuperar o que se perdeu, o curador roda uma vez depois de atualizar (no MCP,
`reanalisar_defasadas`):

```bash
curl -X POST $URL/v1/reanalises:lote -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"defasadas": true, "script": "descoberta_json", "limite": 200, "aplicar": true}'
```

Repita com `"depois_de"` igual ao `proximo` da resposta até ele vir vazio. Com `"aplicar": false`,
só mostra o que mudaria. Depende do envio original, que fica guardado.

## O que muda para quem já usa

- `confianca.situacao` ganha o valor `restrito` (segredo de justiça sem captura).
- Dado errado de descoberta não sai mais reenviando sem ele: reenvie com o valor certo, ou espere a
  captura, que toma o lugar.

## Atualização

- Não há migração. Faça o backup, baixe a imagem e suba, como sempre.
- Voltar à 0.9.0 é trocar a imagem: o banco é o mesmo.
