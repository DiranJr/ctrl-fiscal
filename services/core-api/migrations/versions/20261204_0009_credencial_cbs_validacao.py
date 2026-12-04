"""credencial_cbs_validacao: nome, validade informada e última validação da credencial da apuração assistida

Só acrescenta colunas NULÁVEIS em apuracao_modulos (nenhum dado existente muda; a versão anterior ignora as colunas):
- credencial_nome: nome dado à credencial no portal da Receita Federal (identificação; não é segredo);
- credencial_validade: data de validade INFORMADA pelo administrador (o portal pode não entregá-la; vazia = não
  informada);
- credencial_validacao_*: resultado do último "Testar conexão" (VALIDADA ou RECUSADA), quando, código e mensagem do
  órgão, e a impressão da credencial testada (trocar a credencial invalida o resultado). Nunca guarda token.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04 18:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

COLUNAS = (
    ("credencial_nome", sa.String(80)),
    ("credencial_validade", sa.Date()),
    ("credencial_validacao_em", ctrl_common.db.UTCDateTime()),
    ("credencial_validacao_resultado", sa.String(12)),
    ("credencial_validacao_codigo", sa.String(60)),
    ("credencial_validacao_mensagem", sa.String(300)),
    ("credencial_validacao_impressao", sa.String(16)),
)


def upgrade() -> None:
    with op.batch_alter_table("apuracao_modulos") as b:
        for nome, tipo in COLUNAS:
            b.add_column(sa.Column(nome, tipo, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("apuracao_modulos") as b:
        for nome, _ in reversed(COLUNAS):
            b.drop_column(nome)
