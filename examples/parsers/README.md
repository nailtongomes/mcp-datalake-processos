# Usar os parsers no seu computador

O Datalake guarda o parser em uso de cada sistema. Aqui você o baixa, lê PJe, eproc, Jus.br, DJEN e DataJud na sua máquina, melhora e devolve.
Nada do que você lê é enviado nem gravado no serviço.

| Arquivo | Para quê |
|---|---|
| [`ler_e_melhorar.ipynb`](ler_e_melhorar.ipynb) | O caminho todo no Jupyter: ler, comparar e propor |
| [`capturas/`](capturas) | Páginas inventadas, para experimentar |

## Preparar

Precisa de um token de papel `ia`, ou de um agente com a permissão **propor**. Ligue a sua pasta de trabalho, uma vez; ele pede o token e o guarda ali:

```bash
uv run https://datalake.exemplo.com/datalake.py ligar
```

No Jupyter, instale antes `httpx`, `selectolax` e `jsonschema`. No terminal, o [uv](https://docs.astral.sh/uv/) instala sozinho.

## Ler

O que há para cada sistema, e quanto cada parser acerta:

```bash
uv run .datalake/datalake.py parsers lista
```

Um arquivo, ou uma pasta inteira (um JSON por linha):

```bash
uv run .datalake/datalake.py parsers ler capturas/
```

No Python:

```python
import sys

sys.path.insert(0, ".datalake")
from parsers import Parsers

p = Parsers()  # baixa só o que mudou; sem rede, usa a cópia que tem
p.ler("pagina.html")  # {parser, versao, tipo, dados, erro}
p.ler(resposta.text)  # a página que você acabou de capturar
p.ler_pasta("capturas/")  # uma linha por arquivo; DataFrame, se houver pandas
```

Quem lê é escolhido pelo conteúdo, como no serviço. Se mais de um serve e você quer outro, diga o tipo: `p.ler(pagina, "publicacao")`.

## Melhorar e devolver

```bash
uv run .datalake/datalake.py parsers copiar eproc_captura_html
```

Mude o arquivo e aumente `VERSAO`. Compare nos seus arquivos, quantas vezes precisar:

```bash
uv run .datalake/datalake.py parsers comparar eproc_captura_html eproc_captura_html.py capturas/
```

```bash
uv run .datalake/datalake.py parsers propor eproc_captura_html eproc_captura_html.py capturas/ --motivo "lê a comarca no layout novo"
```

- **O que vai:** o código, o motivo e a contagem dos campos que ganhou, perdeu ou mudou. Nunca os arquivos.
- **Perdeu campo?** Não envia, a não ser com `--assim-mesmo`.
- **Quem decide:** o serviço testa de novo com os casos dele, e o curador aprova no painel. Vale na hora, sem atualizar o servidor.

## Sistema que ninguém lê ainda

`lista` e `consultar_script`, no MCP, dizem os que faltam. Escreva o parser com `TIPO`, `VERSAO`, `reconhece(item)` e `extrai(item)`
([contrato](../../docs/desenvolver.md#contrato-de-um-script)), com o sistema no nome: `esaj_capa_html`. O primeiro precisa de um caso de teste,
que é o único arquivo que vai junto. Troque antes nomes, CPF, CNPJ e OAB:

```bash
uv run .datalake/datalake.py parsers propor esaj_capa_html esaj_capa_html.py capturas/ --motivo "primeira capa do e-SAJ" --exemplo exemplo_anonimo.html
```

## Pela sua IA

Com o MCP ligado, peça: “me dê o script do eproc e leia esta pasta aqui na minha máquina”. Ela chama `consultar_script(sistema="eproc")`, que
traz este caminho. Para consertar o que o serviço recebeu e não entendeu, veja [agentes.md](../../docs/agentes.md#consertar-um-parser).
