# O que o atualizar.sh e o voltar.sh têm em comum. Não se roda sozinho.

COMPOSE=(docker compose -f compose.producao.yaml)
SERVICO=datalake
IMAGEM="ghcr.io/nailtongomes/mcp-datalake-processos:${DATALAKE_TAG:-latest}"
URL_READY="http://127.0.0.1:8080/ready"
log() { echo "$(date -u +%FT%TZ) $*"; }

# Espera /ready e o smoke. PACIENCIA: voltas de 5 segundos sem nada andar até desistir.
esperar_pronto() {
  local parado=0 etapa antes="" id
  id=$("${COMPOSE[@]}" ps -aq "$SERVICO" | head -n 1)
  while [ "$parado" -lt "${PACIENCIA:-36}" ]; do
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
      # Quem cai cinco vezes ao subir não vai subir: a volta não precisa esperar o prazo todo.
      if [ "$(docker inspect -f '{{.RestartCount}}' "$id" 2>/dev/null || echo 0)" -ge 5 ]; then
        log "caiu cinco vezes ao subir"
        return 1
      fi
    fi
    sleep 5
  done
  return 1
}
