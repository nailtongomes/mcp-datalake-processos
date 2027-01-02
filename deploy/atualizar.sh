#!/usr/bin/env bash
# Atualiza a VPS numa vez (D-44). Rode à mão, quando quiser trocar de versão:
#   /opt/datalake/deploy/atualizar.sh
#   /opt/datalake/deploy/atualizar.sh --ensaiar   (antes de trocar, testa numa cópia da base; D-368)
# A produção não se atualiza sozinha (D-224): não ponha no cron.
#
# Se o GHCR tem imagem nova: backup consistente -> confere o disco -> troca a imagem -> espera
# /ready e o smoke. A versão que muda o banco trabalha numa cópia (D-294), e o script espera
# enquanto ela anda, o tempo que for. Parada por 3 minutos sem ficar pronta: volta a imagem
# anterior, e o banco ao formato dela, com o que chegou nesse meio tempo. Só faz algo quando a
# imagem muda. Notou um problema dias depois? voltar.sh.
set -euo pipefail

ensaiar=nao
case "${1:-}" in
  "") ;;
  --ensaiar) ensaiar=sim ;;
  *) echo "opção desconhecida: $1 (a única é --ensaiar)" >&2; exit 2 ;;
esac

cd "$(dirname "$0")"
exec 9>/tmp/datalake-atualizar.lock
flock -n 9 || exit 0

. ./comum.sh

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
if [ "$ensaiar" = sim ]; then
  log "ensaio da versão nova numa cópia da base; a produção continua no ar"
  # Ela para se alguma ficha perder dado ou se o ensaio não couber no disco ou na memória.
  if ! "${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" ensaiar; then
    docker tag "$atual" "$IMAGEM"
    log "nada foi trocado: o motivo está acima. Mande-o à IA de desenvolvimento"
    exit 1
  fi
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
desfeito=0
if [ "$banco" != muda ]; then
  # O banco de agora volta ao formato de antes, com o que chegou depois do backup (D-297).
  "${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" voltar --sim || desfeito=$?
fi
docker tag datalake:anterior "$IMAGEM"
if [ "$banco" = muda ]; then
  log "o banco não foi tocado: volta só a imagem"
elif [ "$desfeito" = 0 ]; then
  log "o banco voltou ao formato de antes, sem perder o que chegou"
else
  log "não deu para desfazer a mudança do banco: restaurando o backup"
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
