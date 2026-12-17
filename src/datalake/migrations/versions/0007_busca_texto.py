"""busca: índice de texto (FTS5) sobre entidades.busca, mantido por triggers (D-47)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17
"""

from __future__ import annotations

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Conteúdo externo: o FTS guarda só o índice; o texto continua em entidades.busca.
# remove_diacritics 2: "joao" acha "João". Os triggers seguem o upsert da consolidação.
COMANDOS = (
    "CREATE VIRTUAL TABLE entidades_fts USING fts5(busca, content='entidades', "
    "content_rowid='rowid', tokenize='unicode61 remove_diacritics 2')",
    "CREATE TRIGGER entidades_fts_ai AFTER INSERT ON entidades BEGIN "
    "INSERT INTO entidades_fts(rowid, busca) VALUES (new.rowid, new.busca); END",
    "CREATE TRIGGER entidades_fts_ad AFTER DELETE ON entidades BEGIN "
    "INSERT INTO entidades_fts(entidades_fts, rowid, busca) VALUES ('delete', old.rowid, old.busca); "
    "END",
    "CREATE TRIGGER entidades_fts_au AFTER UPDATE OF busca ON entidades BEGIN "
    "INSERT INTO entidades_fts(entidades_fts, rowid, busca) VALUES ('delete', old.rowid, old.busca); "
    "INSERT INTO entidades_fts(rowid, busca) VALUES (new.rowid, new.busca); END",
    "INSERT INTO entidades_fts(entidades_fts) VALUES ('rebuild')",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    for comando in COMANDOS:
        op.execute(comando)


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        return
    for gatilho in ("entidades_fts_ai", "entidades_fts_ad", "entidades_fts_au"):
        op.execute(f"DROP TRIGGER IF EXISTS {gatilho}")
    op.execute("DROP TABLE IF EXISTS entidades_fts")
