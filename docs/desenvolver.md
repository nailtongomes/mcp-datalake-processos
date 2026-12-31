# Guia de quem desenvolve

Para quem muda o código, escreve parser ou integra um robô, com ou sem IA.

## Começar

```bash
uv sync
```

```bash
DATALAKE_TOKENS="robo:troque-isto-robo-123456,curador:troque-isto-curador-1234" uv run datalake serve
```

Leia o [`CLAUDE.md`](../CLAUDE.md) e, antes de mudar um comportamento, [o que vale hoje](resumo-decisoes.md), que leva a cada [decisão](decisoes.md). Mudança que contraria uma
decisão vem com um item novo que a substitui. Vai sugerir algo? Veja antes as [recusadas](recusadas.md).

## Como funciona

```
recebido ─> classificando ─> limpo | sem_mudanca | superado
                 │
                 └─> sem_script | falhou ─> (parser novo ou classificação externa) ─> reprocessa
```

O robô manda a página crua. O serviço escolhe um parser, confere a saída pelo schema do tipo e guarda a versão limpa. Depois
junta todas as fontes do processo numa ficha só, dizendo de onde veio cada valor. O que ninguém entende vira pendência,
agrupada por formato. O bruto igual não é processado de novo, e o limpo igual não cria versão.

### Vocabulário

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

### Onde mexer

| Quero mudar | Arquivo |
|---|---|
| Como uma página é lida | `pacotes/juridico/scripts/` e as fixtures ao lado |
| O que é página de lixo (D-249) | `scripts/pagina_lixo.py`: motivo novo, ou texto novo num motivo, com fixture e `VERSAO` maior |
| Data, valor, tribunal e nomes que as pessoas usam | `src/datalake/entender.py`, com a frase em `tests/test_consultas_obvias.py` |
| Prioridade de fonte, indicadores, marcos | `pacotes/juridico/pacote.json` |
| O que a ficha junta e escolhe | `src/datalake/consolidacao.py`, `conhecimento.py` |
| Audiências, prazos, conferência, controle | `audiencias.py`, `prazos.py`, `conferencia.py`, `controles.py` |
| Acesso dos agentes, pausas, próxima tarefa | `agentes_ia.py`, `pausas.py`, `tarefas.py` |
| Rotas | `src/datalake/api/rotas/`, um arquivo por assunto |
| Ferramentas do MCP | `src/datalake/api/ferramentas_*.py` |
| Painel | `src/datalake/api/ui/`, um `telas-*.js` por área |
| Banco | migração nova em `src/datalake/migrations/versions/` |

Dado novo tirado das fichas? Aumente `biblioteca.PROJECAO`: elas são refeitas ao subir.

## Contrato de um script

```python
# pacotes/juridico/scripts/pje_capa_html.py
TIPO = "capa"
VERSAO = 1
FORMATOS = ("html",)  # opcional
MOTORES = ("tjrn-pje-1g",)  # opcional: preferido quando o robô sugere esse motor
PRIORIDADE = 0  # opcional: desempate


def reconhece(item: str) -> bool: ...
def extrai(item: str) -> dict: ...  # validado pelo schema do tipo
```

Ao lado, `fixtures/pje_capa_html/<caso>.html` e `<caso>.esperado.json`. Os scripts podem usar a
biblioteca padrão e o `selectolax` (`from selectolax.lexbor import LexborHTMLParser`).

**O caminho curto** é `datalake.py parsers`, na pasta ligada: `baixar`, `testar` e `enviar` (D-179); com páginas suas, no terminal ou no
Jupyter, [comparar e propor](../examples/parsers/README.md) (D-262). Os casos são dados reais e não vão para o Git.

Com uma pasta de arquivos, `datalake.py consertar g1` monta o mesmo com os arquivos dela (D-186).

**Fluxo para um formato novo, no repositório**

1. `GET /v1/grupos` mostra o grupo; `POST /v1/grupos/{id}/reservar?n=5` traz amostras e o schema.
2. Escreva o script e salve as amostras como fixtures (com o `esperado.json`).
3. `uv run datalake biblioteca`: todas as fixtures, antigas e novas, precisam passar.
4. Commit; em produção, `git pull` na pasta montada e `POST /v1/biblioteca/recarregar`.
5. O grupo pendente é reprocessado sozinho (D-14).

Mudou um script existente? Aumente `VERSAO`: o serviço recusa a mesma versão com código
diferente.

## Conferir antes do PR

```bash
uv run ruff format src tests pacotes examples
```

```bash
./verificar.sh
```

Mexeu no banco? A migração que tira tabela, coluna ou valor declara isso em `apaga` (D-296), e o `downgrade` é o caminho do `voltar.sh` (D-297). E rode a prova com 100 mil processos (D-199):

```bash
./verificar.sh provas atualizacao_grande
```

### Com dados da produção (D-120)

O curador gera o **link do dia** em Operação › Manutenção › Amostras. Ele traz os processos
com problema anotado, outros de formatos variados e os parsers que valem. Fica em `amostras/`, fora do Git. Comece pelos problemas:

```bash
uv run datalake amostras problemas "LINK"
```

```bash
uv run datalake amostras baixar "LINK"
```

```bash
uv run datalake amostras comparar
```

`comparar` sai com 1 se o código daqui perder algum dado que a produção tem. `datalake amostras subir`
abre painel, API e MCP em `http://127.0.0.1:8100` com esses dados.

Um parser aprovado na produção e que ainda não está aqui (`comparar` mostra) vem com:

```bash
uv run datalake amostras promover NOME
```

Ele traz o código e até duas capturas como caso de teste, com número de processo, documentos, OAB,
contatos e nomes conhecidos trocados. Depois lista o que sobrou com cara de nome (D-139).

São dados reais e o repositório é público: leia os casos inteiros antes do commit.

### Coletores: buscar os dados (D-121)

Scripts que consultam uma fonte e rodam na sua máquina, com o seu `.env`. O serviço guarda, mostra e
entrega pelo MCP (`coletores`, `salvar_coletor`), mas não executa. Já vêm `datajud`, `djen` e um modelo para API privada. Um job
com as fontes escolhidas, e como a IA melhora um coletor: [examples/coleta](../examples/coleta/README.md) (D-317, D-318).

- O coletor só captura e escreve JSON. `datalake.py capturar` roda tudo o que falta, com o `.env`, e entrega; `coletar`
  faz uma consulta avulsa, também no Jupyter, e pede peça com `--pecas` (D-134, D-267, D-346).
- **Vigias** acompanham OAB, CPF, CNPJ ou nome, da parte ou do representante, e cadastram processo novo com a etiqueta (D-136, D-345).
- `capturas_pendentes` diz o que falta capturar, com o script e o comando (D-131).
- Uma versão fica em uso e as cinco últimas aprovadas ficam guardadas, para voltar (D-128).
- **Roteiros** guardam como usar cada fonte e vão junto com o coletor (D-127).
- A captura diz que script a trouxe; se uma versão começa a falhar, aparece em **Hoje** (D-130).

## Lançar uma versão

1. Escreva a seção no topo de [versoes.md](versoes.md), com `## X.Y.Z • Título` e a linha **Banco:** (D-296).
2. Aumente a versão no `pyproject.toml` e rode `uv lock`.
3. Depois do merge na `main`, com o CI verde, a imagem e a release saem sozinhas (D-119). Ficam no registro as 5 últimas
   versões e as 10 últimas imagens de commit.

A produção não troca de versão sozinha: quem cuida dela atualiza quando quiser, como está no [guia do curador](curador.md).

## Quanto aguenta (D-47, D-189)

Para medir uma mudança, monte uma base sintética do tamanho que quiser. Com 100 mil processos ela ocupa 5,7 GB:

```bash
uv run python -m tests.base_grande PASTA 100000
```

Coluna nova em `entidades` ou `limpos` entra antes do JSON grande, que fica por último: é o que mantém as contagens rápidas.

Medido numa base sintética de 300 mil processos (2,8 GB sem os corpos das capturas):

| Operação | Tempo |
|---|---|
| Pipeline (receber, classificar, consolidar) | ~9 ms por captura: ~400 mil por hora |
| Busca por CNJ (inteiro, sem máscara ou começo) | 6 ms |
| Busca por nome/classe que não existe | 24 ms |
| Filtro `conflitos`, `tribunal`, `novidades_desde`, `alterado_desde` | até 6 ms |
| Ficha, ficha em Markdown, documentos | 4 a 9 ms |
| Contagem por tribunal (base inteira) | 1,6 s; com etiqueta, 0,35 s |
| Tabela JSONL de 43 mil linhas | 3,4 s (streaming) |

O pior caso é uma palavra que casa com a base inteira ("maria" em 300 mil): ~0,9 s. Disco: conte
~10 KB por processo mais os corpos guardados por 180 dias (D-39). Scripts aprovados pela API
ficam em `/data/pacote-local` (D-48); o código de cada um também fica na tabela de propostas,
que entra no backup diário.

## Referências

[Rotas da API](api.md) · [ferramentas do MCP](ferramentas.md), gerado do código · [receitas](../src/datalake/receitas.md) ·
[guia do agente](agentes.md) · [decisões](decisoes.md) · [versões](versoes.md)
