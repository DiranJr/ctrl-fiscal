"""conexao_real_cbs: ativação EXPLÍCITA da conexão real com a Receita Federal, por workspace e ambiente

Só acrescenta colunas NULÁVEIS em apuracao_modulos (nenhum dado existente muda; a versão anterior as ignora):
- conexao_real_ativada_em / conexao_real_ativada_por: quando e quem ativou a conexão real (consulta CBS de débitos e
  créditos e o teste de autenticação) neste workspace e ambiente. Vazio = DESATIVADA: é o estado de todos os módulos
  depois desta migração, inclusive os que já tinham credencial cadastrada. Nada passa a falar com a Receita sem
  que um administrador ative, com confirmação, cada workspace.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-07 12:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

COLUNAS = (
    ("conexao_real_ativada_em", ctrl_common.db.UTCDateTime()),
    ("conexao_real_ativada_por", sa.String(36)),
)


def upgrade() -> None:
    with op.batch_alter_table("apuracao_modulos") as b:
        for nome, tipo in COLUNAS:
            b.add_column(sa.Column(nome, tipo, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("apuracao_modulos") as b:
        for nome, _ in reversed(COLUNAS):
            b.drop_column(nome)
