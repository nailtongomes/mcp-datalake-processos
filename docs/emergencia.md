# Emergência: o serviço caiu ou está estranho

Para ler com pressa. Os comandos rodam no servidor, em `/opt/datalake/deploy`. Nada aqui apaga dado. Errou um clique no painel, e o serviço está bem?
Veja [Errei, e agora?](sucessor.md#errei-e-agora).

## O servidor caiu: o que fazer, nesta ordem

1. **Abra `https://SEU-ENDERECO/ready`.** Respondeu 200? O serviço está no ar, e o problema é outro: veja as seções abaixo.
2. **Espere dois minutos.** Serviço travado sai e volta sozinho. Cliente e robô tentam de novo, e nada do que já foi recebido se perde.
3. **Veja se ele está de pé e o que diz:**

```bash
docker compose -f compose.producao.yaml ps
docker compose -f compose.producao.yaml logs --tail 100 datalake
```

| O que apareceu | O que fazer |
|---|---|
| O comando nem responde, ou o SSH não entra | É a hospedagem. Reinicie a máquina pelo painel dela |
| `Up`, mas o endereço não abre | É o domínio, o Caddy ou o túnel, e não o datalake. Reinicie quem atende o endereço |
| `Exited`, e o log reclama da configuração | `docker compose -f compose.producao.yaml run --rm datalake verificar-config` diz a linha e o valor aceito |
| O log diz que a base sumiu ou está com defeito | [Restaurar](curador.md#restaurar) a última cópia boa. É o último recurso: o que chegou depois dela se perde |
| “Sem espaço” ou `no space left` | [Disco cheio](#disco-cheio) |
| Nada disso | `docker compose -f compose.producao.yaml up -d`, e mande as últimas linhas do log à IA de desenvolvimento |

## Disco cheio

O serviço para de gravar, continua respondendo e volta sozinho quando houver espaço. Veja quem ocupa e tire o que o Docker não usa mais:

```bash
df -h
docker system df
docker image prune
```

**Não apague** o volume `datalake_datalake-data`: a base e as cópias estão lá. Ainda falta espaço? Aumente o disco na hospedagem. O banco cresceu depois de
muita coisa apagada? `datalake compactar` o encolhe, e pede espaço livre para isso.

## O servidor está lento

Abra **Operação › Saúde**: os seis sinais dizem se é leitura, fila ou máquina, e a lista diz que programa repete chamada à toa. Um cliente lento sozinho passou
do limite dele, e volta ao normal sem ninguém mexer. Logo depois de uma atualização, as fichas são refeitas em segundo plano: espere acabar.

## A versão nova deu problema: voltar à versão anterior

Na hora da troca, o `atualizar.sh` volta sozinho. Notou depois, até dias depois? O que chegou nesse tempo vai junto:

```bash
/opt/datalake/deploy/voltar.sh 0.54.0
```

Para não passar por isso, atualize com [`--ensaiar`](curador.md#atualizar).

## Um código de acesso vazou: trocar

**Clientes › Acessos › Revogar**, e crie outro. Para na hora. Se é um código do `.env` (curador, IA ou robô), troque a linha e suba de novo com `up -d`: os outros
continuam valendo. Depois veja na **Auditoria** o que ele fez.

## Uma fonte parou, ou o token dela venceu

A fila espera, sem se perder. Tribunal fora do ar volta sozinho. Login ou token vencido pede que alguém renove na máquina que captura e clique em **retomar**, em **Hoje**.

## Saber da queda antes do cliente

Um monitor de fora, grátis, avisa no WhatsApp, no Telegram ou por e-mail. Aponte para `/ready` e para `/v1/telemetria?falhar=true`: o [passo a passo](../examples/monitor/README.md)
leva cinco minutos. O serviço avisa do resto com `DATALAKE_AVISO_URL`, e uma IA pode [cuidar da saúde dele](curador.md#a-ia-que-cuida-do-serviço-d-367), mas
nenhum dos dois consegue avisar que o servidor inteiro caiu.
