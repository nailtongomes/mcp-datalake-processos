# Mesma estrutura do mensageiro: imagens base com versão exata, build com uv, runtime sem root.
# O Python é o do uv (D-271): traz um SQLite atual, e o do Debian tem falhas já corrigidas. A
# versão do uv decide a dos dois; o Dependabot a troca, e o CI confere a do SQLite.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM debian:trixie-20261218-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979 AS base
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libseccomp2 tzdata \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

FROM base AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON=3.13 UV_PYTHON_INSTALL_DIR=/opt/python
RUN uv python install --no-bin
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
# Os guias que a busca das receitas lê (D-352): os mesmos de receitas.GUIAS_DA_EQUIPE.
COPY docs/cliente.md docs/duvidas.md docs/curador.md docs/sucessor.md docs/etiquetas.md \
     docs/emergencia.md docs/preco.md ./src/datalake/guias/
RUN uv sync --frozen --no-dev --no-editable

FROM base
ARG VERSION=dev
ARG COMMIT=desconhecido
LABEL org.opencontainers.image.title="datalake" \
      org.opencontainers.image.description="Esteira de limpeza de dados brutos com scripts versionados" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${COMMIT}"
RUN useradd --uid 10001 --create-home app && mkdir -p /data && chown app:app /data
COPY --from=build /opt/python /opt/python
COPY --from=build /app/.venv /app/.venv
# A biblioteca vai na imagem; para atualizar scripts sem rebuild, monte a pasta por cima
# (compose.yaml) e chame POST /v1/biblioteca/recarregar (D-07).
COPY pacotes /app/pacotes
RUN chmod -R a+rX /app/pacotes
ENV MALLOC_ARENA_MAX=2 \
    DATALAKE_IMAGEM_VERSAO=${VERSION} \
    DATALAKE_IMAGEM_COMMIT=${COMMIT} \
    PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    DATALAKE_DATA_DIR=/data \
    DATALAKE_DATABASE_URL=sqlite+aiosqlite:////data/datalake.db \
    DATALAKE_PACOTES=/app/pacotes/juridico
USER app
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"]
ENTRYPOINT ["datalake"]
CMD ["serve"]
