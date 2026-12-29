#!/usr/bin/env bash
# Volta a uma versão anterior sem perder o que chegou depois dela (D-297). Rode à mão:
#   /opt/datalake/deploy/voltar.sh 0.54.0
#
# Confere com o serviço no ar -> pergunta -> para -> põe uma cópia do banco no formato da versão
# pedida -> sobe a imagem dela -> espera /ready e o smoke. As capturas e as decisões vão junto. Não
# deu certo: a versão de agora sobe de novo. A versão deixada fica recusada até sair outra.
set -euo pipefail

cd "$(dirname "$0")"
exec 9>/tmp/datalake-atualizar.lock
flock -n 9 || { echo "há uma atualização rodando; espere acabar"; exit 1; }
. ./comum.sh

versao=${1:-}
versao=${versao#v}
if [[ ! "$versao" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "diga para que versão voltar, por exemplo: $0 0.54.0"
  exit 2
fi
ANTIGA="${IMAGEM%:*}:$versao"
container=$("${COMPOSE[@]}" ps -aq "$SERVICO" | head -n 1)
[ -n "$container" ] || { log "o serviço não existe aqui: suba uma vez com up -d"; exit 1; }
atual=$(docker inspect -f '{{.Image}}' "$container")

docker pull -q "$ANTIGA" >/dev/null || { log "não achei a imagem $ANTIGA"; exit 1; }
antiga=$(docker image inspect -f '{{.Id}}' "$ANTIGA")
[ "$antiga" != "$atual" ] || { log "já está na $versao"; exit 0; }
docker tag "$atual" "$IMAGEM" # quem desfaz é a imagem de agora: só ela sabe o que mudou
"${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" voltar "$versao" --conferir >/dev/null || {
  log "nada foi trocado: resolva o que está acima e rode de novo"
  exit 1
}
if [ "${2:-}" != --sim ]; then
  read -r -p "O serviço para enquanto isso. Para continuar, digite VOLTAR: " resposta || true
  [ "${resposta:-}" = VOLTAR ] || { log "nada foi trocado"; exit 1; }
fi

"${COMPOSE[@]}" stop "$SERVICO"
if ! "${COMPOSE[@]}" run --rm --no-deps -T "$SERVICO" voltar "$versao" --sim; then
  "${COMPOSE[@]}" up -d "$SERVICO"
  log "não voltei; a versão de agora está no ar de novo"
  exit 1
fi
docker tag "$antiga" "$IMAGEM"
"${COMPOSE[@]}" up -d "$SERVICO"
# Antes da 0.55.0 a versão refazia as fichas antes de ficar no ar: numa base grande, demora.
PACIENCIA=720
if esperar_pronto; then
  echo "$atual" >.imagem-recusada
  log "no ar com a $versao. O atualizar.sh não traz de volta a versão que você deixou"
  exit 0
fi

log "a $versao não ficou pronta: subindo de novo a versão de agora"
"${COMPOSE[@]}" logs --tail 80 "$SERVICO" || true
"${COMPOSE[@]}" stop "$SERVICO"
docker tag "$atual" "$IMAGEM"
"${COMPOSE[@]}" up -d "$SERVICO"
PACIENCIA=36
esperar_pronto || log "ATENÇÃO: a versão de agora também não ficou pronta; intervenção manual"
exit 1
