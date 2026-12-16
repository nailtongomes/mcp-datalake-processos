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
| `POST /v1/brutos` | robo | Envia um item: `chave`, `conteudo` (texto ou JSON), `origem`, `motor`, `clientes`, `metadados`, `capturado_em`. `202` |
| `POST /v1/brutos:lote` | robo | Até 500 itens; um inválido não derruba os outros |
| `GET /v1/limpos?desde=&tipo=&fonte=&entidade=` | leitor, ia | Fila incremental para jobs (guarde `proximo`) |
| `GET /v1/entidades/{entidade}` | leitor, ia | A nota da entidade, todas as fontes |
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
```

## Desenvolvimento

```bash
uv run ruff format src tests pacotes examples
uv run ruff check src tests pacotes examples
uv run mypy
uv run datalake biblioteca
uv run pytest
```

## Próximos passos

- **PR2: o ciclo que aprende.** Propostas de script (IA ou humano) rodando isoladas contra as
  amostras do grupo e as fixtures antigas, diff para aprovação, aprovação que vira commit na
  biblioteca; scripts e fixtures a partir das amostras reais.
- **PR3.** Servidor MCP (FastMCP) para agentes consumirem a nota da entidade e as pendências;
  adaptadores para os schemas dos clientes; painel; PostgreSQL.
