# Versão 0.18.0 • O que os textos dizem

Decisões: D-157 a D-160.

## Intimações com prazo

Uma lista do que pede ação na carteira: a data, o prazo como está escrito, para quem é, quem foi intimado e o
trecho. **O vencimento não é calculado: confira nos autos.**

| Onde | Como |
| --- | --- |
| Carteira | `GET /v1/intimacoes?dias=15`, com `etiqueta` e `oab`; MCP `intimacoes_com_prazo`; painel, **Novidades** e o início do cliente |
| Um processo | Ficha, síntese e `obter_processos`; `prazos` em cada publicação de `/andamentos` |
| Resumo do dia | "prazo escrito: 15 dias, para réu" |

## Busca dentro dos textos

Procura nas publicações, nos andamentos e nos textos dos arquivos, e mostra o trecho.

- API: `GET /v1/textos?q=penhora salário`. MCP: `buscar_processos(q=..., nos_textos=true)`. Painel: **procurar
  dentro dos textos**, em Processos.
- Todas as palavras no mesmo texto, sem acento. `"entre aspas"` é a expressão exata; `rescis*` é o começo.

## Processos ligados

A ficha mostra o recurso, a origem, o apenso, a carta e o cumprimento, com o último andamento de cada um. Quando a
ligação veio de um texto, e não da fonte, a ficha avisa e mostra o trecho.

## Texto dos PDFs

O texto é lido na máquina de quem captura e segue junto com a captura. Baixe de novo o `captura.py` do seu
servidor, porque ele mudou.

```bash
uv run captura.py importar pasta-dos-pdfs
```

```bash
uv run captura.py importar pasta-dos-pdfs --enviar --endereco s3://meu-bucket/autos
```

- O número do processo vem do nome do arquivo ou da pasta. O nome do arquivo diz a peça: `peticao_inicial.pdf`.
- `--endereco` guarda onde o PDF está. Sem ele, vai só o texto.
- PDF digitalizado sem texto é avisado: precisa de OCR antes.
- Coletor: imprima `{"entidade": "...", "pdf": "caminho.pdf", "peca": "documento", "nome": "Contestação"}`.

## Muda para quem consome

- A ficha ganhou `intimacoes` e `ligados`. Nenhum campo saiu.
- O texto de um arquivo pode ter até 1 milhão de caracteres (eram 50 mil). A leitura continua em pedaços.

## Atualização

- A migração 0018 roda sozinha ao subir. As fichas são relidas em segundo plano, e a busca e as intimações vão
  aparecendo conforme isso avança.
- O banco cresce com o índice da busca.
- Voltar à versão anterior: restaure o backup de antes da atualização junto com a imagem anterior.
