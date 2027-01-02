# Consultar as fontes e enviar ao Datalake

O Datalake guarda os scripts que sabem consultar cada fonte: DataJud, DJEN e as suas, como a API do CNJ e a do Jus.br. Ele não os executa: rodam numa máquina
sua, com as suas credenciais. Os da API privada ficam só no seu banco, e quem não é da equipe não vê nem que existem.

## Um job com as fontes escolhidas

Basta o [uv](https://docs.astral.sh/uv/), ou um Python que já tenha as bibliotecas dos scripts. O programa vem pela URL do seu Datalake, e baixa de lá os scripts **em uso**. Melhorou um script e aprovou? O job da próxima noite já roda o novo.

Copie [`coleta.env.exemplo`](coleta.env.exemplo) para `coleta.env` e preencha.

Veja o que ele faria, sem consultar nada:

```bash
uv run --env-file coleta.env https://SEU-DATALAKE/captura.py consultar --conferir
```

Rode:

```bash
uv run --env-file coleta.env https://SEU-DATALAKE/captura.py consultar
```

| Variável | O que diz |
|---|---|
| `DATALAKE_URL`, `DATALAKE_TOKEN` | o endereço e o token. Basta o papel `robo`, ou um agente com a permissão de atender pedidos |
| `DATALAKE_FONTES` | os coletores, na ordem: `djen,apicnj,jusbr,datajud`. Vazio: todos os que consultam por número |
| `DATALAKE_PROCESSOS` | os números, ou o caminho de um arquivo com eles |
| `DATALAKE_ETIQUETA` | em vez dos números, os processos desta etiqueta |
| `DATALAKE_DIAS` | da etiqueta, só o que não foi visto nestes dias |
| `DATALAKE_PECAS` | peças a pedir junto, como `peticao_inicial`. Vale para os coletores que as oferecem |
| as da sua API | as que o script lê. Sem nenhuma delas, a fonte fica de fora, com aviso |

O que esperar:

- **Um por um.** Cada processo passa em cada fonte, e o que chega é entregue antes da consulta seguinte. Se cair no meio, o que já veio está no Datalake.
- **Rodar de novo é seguro.** A mesma consulta nas 12 horas seguintes sai do disco (`capturas/`), e captura igual não duplica. Para consultar outra vez, `--novo`.
- **Fonte fora do ar** descansa depois de 3 falhas seguidas, e as outras continuam. O comando termina com erro, para o agendador avisar.
- **Ritmo:** até 60 consultas por minuto em cada fonte. Mude com `--por-minuto`.

Todo dia, às 2h17, no `crontab`:

```text
17 2 * * * cd /opt/coleta && uv run --env-file coleta.env https://SEU-DATALAKE/captura.py consultar >> coleta.log 2>&1
```

Ou num contêiner, com [`compose.yaml`](compose.yaml), que repete a cada 24 horas:

```bash
docker compose up -d
```

O DJEN só responde a acesso a partir do Brasil.

## No shutup-and-run

O [shutup-and-run](https://github.com/nailtongomes/shutup-and-run) roda o mesmo programa num dos seus servidores, sem instalar nada. O pedido está em
[`shutup-and-run.json`](shutup-and-run.json): troque o endereço, o token e os processos.

```bash
curl -sS https://SEU-PAINEL/api/run -H "Authorization: Bearer $RUN_KEY" -H 'Content-Type: application/json' -d @shutup-and-run.json
```

- **Pela sua IA,** ligada aos dois: *“pegue no Datalake o coletor `djen` e rode no shutup-and-run para estes processos”*. No Datalake, `coletores(nome="djen")` já traz o pedido montado;
  no outro, ela usa `run_script`. Os valores entre `<>` quem põe é você.
- **Cada pedido dura até 1 hora.** Muitos processos? Use `DATALAKE_ETIQUETA` com `DATALAKE_DIAS`: a rodada seguinte só pega o que faltou.
- **Um pedido, um nome.** Com `job_key`, repetir o pedido em 24 horas não roda outra vez.
- **DJEN e outras fontes só do Brasil:** acrescente `"where": "br"`, se essa é a etiqueta do seu servidor que fica aqui.
- **Todo dia:** crie lá uma repetição com a imagem do uv e os segredos em **Valores**. O pedido avulso não lê os **Valores**: o segredo vai no próprio pedido.
- O token pode ser o de papel `robo`, que entrega capturas e não lê ficha.

## Pedir à sua IA um script melhor

Ligue a IA ao MCP do Datalake com um acesso que tenha a permissão de propor. Um pedido que funciona:

> Pegue no Datalake o coletor `apicnj`, rode com este processo e veja o que a API devolve e o script não traz. Melhore, teste e devolva com `salvar_coletor`, com a saída em `amostra`.

O caminho dela:

1. `coletores(nome="apicnj")` traz o código em uso, as versões e o roteiro. Para uma API nova, começa de `modelo_privado`.
2. Ela roda na sua máquina, e a credencial vem do ambiente. Código com senha dentro é recusado.
3. `salvar_coletor` guarda a versão nova como rascunho.
4. Ela já pode usar o rascunho, dizendo a versão. Os outros robôs seguem na versão aprovada:

```bash
uv run .datalake/datalake.py coletar apicnj@4 0801234-12.2024.8.20.0001 --enviar
```

5. Em **Scripts > Coletores**, você vê o que mudou no código e quantas capturas daquela versão o Datalake entendeu. Aprova ou recusa. As cinco últimas ficam
   guardadas, para voltar.

A aprovação existe porque o script roda ao lado das suas credenciais, inclusive no job da noite.

## O que um coletor precisa fazer

Receber números de processo e escrever uma linha em JSON por captura:

```json
{"fonte": "apicnj", "entidade": "0801234-12.2024.8.20.0001", "tipo": "captura", "conteudo": {}}
```

Em `conteudo` vai a resposta como veio: quem a entende é o parser. No Datalake, o campo **comando** diz como rodar: `uv run apicnj.py {numero}`, ou `{numeros}` para vários de uma vez.

### Procurar por pessoa

O campo **buscas** diz o comando de cada busca, com `{valor}` e, se servir, `{desde}`. A API do CNJ separa a parte de quem a representa, e aqui também:

| Busca | De quem é | No programa |
|---|---|---|
| `cpf`, `cnpj`, `nome` | da parte | `--cpf`, `--cnpj`, `--nome` |
| `cpf_representante`, `nome_representante` | do advogado ou outro representante | `--cpf-representante`, `--nome-representante` |
| `oab` | sempre do advogado | `--oab` |

```json
{"cpf": "uv run apicnj.py --cpf-parte {valor}", "cpf_representante": "uv run apicnj.py --cpf-representante {valor}"}
```

Na vigia, escreva `representante:` antes do CPF ou do nome do advogado. Sem isso, é da parte.

### Dizer o acervo

Na vigia de acervo, o comando vai sem `--desde`, para trazer a lista inteira. O programa procura a situação na resposta: `situacaoAtual` ou `situacao`, a baixa no último
movimento e a marca `ativo` da tramitação. A sua fonte usa outro nome? Ponha `situacao` e `ultimo_movimento` na própria linha:

```json
{"fonte": "apicnj", "entidade": "0801234-12.2024.8.20.0001", "tipo": "captura", "situacao": "Baixado", "ultimo_movimento": "2026-12-01", "conteudo": {}}
```

Parou no meio? Termine com código diferente de zero: o que veio é guardado, e a busca continua por fazer.

Para rodar só as buscas, na mão ou pelo cron da sua máquina:

```bash
uv run .datalake/datalake.py capturar --buscas
```

```cron
17 6 * * 1-5  cd /home/voce/pasta-ligada && uv run .datalake/datalake.py capturar --buscas >> buscas.log 2>&1
```

O cron pode passar todo dia: só roda o que venceu. Fonte com token de poucas horas não serve para a madrugada: renove e rode na hora.

### Entregar uma peça

Ponha `{pecas}` no comando para receber as que foram pedidas: `uv run apicnj.py {numero} --pecas {pecas}`. Sem pedido, a opção não vai. Os pedidos do mesmo processo
chegam juntos: `--pecas capa,peticao_inicial`.

```bash
uv run .datalake/datalake.py coletar apicnj 0801234-12.2024.8.20.0001 --pecas peticao_inicial --enviar
```

Quando a ficha já sabe qual documento é a inicial, `{documento}` leva o id e o script não consulta o processo de novo: `uv run apicnj.py {numero} --pecas {pecas} --documento {documento}`.
Sem o id, a opção não vai.

Se o script oferece mais de uma forma, `--pecas peticao_inicial:pdf` chega a ele como foi escrito.

A peça sai numa linha própria. O texto de PDF e de HTML é lido na sua máquina:

```json
{"entidade": "0801234-12.2024.8.20.0001", "peca": "peticao_inicial", "documento": "77", "pdf": "baixados/77.pdf", "link": "s3://autos/77.pdf"}
{"entidade": "0801234-12.2024.8.20.0001", "peca": "peticao_inicial", "documento": "77", "html": "baixados/77.html"}
{"entidade": "0801234-12.2024.8.20.0001", "peca": "peticao_inicial", "documento": "77", "texto": "Excelentíssimo Senhor…"}
```

- **O Datalake guarda o texto e o `link`, nunca o arquivo.** O arquivo fica onde o script o salvou.
- `documento` é o id no tribunal: a ficha passa a dizer que aquele foi lido como inicial.
- Se a fonte manda HTML num arquivo `.pdf`, ou o contrário, vale o que está dentro.
- Se a fonte já entrega o texto, prefira o `texto`: não baixa nada.
