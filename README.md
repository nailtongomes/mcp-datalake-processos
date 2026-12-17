# datalake

Esteira de limpeza que aprende: **entra bruto, sai limpo e confiável, e cada falha vira um
script melhor.**

Robôs enviam o que capturaram (HTML, JSON, texto) de páginas de acompanhamento processual,
diários e APIs. O serviço escolhe um script da biblioteca, valida a saída pelo schema do tipo e
publica a versão limpa. O que não tem script, ou cuja saída não passou na validação, vai para
uma caixa de pendências agrupada por formato parecido. Jobs, sistemas e agentes consomem só o
limpo.

```
recebido ─> classificando ─> limpo | sem_mudanca | superado
                 │
                 └─> sem_script | falhou ─> (script novo ou classificação externa) ─> reprocessa
```

O dia a dia é uma chamada (`GET /v1/resumo`):

> 412 tratados (97% sem intervenção), 1 formato pendente com 17 itens parados (1 novo)

As decisões de projeto estão numeradas em [`docs/decisoes.md`](docs/decisoes.md).

## Conceitos

| Conceito | Resumo |
|---|---|
| **Chave** | `fonte:entidade:tipo`, explícita, enviada pelo robô (D-01). Ex.: `tjrn-pje-1g:0801234-56.2024.8.20.0001:capa` |
| **Entidade** | O que junta fontes diferentes (o processo). `GET /v1/entidades/{cnj}` devolve a "nota": a última versão limpa de cada fonte e tipo, com referência ao bruto (hash, origem, trecho) |
| **Dois hashes** | Bruto igual → `repetido`. Bruto diferente com conteúdo limpo igual → `sem_mudanca`, sem versão nova (D-04) |
| **Tipo e schema** | Cada tipo tem um JSON Schema versionado; é ele que percebe quando um layout mudou (D-06) |
| **Script** | Arquivo Python com `TIPO`, `VERSAO`, `reconhece()` e `extrai()`; cada registro limpo diz qual script e versão o gerou (D-08) |
| **Fixture** | Caso aprovado = teste. Corrigir um formato não pode quebrar outro (D-07) |
| **Grupo** | Pendências com a mesma assinatura de formato (D-09) |
| **Captura (envelope)** | Algo que chega com vários pedaços (consolidado do n8n, capa com movimentos, lote de publicações). O script devolve fragmentos e cada um é publicado na sua chave (D-18) |
| **Coleção** | Tipo cuja lista acumula entre capturas (publicações, movimentos): uma publicação solta não apaga as outras, repetida não duplica, vazio não apaga o que se sabia (D-19) |
| **Visão consolidada** | Um valor por campo, escolhido por prioridade de fonte, com quem confirma e quem discorda; partes, publicações e movimentos juntados entre fontes (D-20) |
| **Conflito** | Fontes que discordam num campo. Fica numa fila (`?conflitos=true`) até alguém resolver; resolução que fica velha reabre (D-20) |
| **Etiqueta e visão** | Etiquetas em bloco por entidade; um cliente pode ler tudo que tem uma etiqueta (D-21) |

## Várias fontes, uma visão

O mesmo processo chega por caminhos diferentes, em horários diferentes e com sujeira diferente:
um consolidado do n8n (JusBR + DJEN + petição inicial), uma publicação solta, um array de
publicações, a capa de outro tribunal, um documento. O serviço:

1. **desmembra** o que chega em pedaços com fonte e tipo (`jusbr:…:capa`, `djen:…:publicacao`,
   `autos:…:peticao-inicial`, `jusbr:…:movimentacao`);
2. **acumula** coleções sem duplicar (id pelo texto normalizado) e sem regredir;
3. **recusa** dados de outro processo colados na chave errada (`entidade_divergente`);
4. **consolida** por entidade: cada campo com o valor escolhido, as fontes que confirmam e as
   alternativas. Exemplo com dados reais: o valor da causa da capa do JusBR e o extraído da
   petição inicial batem e viram "confirmado por 2 fontes"; se discordassem, o processo entra
   na fila de conflitos;
5. escolhe pelo **critério do campo**: dado estável (valor da causa, partes) pela prioridade da
   fonte; dado que muda (classe) pelo **fato mais recente**, e um andamento "Evoluída a classe de
   A para B" aposenta o valor A. Caso real: o portal do JusBR mostrava "Procedimento Comum
   Cível"; o DJEN de novembro e o andamento de 2022 mostram "Cumprimento de Sentença", e é isso
   que a ficha mostra, com a anterior marcada como substituída;
6. separa **marcos** do ruído: das 370 movimentações de um processo real, 29 são sentença,
   trânsito, remessa, retorno, mudança de classe etc. (regras em `pacote.json`, sem código);
7. deixa **organizar**: etiquetas em bloco (UI ou API, ou já no envio do robô) e visões de
   cliente por etiqueta;
8. entrega a **ficha objetiva** em Markdown (`GET /v1/entidades/{cnj}?formato=md`): dados com a
   origem de cada valor, conflitos destacados, partes e advogados, marcos, publicações recentes,
   documentos principais (sem as duplicatas) e o que ainda está pendente. É o formato para
   agentes de IA (o MCP vai servir isto) e para notas de Obsidian.

O que chega sem script não se perde: fica **pendente**, agrupado com os outros do mesmo formato
(D-09). A IA pega o grupo (`POST /v1/grupos/{id}/reservar`), escreve e testa um script nas
amostras, e o script entra **por PR na biblioteca** (revisado, com fixtures); ao recarregar a
biblioteca os pendentes do grupo são reprocessados sozinhos. Para um caso isolado e urgente, a
IA pode devolver o dado já classificado (`POST /v1/brutos/{id}/classificacao`): passa pelo mesmo
schema, conta como intervenção e fica **abaixo** de qualquer dado de script na visão (D-24).

Fluxo no n8n: mande tudo como `n8n:<cnj>:captura` (o script reconhece a forma) ou com o tipo
certo quando souber (`autos:<cnj>:peticao-inicial`). Etiquete no envio (`"etiquetas":
["campanha-x"]`) para já cair no agrupamento.

**UI em forma de esteira**: `GET /ui` (token de `ia` ou `curador`). No topo, as quatro etapas
com os números das últimas 24 horas: **entrada** → **padronização** (formatos sem script, em
destaque quando há itens parados) → **limpos** (versões publicadas, % sem intervenção) →
**base consolidada** (processos e quantos têm conflito). Clicar em padronização mostra os
grupos pendentes com a amostra crua, para trabalhar com IA, e o botão de reprocessar depois do
script novo. Clicar na base mostra a lista com busca por CNJ, parte, documento e classe;
filtros por etiqueta, "com conflito" e "sem etiqueta"; seleção em bloco para etiquetar; e o
painel do processo: visão consolidada com quem confirma, o que foi substituído e botões para
decidir conflitos; partes com advogados; marcos; publicações; índice de documentos; todos os
andamentos (recolhidos); versões de cada fonte; e a ficha em Markdown para copiar.

## Contrato de um script

```python
# pacotes/juridico/scripts/pje_capa_html.py
TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)               # opcional
MOTORES = ("tjrn-pje-1g",)         # opcional: preferido quando o robô sugere esse motor
PRIORIDADE = 0                     # opcional: desempate

def reconhece(item: str) -> bool: ...
def extrai(item: str) -> dict: ...   # validado pelo schema do tipo
```

Ao lado, `fixtures/pje_capa_html/<caso>.html` e `<caso>.esperado.json`. Os scripts podem usar a
biblioteca padrão e o `selectolax` (`from selectolax.lexbor import LexborHTMLParser`).

**Fluxo para um formato novo**

1. `GET /v1/grupos` mostra o grupo; `POST /v1/grupos/{id}/reservar?n=5` traz amostras e o schema.
2. Escreva o script e salve as amostras como fixtures (com o `esperado.json`).
3. `uv run datalake biblioteca`: todas as fixtures, antigas e novas, precisam passar.
4. Commit; em produção, `git pull` na pasta montada e `POST /v1/biblioteca/recarregar`.
5. O grupo pendente é reprocessado sozinho (D-14).

Mudou um script existente? Aumente `VERSAO`: o serviço recusa a mesma versão com código
diferente.

## API

Autenticação: `Authorization: Bearer <token>`. Papéis em D-10. Documentação interativa em
`/docs`.

| Método e rota | Papel | Para quê |
|---|---|---|
| `POST /v1/brutos` | robo | Envia um item: `chave`, `conteudo` (texto ou JSON), `origem`, `motor`, `clientes`, `etiquetas`, `metadados`, `capturado_em`. `202` |
| `POST /v1/brutos:lote` | robo | Até 500 itens; um inválido não derruba os outros |
| `GET /v1/limpos?desde=&tipo=&fonte=&entidade=` | leitor, ia | Fila incremental para jobs (guarde `proximo`) |
| `GET /v1/entidades?q=&etiqueta=&conflitos=&sem_etiqueta=&depois_de=` | leitor, ia | Lista de entidades consolidadas (leitor: só as liberadas, sem resumo interno) |
| `GET /v1/entidades/{entidade}` | leitor, ia | A nota: visão consolidada, conflitos, marcos e a última versão de cada fonte. `?formato=md`: a ficha objetiva em Markdown |
| `POST /v1/etiquetas` | ia | `{"etiquetas": [...], "entidades": [...], "remover": false}` em bloco |
| `GET /v1/etiquetas` | ia | Etiquetas, quantas entidades e quais clientes as veem |
| `PUT /v1/visoes` | curador | `{"cliente": "acme", "etiqueta": "cliente-acme", "ativa": true}` |
| `POST /v1/entidades/{entidade}/resolucoes` | ia | `{"campo": "valor_causa", "valor": 6000, "motivo": "..."}` decide um conflito |
| `DELETE /v1/entidades/{entidade}/resolucoes/{campo}` | ia | Volta para a prioridade das fontes |
| `POST /v1/entidades:reconsolidar` | curador | Recalcula entidades com regras antigas (também roda ao recarregar a biblioteca) |
| `GET /v1/chaves/{chave}/versoes` | leitor, ia | Histórico de versões limpas |
| `GET /v1/biblioteca`, `GET /v1/tipos/{tipo}/schema` | leitor, ia | Tipos, schemas e scripts ativos |
| `GET /v1/resumo?janela_horas=24` | ia | Texto do dia e métricas (D-13) |
| `GET /v1/grupos?estado=aberto` | ia | Pendências agrupadas, com exemplo e último erro |
| `POST /v1/grupos/{id}/reservar?n=10` | ia | Bloco para tratar fora, com o schema (D-12) |
| `GET /v1/brutos/{id}?conteudo=true` | ia | O bruto (restrito) |
| `POST /v1/brutos/{id}/classificacao` | ia | Devolve o dado classificado por fora; validado pelo schema |
| `POST /v1/brutos/{id}/descartar` | curador | Página de erro, captcha: sai das pendências |
| `POST /v1/grupos/{id}/reprocessar` | curador | Manda o grupo de volta à fila |
| `POST /v1/biblioteca/recarregar` | curador | Relê os pacotes sem reiniciar |
| `POST /v1/manutencao`, `GET /v1/auditoria` | curador | Retenção e auditoria |
| `GET /health`, `GET /ready` | — | Saúde |

Enviar do robô (ou use [`examples/cliente_robo.py`](examples/cliente_robo.py), que guarda
localmente quando o serviço está fora do ar):

```bash
curl -X POST localhost:8080/v1/brutos -H "Authorization: Bearer $TOKEN_ROBO" \
  -H 'Content-Type: application/json' \
  -d '{"chave": "tjrn-pje-1g:0801234-56.2024.8.20.0001:capa", "conteudo": "<html>...</html>",
       "origem": "https://pje.tjrn.jus.br/...", "motor": "tjrn-pje-1g", "clientes": ["escritorio-a"]}'
```

**Laço com IA via n8n** (D-12): a cada hora, `GET /v1/grupos` → para cada grupo,
`POST /v1/grupos/{id}/reservar?n=10` → nó de LLM com o `schema` e o `conteudo` →
`POST /v1/brutos/{id}/classificacao`. O que a IA devolve passa pelo mesmo schema que um script.

## Rodando

```bash
uv sync
DATALAKE_TOKENS="robo:troque-isto-robo-123456,curador:troque-isto-curador-1234" uv run datalake serve
```

Com Docker: `cp deploy/.env.example .env`, preencha os tokens e `docker compose up -d --build`.

Medir a taxa de acerto da biblioteca sobre amostras, sem banco:

```bash
uv run datalake classificar amostras/pje/ --tipo capa --motor tjrn-pje-1g
uv run datalake classificar amostras/consolidados/ --tipo captura
```

A pasta `amostras/` está no `.gitignore`: dado real de processo não entra no repositório. Para
virar fixture, anonimize (nomes, CPF/CNPJ, OAB, endereços) e salve em `pacotes/.../fixtures/`.

## Desenvolvimento

```bash
uv run ruff format src tests pacotes examples
uv run ruff check src tests pacotes examples
uv run mypy
uv run datalake biblioteca
uv run pytest
```

## Próximos passos

- **O ciclo que aprende (D-15).** Propostas de script (IA ou humano) rodando isoladas contra as
  amostras do grupo e as fixtures antigas, diff para aprovação, aprovação que vira commit.
- **MCP (FastMCP)** para agentes: `buscar_processos`, `ficha_processo` (a ficha em Markdown),
  `conflitos_abertos`, `resolver_conflito`. A ficha já está no formato que o agente vai ler.
- **Documentos além da petição inicial** (sentença, decisão, contestação) e análises de IA
  como fontes (`llm-xyz:<cnj>:analise-...`) entrando na mesma visão.
- Bruto em arquivos SQLite mensais, separados do banco vivo (D-26), quando o volume real pedir;
  PostgreSQL depois disso. Adaptadores para os schemas dos clientes.
