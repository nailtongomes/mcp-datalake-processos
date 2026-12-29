#!/usr/bin/env bash
# Atualiza a VPS numa vez (D-44). Rode à mão, quando quiser trocar de versão:
#   /opt/datalake/deploy/atualizar.sh
# A produção não se atualiza sozinha (D-224): não ponha no cron.
#
# Se o GHCR tem imagem nova: backup consistente -> confere o disco -> troca a imagem -> espera
# /ready e o smoke. A versão que muda o banco trabalha numa cópia (D-294), e o script espera
# enquanto ela anda, o tempo que for. Parada por 3 minutos sem ficar pronta: volta a imagem
# anterior, e o banco do backup se ele chegou a mudar. Só faz algo quando a imagem muda.
set -euo pipefail

cd "$(dirname "$0")"
exec 9>/tmp/datalake-atualizar.lock
flock -n 9 || exit 0

COMPOSE=(docker compose -f compose.producao.yaml)
SERVICO=datalake
IMAGEM="ghcr.io/nailtongomes/mcp-datalake-processos:${DATALAKE_TAG:-latest}"
URL_READY="http://127.0.0.1:8080/ready"
log() { echo "$(date -u +%FT%TZ) $*"; }

esperar_pronto() {
  local parado=0 etapa antes="" id
  id=$("${COMPOSE[@]}" ps -aq "$SERVICO" | head -n 1)
  while [ "$parado" -lt 36 ]; do
    if curl -fsS -m 4 "$URL_READY" >/dev/null 2>&1; then
      # Pronto não basta: o smoke (D-77) chama painel, SQL, MCP e receitas, sem gravar nada.
      if "${COMPOSE[@]}" exec -T "$SERVICO" datalake smoke; then return 0; fi
      log "smoke falhou"
      return 1
    fi
    if etapa=$("${COMPOSE[@]}" exec -T "$SERVICO" datalake migrate --andamento 2>/dev/null); then
      [ "$etapa" = "$antes" ] || log "banco: $etapa"
      antes=$etapa
      parado=0
    else
      parado=$((parado + 1))
      # Quem cai cinco vezes ao subir não vai subir: a volta não precisa esperar os 3 minutos.
      if [ "$(docker inspect -f '{{.RestartCount}}' "$id" 2>/dev/null || echo 0)" -ge 5 ]; then
        log "caiu cinco vezes ao subir"
        return 1
      fi
    fi
    sleep 5
  done
  return 1
}

container=$("${COMPOSE[@]}" ps -q "$SERVICO" || true)
if [ -z "$container" ]; then
  log "serviço não está rodando; subindo"
  "${COMPOSE[@]}" up -d
  exit 0
fi
atual=$(docker inspect -f '{{.Image}}' "$container")

"${COMPOSE[@]}" pull -q "$SERVICO"
nova=$(docker image inspect -f '{{.Id}}' "$IMAGEM")
if [ "$atual" = "$nova" ]; then
  log "já está na versão mais nova"
  exit 0
fi
RECUSADA=.imagem-recusada
if [ -f "$RECUSADA" ] && [ "$(cat "$RECUSADA")" = "$nova" ]; then
  docker tag "$atual" "$IMAGEM"  # mantém a versão boa até sair outra imagem
  log "esta imagem já falhou aqui; espere sair outra (ou apague deploy/$RECUSADA para tentar de novo)"
  exit 0
fi

log "imagem nova: ${nova:7:12} (atual ${atual:7:12}); backup antes de trocar"
arquivo=$("${COMPOSE[@]}" exec -T "$SERVICO" datalake backup --motivo atualizacao | tail -n 1)
log "backup: $arquivo"
# A imagem nova diz se vai mudar o banco e se a cópia cabe no disco, com a produção ainda no ar.
cabe=0
"${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" migrate --conferir || cabe=$?
if [ "$cabe" = 3 ]; then
  docker tag "$atual" "$IMAGEM"
  log "nada foi trocado: resolva o que está acima e rode de novo"
  exit 1
fi
docker tag "$atual" datalake:anterior

"${COMPOSE[@]}" up -d "$SERVICO"
if esperar_pronto; then
  log "versão nova pronta"
  docker image prune -f >/dev/null
  exit 0
fi

log "versão nova não ficou pronta: voltando"
"${COMPOSE[@]}" logs --tail 80 "$SERVICO" || true
echo "$nova" > "$RECUSADA"
"${COMPOSE[@]}" stop "$SERVICO"
# Ainda há o que mudar? Então o banco é o de antes, com tudo o que chegou depois do backup.
banco=$("${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" migrate --conferir 2>/dev/null | tail -n 1) || true
docker tag datalake:anterior "$IMAGEM"
if [ "$banco" = muda ]; then
  log "o banco não foi tocado: volta só a imagem"
else
  # Sem a pergunta. A versão anterior pode ser de antes do --sim: aí vale a chamada antiga.
  "${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" restaurar --sim "$arquivo" ||
    "${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" restaurar "$arquivo"
fi
"${COMPOSE[@]}" up -d "$SERVICO"
if esperar_pronto; then
  log "voltou para a versão anterior; esta imagem fica recusada até sair outra"
else
  log "ATENÇÃO: nem a versão anterior ficou pronta; intervenção manual"
  exit 1
fi
