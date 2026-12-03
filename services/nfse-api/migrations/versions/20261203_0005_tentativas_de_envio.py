"""tentativas_de_envio: histórico por transmissão da DPS (XML assinado, leiaute e resultado)

- submission_attempts: uma linha por transmissão de um submission_id, gravada e confirmada ANTES do POST, com o
  XML ASSINADO efetivamente enviado (gzip), seu sha256, a estrutura usada (ANTIGO | NT009), o dhEmi e o certificado;
  o resultado (AUTHORIZED, REJECTED, UNCERTAIN, NOT_FOUND, BLOCKED) é gravado ao fim da tentativa.
- Aditiva: nenhuma coluna existente muda (tabelas existentes intactas).
- Envios ANTERIORES a esta migração que ainda não têm resultado final (state fora de AUTHORIZED/REJECTED) e já
  foram transmitidos (transmissions > 0) recebem UMA linha por transmissão, sem XML (o código anterior não o
  guardava; nada é reconstruído): leiaute ANTIGO (única estrutura que o código anterior montava), outcome NULL
  (resultado desconhecido) e error_code ANTERIOR_A_0005. Assim a trava do conector trata esses envios como
  possivelmente transmitidos na estrutura antiga: depois da troca para NT009 eles NÃO são remontados nem
  reenviados, só consultados.
- Rollback da aplicação: a imagem anterior ignora a tabela. Não rodar downgrade automaticamente (apaga o histórico).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-03 18:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "submission_attempts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("submission_id", sa.String(36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("dps_id", sa.String(60), nullable=False),
        sa.Column("leiaute", sa.String(16), nullable=False),
        sa.Column("dh_emi", sa.String(40), nullable=True),
        sa.Column("xml_sha256", sa.String(64), nullable=True),
        sa.Column("xml_gz", ctrl_common.db.Blob, nullable=True),
        sa.Column("certificate_fingerprint", sa.String(64), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("created_at", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.Column("finished_at", ctrl_common.db.UTCDateTime(), nullable=True),
        sa.UniqueConstraint("submission_id", "attempt", name="uq_submission_attempt"),
    )
    op.create_index("ix_submission_attempts_dps", "submission_attempts", ["environment", "dps_id"])
    registrar_transmissoes_anteriores(op.get_bind())


def registrar_transmissoes_anteriores(conn) -> int:  # noqa: ANN001
    """Uma linha sem XML por transmissão anterior desta migração, nos envios ainda sem resultado final."""
    import uuid

    pendentes = conn.execute(sa.text(
        "SELECT id, environment, dps_id, transmissions, certificate_fingerprint, updated_at FROM submissions "
        "WHERE transmissions > 0 AND state NOT IN ('AUTHORIZED', 'REJECTED')")).fetchall()
    n = 0
    for sid, env, dps_id, transmissoes, cert, quando in pendentes:
        for tentativa in range(1, int(transmissoes) + 1):
            conn.execute(sa.text(
                "INSERT INTO submission_attempts (id, submission_id, attempt, environment, dps_id, leiaute, "
                "certificate_fingerprint, error_code, created_at) VALUES (:id, :sid, :t, :env, :dps, 'ANTIGO', "
                ":cert, 'ANTERIOR_A_0005', :quando)"),
                {"id": str(uuid.uuid4()), "sid": sid, "t": tentativa, "env": env, "dps": dps_id, "cert": cert,
                 "quando": quando})
            n += 1
    return n


def downgrade() -> None:
    op.drop_index("ix_submission_attempts_dps", table_name="submission_attempts")
    op.drop_table("submission_attempts")
