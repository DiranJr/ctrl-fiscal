"""tentativas_de_envio: histórico por transmissão da DPS (XML assinado, leiaute e resultado)

- submission_attempts: uma linha por transmissão de um submission_id, gravada e confirmada ANTES do POST, com o
  XML ASSINADO efetivamente enviado (gzip), seu sha256, a estrutura usada (ANTIGO | NT009), o dhEmi e o certificado;
  o resultado (AUTHORIZED, REJECTED, UNCERTAIN, NOT_FOUND, BLOCKED) é gravado ao fim da tentativa.
- Aditiva: nenhuma coluna existente muda. Envios anteriores a esta migração não têm tentativas registradas (o XML
  enviado não era guardado); nada é reconstruído para eles.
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
        sa.Column("dh_emi", sa.String(40), nullable=False),
        sa.Column("xml_sha256", sa.String(64), nullable=False),
        sa.Column("xml_gz", ctrl_common.db.Blob, nullable=False),
        sa.Column("certificate_fingerprint", sa.String(64), nullable=True),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(60), nullable=True),
        sa.Column("created_at", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.Column("finished_at", ctrl_common.db.UTCDateTime(), nullable=True),
        sa.UniqueConstraint("submission_id", "attempt", name="uq_submission_attempt"),
    )
    op.create_index("ix_submission_attempts_dps", "submission_attempts", ["environment", "dps_id"])


def downgrade() -> None:
    op.drop_index("ix_submission_attempts_dps", table_name="submission_attempts")
    op.drop_table("submission_attempts")
