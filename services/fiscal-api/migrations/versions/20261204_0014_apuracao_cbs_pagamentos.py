"""apuracao_cbs_pagamentos: itens de pagamentos (PCONT/RAD) e recolhimentos como adquirente da CBS

Só cria uma tabela nova (a versão anterior a ignora). Nesta versão só o governo SIMULADO preenche a tabela: as APIs
de pagamentos e recolhimentos estão documentadas pela RFB, mas a liberação não foi confirmada (o conector real as
bloqueia). Valores arrecadados como vieram; o contrato não informa alocação nem saldo não utilizado.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-04 19:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "apuracao_cbs_pagamentos",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("api", sa.String(14), nullable=False),
        sa.Column("identidade", sa.String(64), nullable=False),
        sa.Column("numero_darf", sa.String(17), nullable=False),
        sa.Column("tipo", sa.Integer(), nullable=False),
        sa.Column("data_arrecadacao", sa.String(10), nullable=False),
        sa.Column("sequencial", sa.Integer(), nullable=False),
        sa.Column("pa", sa.String(7), nullable=False),
        sa.Column("vencimento", sa.String(10), nullable=False),
        sa.Column("ni_adquirente", sa.String(14), nullable=True),
        sa.Column("ni_contribuinte", sa.String(14), nullable=True),
        sa.Column("ni_fornecedor", sa.String(14), nullable=True),
        sa.Column("chave_dfe", sa.String(100), nullable=True),
        sa.Column("principal", sa.Numeric(18, 2), nullable=True),
        sa.Column("multa", sa.Numeric(18, 2), nullable=True),
        sa.Column("juros", sa.Numeric(18, 2), nullable=True),
        sa.Column("total", sa.Numeric(18, 2), nullable=True),
        sa.Column("situacao", sa.String(10), nullable=False),
        sa.Column("observacao_id", sa.String(36), nullable=False),
        sa.Column("conflito_observacao_id", sa.String(36), nullable=True),
        sa.Column("arquivo_id", sa.String(36), nullable=False),
        sa.Column("atualizado_em", ctrl_common.db.UTCDateTime(), nullable=False),
        sa.UniqueConstraint("identidade", name="uq_apuracao_cbs_pag_identidade"),
    )
    op.create_index("ix_apuracao_cbs_pag_pa", "apuracao_cbs_pagamentos", ["company_id", "ambiente", "api", "pa"])
    op.create_index("ix_apuracao_cbs_pag_chave", "apuracao_cbs_pagamentos", ["company_id", "ambiente", "chave_dfe"])


def downgrade() -> None:
    op.drop_index("ix_apuracao_cbs_pag_chave", table_name="apuracao_cbs_pagamentos")
    op.drop_index("ix_apuracao_cbs_pag_pa", table_name="apuracao_cbs_pagamentos")
    op.drop_table("apuracao_cbs_pagamentos")
