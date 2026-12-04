"""apuracao_assistida: módulos IBS/CBS por workspace e vínculo validado à raiz do CNPJ

- apuracao_modulos: um por workspace, órgão (CBS/IBS) e ambiente; nasce DESLIGADO (habilitado=false,
  consulta_automatica=false, terceiros_consomem=NAO_INFORMADO). A credencial do órgão é só o envelope cifrado pelo
  conector (o core não tem as chaves do cofre).
- apuracao_vinculos_raiz: pedido de vínculo à raiz do CNPJ (PENDENTE até um SUPER_ADMIN validar). Índice único em
  chave_ativa ("<raiz>|<ambiente>" enquanto PENDENTE/ATIVO) = um só workspace por raiz e ambiente.
- Permissões novas (apuracao_config, apuracao_view, apuracao_export e apuracao_guia reservada) existem só no catálogo:
  nenhuma associação (memberships) é alterada; ninguém as recebe por esta migração.
- Só acrescenta tabelas: a versão anterior continua funcionando com o banco migrado (ignora as tabelas novas).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-04 12:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "apuracao_modulos",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("orgao", sa.String(3), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("habilitado", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("consulta_automatica", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("terceiros_consomem", sa.String(14), nullable=False, server_default="NAO_INFORMADO"),
        sa.Column("credencial_envelope", sa.Text(), nullable=True),
        sa.Column("credencial_kid", sa.String(40), nullable=True),
        sa.Column("credencial_impressao", sa.String(16), nullable=True),
        sa.Column("credencial_raiz", sa.String(8), nullable=True),
        sa.Column("credencial_atualizada_em", ctrl_common.db.UTCDateTime(), nullable=True),
        sa.Column("credencial_atualizada_por", sa.String(36), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("updated_by", sa.String(36), nullable=True),
        sa.Column("created_at", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.Column("updated_at", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.UniqueConstraint("company_id", "orgao", "ambiente", name="uq_apuracao_modulo"),
    )
    op.create_table(
        "apuracao_vinculos_raiz",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), sa.ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("cnpj", sa.String(14), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("chave_ativa", sa.String(30), nullable=True),
        sa.Column("solicitado_por", sa.String(36), nullable=False),
        sa.Column("solicitado_em", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.Column("decidido_por", sa.String(36), nullable=True),
        sa.Column("decidido_em", ctrl_common.db.UTCDateTime(), nullable=True),
        sa.Column("motivo", sa.String(300), nullable=True),
        sa.UniqueConstraint("chave_ativa", name="uq_apuracao_vinculo_ativo"),
    )
    op.create_index("ix_apuracao_vinculo_company", "apuracao_vinculos_raiz", ["company_id", "ambiente"])
    op.create_index("ix_apuracao_vinculo_status", "apuracao_vinculos_raiz", ["status", "solicitado_em"])


def downgrade() -> None:
    op.drop_index("ix_apuracao_vinculo_status", table_name="apuracao_vinculos_raiz")
    op.drop_index("ix_apuracao_vinculo_company", table_name="apuracao_vinculos_raiz")
    op.drop_table("apuracao_vinculos_raiz")
    op.drop_table("apuracao_modulos")
