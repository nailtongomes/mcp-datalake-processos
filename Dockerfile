# syntax=docker/dockerfile:1
# Mesma estrutura do mensageiro: imagens base com versão exata, build com uv, runtime sem root.
FROM ghcr.io/astral-sh/uv:0.11.33 AS uv

FROM python:3.13.18-slim-trixie AS build
COPY --from=uv /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

FROM python:3.13.18-slim-trixie
ARG VERSION=dev
ARG COMMIT=desconhecido
LABEL org.opencontainers.image.title="datalake" \
      org.opencontainers.image.description="Esteira de limpeza de dados brutos com scripts versionados" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${COMMIT}"
RUN apt-get update \
    && apt-get install -y --no-install-recommends libseccomp2 \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 10001 --create-home app && mkdir -p /data && chown app:app /data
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
