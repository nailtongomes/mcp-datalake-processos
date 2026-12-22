# Versão 0.14.0 • Capturar com um comando, backup fora da VPS

Decisões: D-134 a D-139.

## Capturar

Baixe uma vez, ao lado do seu `.env` com `DATALAKE_URL` e `DATALAKE_TOKEN`:

```bash
curl -O https://SEU_ENDERECO/captura.py
```

```bash
uv run captura.py
```

Ele busca o que falta, baixa os scripts em uso, roda com o seu IP e entrega. Cada captura fica no disco
antes de ser enviada: se cair no meio, rode de novo e ele continua.

| Quero | Como |
| --- | --- |
| Ver o que ele faria | `uv run captura.py --conferir` |
| Repetir a cada hora | `uv run captura.py --repetir 60` |
| Trazer o que já tenho numa pasta | `uv run captura.py importar PASTA`, e depois `--enviar` |
| Usar no Jupyter | `from captura import coletar, entregar` |

## Vigiar

Em **Vigias**, no painel, ou com `vigiar`, no MCP: cadastre uma OAB, um CPF, um CNPJ ou um nome. A busca
entra na lista do que falta, e cada processo achado ganha a etiqueta. Processo novo entra só com o número e
a origem, sem ser enriquecido.

O coletor padrão `djen` busca por OAB e por nome. **Nenhum coletor padrão busca por CPF ou CNPJ:** para
isso, salve um seu com o comando de busca.

## Ler

- **DataJud** agora tem parser: classe, assuntos, órgão e andamentos entram na ficha. Ele não traz partes
  nem valor, então não fecha sozinho um pedido de capa.
- **Síntese:** `formato=sintese` traz o processo em poucas linhas, com a fonte de cada uma.

## Backup fora da VPS

Cópia diária cifrada no Cloudflare R2 ou em outro S3, com teste semanal de que ela abre. O passo a passo está no
README, em **Backup fora da VPS**. São cinco valores no `.env`. Guarde a senha da cifra também fora da
VPS: sem ela a cópia não abre.

## Desenvolver

`datalake amostras promover NOME` traz para o repositório um parser aprovado na produção, com casos de
teste anonimizados.

## Atualização

- Há uma migração (`0015`), rápida: cria a tabela das vigias e acrescenta uma coluna opcional aos
  coletores. Ela roda ao subir. Faça o backup antes.
- O coletor `djen` mudou (versão 3). Quem usa `captura.py` recebe sozinho; quem baixou à mão baixa de novo. Se
  você salvou o seu próprio `djen`, é ele que vale: para atender vigias, preencha nele o comando de busca.
- Voltar à versão anterior: restaure o backup junto com a imagem anterior.
