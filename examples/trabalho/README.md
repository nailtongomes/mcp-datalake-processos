# Responder as perguntas de um cliente

O cliente manda uma lista de processos e o que quer saber deles. O Datalake diz o que já tem, você responde o que falta na sua máquina e a
planilha sai pronta. Lista, perguntas, respostas e entregas ficam guardadas: o próximo pedido começa do que já existe.

| Arquivo | Para quê |
|---|---|
| [`trabalho.ipynb`](trabalho.ipynb) | O caminho todo no Jupyter |
| [`perguntas.json`](perguntas.json) | Três perguntas: uma para script, duas em sequência para IA |
| [`responder.py`](responder.py) | O script que responde a primeira |
| [`lista.csv`](lista.csv) | Uma lista inventada |

## Preparar

Precisa de um token de papel `ia` ou `curador`, ou de um agente com a permissão **operar**. Ligue a sua pasta de trabalho, uma vez; ele
pede o token e o guarda ali:

```bash
uv run https://datalake.exemplo.com/datalake.py ligar
```

## 1. Abrir

```bash
uv run .datalake/datalake.py trabalho abrir revisao_acme --lista lista.csv --perguntas perguntas.json --cliente Acme
```

Ele responde quantos processos estão em dia, quantos faltam capturar, quantas respostas já vieram de outros trabalhos e o próximo passo.
`uv run .datalake/datalake.py trabalho listar` mostra os trabalhos e as perguntas guardadas; no `perguntas.json`, a que já existe vai só pelo nome: `"houve_acordo"`.

Cada pergunta tem:

| Campo | O que é |
|---|---|
| `nome` | Vira a coluna: `houve_acordo` |
| `texto` | A pergunta, ou o prompt inteiro |
| `tipo` | `texto`, `sim_nao`, `numero`, `data` ou `opcao` (com `opcoes`) |
| `le` | O que precisa ser lido: `ficha`, `andamentos` (com as publicações), `publicacoes`, `inicial`, `documentos`. Se todas leem só `publicacoes`, só elas são capturadas |
| `usa` | Perguntas anteriores cuja resposta entra nesta. É a sequência de prompts |
| `na_ficha` | `true`: a resposta também vira anotação na ficha, e todo cliente que vê o processo a vê |

## 2. Buscar o que falta

```bash
uv run .datalake/datalake.py trabalho pedir revisao_acme
```

```bash
uv run .datalake/datalake.py capturar
```

O que você baixou logado (a capa em HTML e o PDF, com o número do processo no nome) entra assim, com os arquivos na pasta ligada:

```bash
uv run .datalake/datalake.py olhar
```

```bash
uv run .datalake/datalake.py enviar --confirmado
```

## 3. Responder

**Com script**, uma função por pergunta:

```bash
uv run .datalake/datalake.py trabalho rodar revisao_acme responder.py
```

**Com o Claude Code** ou outra IA que lê arquivos. Peça: “responda o trabalho revisao_acme”, com o MCP ligado, ou mostre a ela esta página.

```bash
uv run .datalake/datalake.py trabalho baixar revisao_acme
```

Em `trabalhos/revisao_acme/` ficam os textos, as `perguntas.json` e o `a-responder.jsonl`. A IA escreve `respostas.jsonl`, uma linha por pergunta:

```json
{"numero": "0000610-23.2024.8.19.0001", "pergunta": "pedido", "valor": "devolver os descontos", "trecho": "a frase copiada", "confianca": "alta"}
```

```bash
uv run .datalake/datalake.py trabalho enviar revisao_acme --fonte claude-code
```

Repita `baixar` e `enviar` até não sobrar nada: a pergunta que usa outra aparece depois que a outra é respondida.

**Com a IA que você paga por chamada**, no Jupyter: `t.responder(minha_llm)`. Veja o [caderno](trabalho.ipynb).

Várias perguntas leem a mesma peça? `t.responder(minha_llm, juntar=True)` faz todas numa chamada, e o texto do processo é pago uma vez. A
sequência de prompts (`usa`) continua separada. Antes, `t.comparar(minha_llm)` pergunta dos dois jeitos em três processos, sem gravar, e
mostra o que saiu diferente.

## 4. Entregar

```bash
uv run .datalake/datalake.py trabalho planilha revisao_acme --entregar
```

O Excel traz as respostas, o trecho que comprova cada uma e, da segunda vez em diante, o que mudou. A cópia fica no serviço:
`--entrega 1` devolve a primeira, igual ao que o cliente recebeu.

## Cópia integral

O PDF fica no seu armazenamento, e a ficha guarda o link. Ponha o número do processo no nome: `0801234-56.2024.8.20.0001.pdf` é a cópia
integral, e `0801234-56.2024.8.20.0001_inicial.pdf`, a petição inicial. A capa em HTML pode ficar na mesma pasta.

Copie a pasta ligada com a ferramenta que você já usa. Com o rclone:

```bash
rclone copy minha-pasta meu-storage:autos
```

Veja o que será registrado; nada é enviado ainda:

```bash
uv run .datalake/datalake.py olhar --endereco https://arquivos.exemplo.com/autos
```

```bash
uv run .datalake/datalake.py enviar
```

Ele mostra um dos links. Se abrir, envie:

```bash
uv run .datalake/datalake.py enviar --confirmado
```

O texto do PDF é lido na sua máquina e vai junto, para a IA responder sobre ele e para o próximo trabalho. Para mandar só o link, acrescente
`--so-link` ao `olhar`. Errou? `desfazer` tira o que foi. A planilha ganha **Cópia integral** e **Petição inicial**, que abrem com um clique.

- **Use link que não vence.** Assinatura temporária é retirada do endereço, porque é credencial.
- **Quem abre é o armazenamento que decide.** Se ele for público, use uma pasta de nome longo e sorteado: com o número do processo no nome,
  o endereço de um arquivo entrega o dos outros.

## Quando o cliente pede de novo

Abra com o mesmo nome. Só volta para a fila o que mudou: processo com captura nova, pergunta com outro texto, ou resposta que dependia de uma
que mudou. Em outro cliente, a mesma pergunta sobre o mesmo processo já vem respondida.

## Cuidados

- **Confiança baixa:** o trecho não foi encontrado no processo. Confira antes de entregar.
- **Resposta em branco e “não consta” são diferentes:** a primeira ainda não foi lida; a segunda foi, e o processo não diz.
- **Quem vê:** a equipe. O cliente recebe a planilha; nada aparece no acesso dele, nem no de outro, a não ser com `na_ficha`.
- `trabalhos/` tem dados reais e já nasce fora do Git.
