# Monitor do datalake (D-77)

Saber da queda antes do cliente. Duas opções, escolha uma.

## Uptime Kuma (open source, 5 minutos para subir)

Dois monitores do tipo **HTTP(s)**, intervalo de 60 s, 3 tentativas antes de alertar:

| Monitor | URL | Alerta quando |
|---|---|---|
| Vivo | `https://datalake.exemplo.com/ready` | não responde 200 (fora do ar ou migration pendente) |
| Saúde | `https://datalake.exemplo.com/v1/telemetria?falhar=true` | 503 (estado `critico`: fila parada, formato novo com muitos itens, robô parado...) |

Notificação: Telegram, e-mail ou WhatsApp (via n8n/Evolution), conforme o Kuma estiver
configurado. Com `DATALAKE_TELEMETRIA_PUBLICA=false`, adicione o cabeçalho
`Authorization: Bearer <token ia>` no monitor de saúde.

## n8n

Importe `n8n-monitor-datalake.json` (menu Workflows → Import from file), troque
`datalake.exemplo.com` e os e-mails, configure a credencial SMTP e ative. A cada 5 minutos
chama a telemetria; se não vier 200, manda o estado e a lista de melhorias.

## O que medir

- Tempo até saber de uma queda: menos de 5 minutos.
- Alertas falsos por semana: perto de zero (se não, aumente as tentativas, não o intervalo).
- Cada alerta `critico` deve virar uma melhoria resolvida na aba **Saúde** do painel.
