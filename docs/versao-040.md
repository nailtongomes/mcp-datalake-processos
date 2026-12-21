# Versão 0.4.0

## Primeira conexão

Comece pela raiz da instância. Acesse `/llms.txt` para instruções ou
`/integracoes.json` para descobrir os caminhos. O painel permanece em
`/ui`. Consulte o [guia executável](integracao.md) para baixar e revisar
`integrar.py`. Use HTTPS e um token com o menor privilégio necessário.

## O que mudou desde a 0.3.1

| PR | Entrega |
| --- | --- |
| #40 e #41 | Identificação de referências arquivadas, mudanças na ficha e localização do original após retenção. |
| #42 | Diagnóstico do plantão e priorização dos grupos retidos. |
| #43 | Portal de integração e preparação do reparo por grupo com amostras mascaradas. |
| #44 e #45 | Cliente Python e descoberta das capacidades e restrições do token. |

No MCP, consulte `minhas_capacidades()` antes de escolher as ferramentas.
O perfil IA pode investigar com `diagnostico_operacional()`, obter o pacote
com `preparar_reparo(grupo_id)`, testar e propor o parser. O curador aprova.
Acompanhe o resultado por ID com `acompanhar_lote`. Veja o
[guia do operador](operacao-mcp.md) para validação e curadoria.

## Revisão de segurança e regressão

A revisão desta versão cobriu descoberta pública, permissões, cache das
respostas, mascaramento no pacote e isolamento das carteiras. A telemetria
privada em JSON e Markdown deixa de anunciar cache público e acesso de
qualquer origem. A telemetria pública mantém o prazo de 30 segundos.
Respostas a requisições autenticadas sem política explícita recebem
`Cache-Control: private, no-store`.

O teste integrado usa dados sintéticos. Ele percorre ingestão, classificação
sem parser, diagnóstico, teste isolado, proposta, tentativa de aprovação
pela IA recusada, aprovação pelo curador, reprocessamento, consulta pelo
cliente autorizado e criação de referência. O CI também verifica a página,
o arquivo do cliente e as capacidades da IA na imagem de produção.

## Atualização e verificação pendente

Não há migração adicional desde a 0.3.1 nem troca de dependências.
A imagem versionada é `ghcr.io/nailtongomes/mcp-datalake-processos:0.4.0`.
Preserve o backup do banco e dos pacotes locais antes da troca. Para
reversão, use a imagem anterior compatível com os scripts instalados.

Após a atualização da VPS, conferir `/ready`, a versão em `/openapi.json`,
as rotas de descoberta no proxy HTTPS e `minhas_capacidades()` com um
token de teste. Se a telemetria for privada, confirmar que o proxy não
guarda respostas anteriores e que o acesso anônimo recebe 401.
