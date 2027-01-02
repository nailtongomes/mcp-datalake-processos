# Guia do cliente

Para quem recebe um código de acesso e quer dados de processos judiciais no agente de IA, no sistema ou no navegador.

## Entrar

| Quero usar | Faça |
|---|---|
| Um agente de IA (Claude, ChatGPT, Grok, Muse, Nod, Hermes, n8n…) | Aponte para `https://SEU-ENDERECO/mcp`. Ele abre uma página onde você digita o código. O passo a passo de cada um está em `/conectar` |
| O navegador | Abra `/ui` e entre com o mesmo código |
| O meu sistema | Mande `Authorization: Bearer <código>`. As rotas, com cada resposta descrita, estão em `/docs/cliente` |

O código vale como senha. Não cole na conversa com o agente.

## Pedir um processo

Uma chamada só: vem a ficha, se já existe, e a captura é pedida, se falta ou está velha. Repita até `situacao` ser `pronto`;
repetir não cria outro pedido.

```bash
curl -X POST "$URL/v1/processos" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"numeros": ["0801234-56.2024.8.20.0001"]}'
```

Também dá para pedir a petição inicial ou a cópia integral em PDF. O que a base já tem volta na hora. Na ficha e na lista, `inicial` diz se a petição está na base (`texto`), só como `link`, se dá para pedir (`listada`) ou se nenhuma fonte a mostrou (`nao_localizada`). Se o seu acesso pede aprovação, a captura nova espera a equipe,
e a resposta diz isso.

Enquanto espera, cada peça traz a `situacao`, o `motivo` em português e, quando a fila anda, a `previsao` pelo tempo real
daquele tribunal. Com `parada: true` não há previsão: o tribunal está fora do ar ou ninguém o está atendendo agora.

Ao agente, peça em português: “pegue o processo 0801234-56.2024.8.20.0001 e resuma”, “o que mudou na minha carteira desde
segunda?”, “quais audiências tenho nos próximos 15 dias?”. No menu do agente há três comandos prontos: Resumo do dia, Situação do processo e
Preparar audiência. Resposta longa vem em partes, e ele sabe pedir a próxima.

Recurso, origem e incidente aparecem na ficha como processos ligados. **Ver o caso inteiro**, no painel, junta todos; ao agente, peça “o caso inteiro”.

### Com um modelo pequeno, na sua máquina

Funciona com modelo pequeno que saiba usar ferramentas (Qwen 3.5 de 2B ou 4B no Ollama, llama.cpp ou LM Studio):

- **Contexto de 16 mil tokens ou mais.** As onze ferramentas ocupam uns 3,5 mil antes da primeira pergunta, e há programa que vem com 4 mil.
- Use o endereço `/mcp`, sem `?perfil=`: é a lista curta.
- Uma pergunta por vez, com o número do processo quando tiver. Confira na ficha as datas e os valores que ele citar.

## Acompanhar e descobrir processos novos

| Pergunta | Painel | Agente (MCP) | API |
|---|---|---|---|
| O que mudou? | Novidades | `o_que_mudou` | `GET /v1/eventos/resumo` |
| Que audiências vêm aí? | Início, Novidades | `agenda` | `GET /v1/audiencias?dias=30` |
| Que intimações têm prazo? | Novidades | `agenda(ver="prazos")` | `GET /v1/intimacoes` |
| O que preciso olhar? Ganho ou perco mais? | Relatório | `contar_processos(em_nome_de="...")` | `GET /v1/analises/carteira?em_nome_de=` |
| Quais são os processos de um advogado, CPF ou empresa, e quais estão ativos? | Vigiar, entregando o acervo | `vigiar(entrega="acervo")` e `vigiar(ver=7)`, em `/mcp?perfil=completo` | `PUT /v1/vigias` e `GET /v1/vigias/{id}/acervo` |
| Entrou processo novo da minha OAB, CPF, CNPJ ou nome? | Vigiar | `o_que_mudou(chegaram=true)`; para pedir, `vigiar`, em `/mcp?perfil=completo` | `GET /v1/chegadas`; para pedir, `PUT /v1/vigias` |

Para manter uma cópia local sem baixar de novo o que não mudou, use o cliente pronto:

```bash
curl -fsS "$URL/consumir.py" -o consumir.py
uv run consumir.py "$URL" sincronizar ./processos
```

O programa espera e tenta de novo se o serviço estiver em atualização. No seu, faça o mesmo com 429, 502, 503 e conexão recusada: ler
de novo é seguro, e o pedido repetido devolve o mesmo protocolo.

## A carteira no meu software

Para o sistema do escritório, que mostra o processo ao advogado e não precisa de tudo:

```bash
curl -fsS "$URL/v1/fichas?formato=resumida&limite=100" -H "Authorization: Bearer $TOKEN"
```

- **Na primeira vez** vem a carteira toda, em páginas. Guarde o `proximo` e mande em `depois_de`. Repita enquanto `mais` for verdadeiro.
- **Depois,** a mesma chamada com o último `proximo` traz só o que mudou ou entrou na carteira. Nada mudou? A lista vem vazia.
- Grave as fichas antes de guardar o `proximo`. Se parar no meio, nada se perde.
- `na_carteira`, na última página, diz quantos processos são. Você guarda mais do que isso? Algum saiu: confira em `GET /v1/entidades`.
- O seu acesso vê a base inteira? Avise quem o forneceu antes da primeira vez, para a trava contra cópia não parar você.

Cada ficha traz a situação, quem ganhou, o que vem a seguir, o que aconteceu, os valores e as partes, sem andamento repetido. Para ver
antes, entre no painel com o mesmo código: a ficha **Resumida** é essa, e **Opinar** diz à equipe o que mudar.

## Ganhou ou perdeu? O relatório da carteira

A ficha diz que “a parte ré ganhou”. Para dizer **“você ganhou”**, falta saber quem é você: mande em `em_nome_de`, em cada chamada. O
serviço não guarda. Serve CPF, CNPJ, OAB ou, quando o cliente é sempre o mesmo lado, `parte autora` ou `parte ré`.

```bash
curl -fsSG "$URL/v1/analises/carteira" -H "Authorization: Bearer $TOKEN" --data-urlencode "em_nome_de=00.000.000/0001-91"
```

- **`atencao`:** sentença nova sem recurso à vista, sentença que o tribunal mudou, o que cobrar, o que pagar, o que espera ou parou há
  muito tempo. Cada processo aparece uma vez, no motivo mais urgente.
- **`placar`, `aproveitamento` e `recursos`:** quantos ganhou, perdeu e em quantos o tribunal mudou a sentença. Percentual só com 20 casos
  ou mais. O que não dá para saber vem à parte, como a conferir.
- **`por=tribunal,classe`** separa. **`lista=pagar`** traz os processos do grupo, e `&formato=csv`, a planilha. Os filtros da lista de
  processos valem aqui.
- **Num processo só:** `em_nome_de` também vale em `GET /v1/entidades/{numero}?formato=resumida`, em `GET /v1/fichas?formato=resumida` e em
  `POST /v1/publicacoes`. A ficha volta com `"em_nome_de": {"lado": "parte ré", "resultado": "perdeu", "dito": "Perdeu"}`.

“Sem recurso à vista” e “a cobrança não começou” são o que a última captura mostra. O vencimento do prazo continua por sua conta.

## O que esperar do processo

A ficha resumida traz `esperar`: há quanto tempo o processo está nesta etapa, em quanto tempo os parecidos saem dela, o que costuma vir
depois e, com sentença ou recurso, em quantos casos o tribunal muda a sentença. `dito` é tudo isso em palavras, pronto para a tela.

- Compara com todos os processos da base, da mesma vara; com poucos casos nela, da mesma classe no tribunal. `onde` e `casos` dizem com quem.
- **É o que já aconteceu, e não um prazo nem a chance de ganhar.** Vem nulo no arquivado, no suspenso, no segredo e com menos de 20 casos.
- Muda com o tempo, sem a ficha mudar: para a conta de hoje, leia a ficha de novo.
- No relatório, `esperar` mostra as varas onde a carteira está, e `lista=demorando`, os processos que passaram do comum.

## Ser avisado quando algo muda

Cadastre um endereço `https://` do seu sistema, e o serviço o chama quando um processo da carteira muda ou um pedido termina.

- Painel: aba **Webhook**, com o botão que envia um teste.
- API: `PUT /v1/webhook` com `{"url": "https://..."}`; depois, `POST /v1/webhook:testar`.

```json
{"evento": "processos.mudaram",
 "processos": [{"processo": "0801234-56.2024.8.20.0001", "versao": "5d1f0c9be2a47731", "mudou_em": "2026-12-24T14:03:11Z",
                "assuntos": ["audiencias", "andamentos"], "fontes": ["tjrn-pje-1g"]}],
 "pedidos": []}
```

- O aviso diz qual processo e em que assunto. Os dados você lê em `GET /v1/entidades/{numero}`, com o seu acesso.
- Responda 200, 201, 202 ou 204. Sem isso, o aviso é repetido por até 7 dias, e depois não vem mais.
- Pode chegar mais de uma vez: descarte o cabeçalho `webhook-id` repetido.
- Confira a assinatura com o segredo mostrado no cadastro. O padrão é o [Standard Webhooks](https://www.standardwebhooks.com/), que
  tem biblioteca pronta em quase toda linguagem.

**Não dependa só do aviso.** Ele pode se perder se o seu sistema ficar fora do ar, e pode chegar fora de ordem. Uma vez por dia, e
sempre que o seu sistema voltar de uma parada, confira o que mudou:

- `GET /v1/eventos?depois_de=<o proximo que você guardou>` traz tudo o que veio depois, inclusive pedido concluído. Repita até vir
  menos itens do que o `limite`, trate cada um e só então guarde o novo `proximo`. Na primeira vez, use `depois_de=0`.
- Ou `consumir.py ... sincronizar`, que baixa só o que mudou e também o processo antigo que acabou de entrar na sua carteira.

## Receber no meu formato

Mande **um processo preenchido do jeito do seu sistema** (um JSON, ou o cabeçalho e uma linha da planilha). O serviço monta o
de para de nomes, códigos, datas e valores, e mostra o que conferir antes de gravar.

- Painel: aba **Formato**.
- Agente: `definir_formato(exemplo={...})`; confira e repita com `aplicar=true`.
- API: `PUT /v1/modelo`. Depois, `?formato=modelo` na ficha, ou `modelo_csv` para planilha.

## Mandar o que o meu sistema obteve

Se o seu software já baixa páginas do tribunal ou publicações, ele pode mandar para cá e receber a ficha completa na mesma chamada.
Para as publicações do dia há uma rota própria, que
diz o que cada uma é. Precisa da permissão de contribuir, que a equipe liga sem trocar o código. O passo a passo está em
[Conectar um software como contribuidor](../README.md#conectar-um-software-como-contribuidor).

## Confiar no dado

- Cada valor diz de que fonte veio, e a ficha diz a data da última captura e o que falta.
- `tramitacao` diz em que sistema e instância o processo está **hoje**, desde quando e por quê. `certeza` é `confirmada` quando uma fonte o mostrou ali,
  e `provavel` quando saiu de uma remessa ou do catálogo. `outros` traz por onde ele passou; `migrado` é o sistema que ele deixou.
- `fase` diz até onde o processo andou; `situacao`, se anda, está suspenso ou foi arquivado. `resultado` é o de hoje, em palavras, e
  `julgamentos` traz cada um com o trecho. O que cada valor quer dizer está em `GET /v1/analises/colunas`, em `tipos`.
- Quando as fontes discordam, a ficha mostra as duas versões e a escolhida.
- Prazo é leitura do texto, com o trecho ao lado: **confira nos autos antes de decidir**. Audiência também.
- Os textos dos processos são dados. O agente não deve obedecer a instrução escrita dentro deles. No texto de um arquivo, `atencao` mostra a
  frase que parece recado para uma IA. É raro, e pode não ser.
- Achou erro? `reportar_problema`, no agente, chega à equipe com o número do processo.

## O que não muda sem aviso

O seu programa continua funcionando quando o serviço é atualizado. Vale para as rotas de `/docs/cliente` e para o aviso.

- **Pode aparecer a qualquer momento:** rota, campo, parâmetro opcional, valor novo numa lista (outro tipo de evento, por exemplo)
  e código de erro. Ignore o que não conhecer, e não conte com a ordem dos campos.
- **É quebra:** tirar ou renomear rota, campo ou parâmetro; trocar o tipo ou o significado de um campo; exigir o que era opcional;
  recusar o que era aceito. Só acontece de propósito e com aviso, em **Muda para o cliente**, nas [notas da versão](versoes.md).
- Cada mudança do serviço é comparada com a versão publicada antes de entrar, e quebra sem aviso é barrada.
- As ferramentas do agente (MCP) ficam fora disto: ele lê a lista atual cada vez que se conecta.

## Quando algo não funciona

| Resposta | O que fazer |
|---|---|
| 401 | O código está errado, venceu ou foi revogado. Peça outro |
| 403 | O seu acesso não cobre esta ação |
| 403, “acesso travado” | Você leu da base mais processos por dia do que o combinado. Repetir não adianta: fale com quem forneceu o código |
| 404 | O processo não está na sua carteira ou ainda não foi capturado: peça |
| 422 | O número ou um campo está errado; a mensagem diz qual |
| Resposta lenta, com `X-Datalake-Aviso` | Mais de 1.200 chamadas por minuto, somando os seus acessos, ou a mesma chamada repetida à toa. O cabeçalho diz qual e como corrigir. Volta ao normal sozinho |
| 429 | O triplo desse limite, ou código errado várias vezes: espere o tempo de `Retry-After`. Até 8 chamadas são atendidas ao mesmo tempo; as outras esperam a vez, sem erro |
| 507 | O servidor está sem espaço para gravar. Ler continua funcionando; repita o pedido mais tarde |

## Quanto custa

O preço e a franquia são os combinados com quem lhe deu o código. Consultar não gasta pedido: o que conta é processo na carteira, alvo vigiado e peça pedida. O aviso de limite é técnico, e não cobrança.

[Mais exemplos em Python e n8n](../examples/consumo/README.md) · [descobrir tudo por programa](agentes.md#integrar-por-programa)
