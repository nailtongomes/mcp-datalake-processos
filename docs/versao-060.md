# Versão 0.6.0 • Compartilhar com clientes sem atrito

Você e suas IAs cuidam da base; o cliente consome. Decisões: D-104, D-105 e D-106.

## Dar acesso

No painel, **Clientes**: digite o nome, escolha *só a etiqueta dele* ou *visão geral* e clique em
**Criar acesso**. **Copiar instruções** leva o painel, a API, a configuração do MCP e o token,
prontos para enviar por um canal seguro. Pelo MCP, com token de curador:

| Quero | Chamada |
| --- | --- |
| Cliente vê só o dele | `criar_compartilhamento(cliente="acme")`; etiquete os processos com `cliente_acme` |
| Cliente vê a base toda | `criar_compartilhamento(cliente="acme", acesso="geral")` |
| Pode pedir capturas | `pedidos="direto"` (vai aos robôs) ou `"revisar"` (você aprova) |
| Renovar sem trocar o token | `alterar_compartilhamento(codigo=1, dias=365)` |
| Cortar | `revogar_compartilhamento(codigo=1)` |

O segredo aparece uma vez. A visão geral é do cliente, não do token: vale para todos os dele. Ela
não mostra etiquetas internas, nomes de outros clientes, contatos nem pendências.

O modo **direto** faz o processo pedido entrar na carteira do cliente, mesmo que já estivesse na
base. Se você não quer isso para um cliente, use `revisar`.

## O que o cliente faz

- **Consulta** no painel, na API (`/v1/entidades`) ou no MCP (`buscar_processos`, `ficha_processo`).
- **Pede** com `solicitar_captura(numero, pecas=["dados", "peticao_inicial", "copia_integral"])` e
  acompanha em `listar_solicitacoes`: situação em palavras e o link para baixar.
- **Recebe no JSON dele**: aba **Formato** ou `definir_formato(esquema)`. Testar não grava nada.

## O que os robôs e agentes fazem

- Texto, HTML e JSON: como sempre, `POST /v1/brutos` ou `ingerir_bruto`.
- PDF baixado: `POST /v1/entidades/{cnj}/arquivos` ou `anexar_arquivo(numero, link, peca)`. Entra na
  ficha e fecha o pedido de quem esperava. Link `http(s)` é redirecionado; para entregar arquivo do
  disco, monte a pasta e configure `DATALAKE_ARQUIVOS_DIR`. `s3://` e `smb://` ficam registrados,
  mas a API ainda não os entrega.
- Processo administrativo entra pelo número do órgão, sem espaço: `SEI-0012.003/2024-11`. Na URL,
  codifique a barra (`%2F`); documentos, AB2L, anotações e arquivos passam a aceitá-la. O pedido
  de captura do cliente continua só por CNJ.
- Parser novo ou corrigido: `testar_script` e `propor_script` continuam ensaiando contra fixtures,
  pendências e o histórico antes de valer.

## Atualização

- A migração 0009 só acrescenta: duas colunas anuláveis e a tabela `modelos`. Roda ao subir.
- Tokens da 0.5.0 e do ambiente continuam com as mesmas permissões.
- Mudou para integrações: repetir `POST /v1/compartilhamentos` com a mesma etiqueta agora cria
  outro token (201), em vez de 409. Etiqueta diferente da atual continua 409.
- Voltar à 0.5.0: restaure o backup de antes da atualização junto com a imagem anterior.
