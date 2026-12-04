"""apuracao_assistida: consultas CBS, cota, arquivos brutos, observações, estado CBS e lançamentos IBS

- apuracao_solicitacoes: consulta CBS assíncrona (tíquete) com lease/fencing; chave_ativa única = uma solicitação não
  final por empresa/ambiente/API.
- apuracao_cotas: reserva de cota por slot (índice único: no máximo 4 por raiz/ambiente/API/dia, horário de Brasília).
- apuracao_arquivos: todo arquivo bruto recebido (blob + sha256), inclusive rejeitado; mesmo conteúdo = mesmo arquivo.
- apuracao_observacoes: cada registro recebido, imutável, com identidade candidata e resultado do tratamento.
- apuracao_cbs_registros: estado atual por identidade CBS (ATUAL/CONFLITO/AMBIGUO); decimais anuláveis.
- apuracao_ibs_lancamentos: linhas do conta corrente fiscal da operação (IBS por arquivo do portal).
Só acrescenta tabelas (vazias): a versão anterior continua funcionando com o banco migrado. Nenhum dado existente
(documentos, rascunhos, lotes, filas, cursores) é tocado.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-04 12:00:00
"""
from alembic import op
import sqlalchemy as sa

import ctrl_common.db

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

DT = ctrl_common.db.UTCDateTime
JSON = ctrl_common.db.JsonType
CBS_VALORES = ("excedente", "apurado", "inexigivel", "suspenso", "pgto_antecipado", "extinto", "inapropriavel",
               "prescrito", "a_apropriar", "apropriado", "inutilizavel", "utilizado", "restabelecido", "saldo",
               "pedido_ressarcimento")
IBS_VALORES = ("recurso_disponivel", "recurso_a_transferir", "credito_a_apropriar", "credito_nao_utilizado",
               "credito_utilizado", "debito_em_aberto", "debito_extinto")


def _valores(nomes):  # noqa: ANN001, ANN202
    return [sa.Column(n, sa.Numeric(18, 2), nullable=True) for n in nomes]


def upgrade() -> None:
    op.create_table(
        "apuracao_solicitacoes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("orgao", sa.String(3), nullable=False),
        sa.Column("api", sa.String(14), nullable=False),
        sa.Column("origem", sa.String(10), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("chave_ativa", sa.String(80), nullable=True),
        sa.Column("tiquete", sa.String(120), nullable=True),
        sa.Column("tea_segundos", sa.Integer(), nullable=True),
        sa.Column("simulado", sa.Boolean(), nullable=True),
        sa.Column("cota_dia", sa.Date(), nullable=True),
        sa.Column("cota_slot", sa.Integer(), nullable=True),
        sa.Column("solicitado_em", DT(), nullable=True),
        sa.Column("concluido_em", DT(), nullable=True),
        sa.Column("proxima_em", DT(), nullable=False),
        sa.Column("verificacoes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("codigo", sa.String(60), nullable=True),
        sa.Column("mensagem", sa.String(500), nullable=True),
        sa.Column("arquivo_id", sa.String(36), nullable=True),
        sa.Column("solicitado_por", sa.String(36), nullable=True),
        sa.Column("lease_owner", sa.String(80), nullable=True),
        sa.Column("lease_expires_at", DT(), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", DT(), nullable=False),
        sa.Column("finished_at", DT(), nullable=True),
        sa.UniqueConstraint("chave_ativa", name="uq_apuracao_solic_ativa"),
    )
    op.create_index("ix_apuracao_solic_due", "apuracao_solicitacoes", ["status", "proxima_em"])
    op.create_index("ix_apuracao_solic_company", "apuracao_solicitacoes", ["company_id", "ambiente", "api", "created_at"])
    op.create_table(
        "apuracao_cotas",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("api", sa.String(14), nullable=False),
        sa.Column("dia", sa.Date(), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.Column("solicitacao_id", sa.String(36), nullable=False),
        sa.Column("created_at", DT(), nullable=False),
        sa.UniqueConstraint("cnpj_raiz", "ambiente", "api", "dia", "slot", name="uq_apuracao_cota_slot"),
    )
    op.create_table(
        "apuracao_arquivos",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("orgao", sa.String(3), nullable=False),
        sa.Column("api", sa.String(14), nullable=False),
        sa.Column("origem", sa.String(10), nullable=False),
        sa.Column("solicitacao_id", sa.String(36), nullable=True),
        sa.Column("blob_id", sa.String(36), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("tamanho", sa.Integer(), nullable=False),
        sa.Column("nome", sa.String(160), nullable=False),
        sa.Column("simulado", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("contrato", sa.String(120), nullable=True),
        sa.Column("gerado_em", sa.String(40), nullable=True),
        sa.Column("tipo_solicitacao", sa.String(40), nullable=True),
        sa.Column("periodo_inicio", sa.String(40), nullable=True),
        sa.Column("periodo_fim", sa.String(40), nullable=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("resumo", JSON(), nullable=True),
        sa.Column("erros", JSON(), nullable=True),
        sa.Column("enviado_por", sa.String(36), nullable=True),
        sa.Column("recebido_em", DT(), nullable=False),
        sa.UniqueConstraint("company_id", "ambiente", "orgao", "sha256", name="uq_apuracao_arquivo_sha"),
    )
    op.create_index("ix_apuracao_arquivo_company", "apuracao_arquivos", ["company_id", "ambiente", "orgao", "recebido_em"])
    op.create_table(
        "apuracao_observacoes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("arquivo_id", sa.String(36), sa.ForeignKey("apuracao_arquivos.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("posicao", sa.Integer(), nullable=False),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("orgao", sa.String(3), nullable=False),
        sa.Column("identidade", sa.String(64), nullable=True),
        sa.Column("conteudo_hash", sa.String(64), nullable=False),
        sa.Column("conteudo", JSON(), nullable=False),
        sa.Column("resultado", sa.String(10), nullable=False),
        sa.Column("erro", sa.String(300), nullable=True),
        sa.UniqueConstraint("arquivo_id", "posicao", name="uq_apuracao_obs_posicao"),
    )
    op.create_index("ix_apuracao_obs_identidade", "apuracao_observacoes", ["identidade"])
    op.create_table(
        "apuracao_cbs_registros",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("api", sa.String(14), nullable=False),
        sa.Column("pa", sa.String(7), nullable=False),
        sa.Column("origem", sa.Integer(), nullable=False),
        sa.Column("documento", sa.Integer(), nullable=False),
        sa.Column("chave", sa.String(100), nullable=False),
        sa.Column("identidade", sa.String(64), nullable=False),
        sa.Column("emissao", sa.String(40), nullable=True),
        sa.Column("registro", sa.String(40), nullable=True),
        sa.Column("atualizacao", DT(), nullable=False),
        sa.Column("situacao", sa.String(10), nullable=False),
        sa.Column("observacao_id", sa.String(36), nullable=False),
        sa.Column("conflito_observacao_id", sa.String(36), nullable=True),
        sa.Column("arquivo_id", sa.String(36), nullable=False),
        sa.Column("zeros_por_regra", JSON(), nullable=True),
        *_valores(CBS_VALORES),
        sa.Column("atualizado_em", DT(), nullable=False),
        sa.UniqueConstraint("identidade", name="uq_apuracao_cbs_identidade"),
    )
    op.create_index("ix_apuracao_cbs_pa", "apuracao_cbs_registros", ["company_id", "ambiente", "api", "pa"])
    op.create_index("ix_apuracao_cbs_chave", "apuracao_cbs_registros", ["company_id", "ambiente", "chave"])
    op.create_table(
        "apuracao_ibs_lancamentos",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("ambiente", sa.String(16), nullable=False),
        sa.Column("cnpj_raiz", sa.String(8), nullable=False),
        sa.Column("operacao_id", sa.BigInteger(), nullable=False),
        sa.Column("lancamento_id", sa.BigInteger(), nullable=False),
        sa.Column("identidade", sa.String(64), nullable=False),
        sa.Column("papel", sa.String(11), nullable=False),
        sa.Column("chave_acesso", sa.String(60), nullable=True),
        sa.Column("cnpj_fornecedor", sa.String(14), nullable=True),
        sa.Column("cnpj_adquirente", sa.String(14), nullable=True),
        sa.Column("dth_emissao", sa.String(40), nullable=True),
        sa.Column("dth_autorizacao", sa.String(40), nullable=True),
        sa.Column("dth_lancto", sa.String(40), nullable=True),
        sa.Column("mov", sa.String(200), nullable=True),
        sa.Column("situacao", sa.String(10), nullable=False),
        sa.Column("observacao_id", sa.String(36), nullable=False),
        sa.Column("conflito_observacao_id", sa.String(36), nullable=True),
        sa.Column("arquivo_id", sa.String(36), nullable=False),
        sa.Column("zeros_por_regra", JSON(), nullable=True),
        *_valores(IBS_VALORES),
        sa.Column("created_at", DT(), nullable=False),
        sa.UniqueConstraint("identidade", name="uq_apuracao_ibs_identidade"),
    )
    op.create_index("ix_apuracao_ibs_operacao", "apuracao_ibs_lancamentos", ["company_id", "ambiente", "operacao_id"])
    op.create_index("ix_apuracao_ibs_chave", "apuracao_ibs_lancamentos", ["company_id", "ambiente", "chave_acesso"])


def downgrade() -> None:
    for ix, t in (("ix_apuracao_ibs_chave", "apuracao_ibs_lancamentos"), ("ix_apuracao_ibs_operacao", "apuracao_ibs_lancamentos"),
                  ("ix_apuracao_cbs_chave", "apuracao_cbs_registros"), ("ix_apuracao_cbs_pa", "apuracao_cbs_registros"),
                  ("ix_apuracao_obs_identidade", "apuracao_observacoes"),
                  ("ix_apuracao_arquivo_company", "apuracao_arquivos"),
                  ("ix_apuracao_solic_company", "apuracao_solicitacoes"), ("ix_apuracao_solic_due", "apuracao_solicitacoes")):
        op.drop_index(ix, table_name=t)
    for t in ("apuracao_ibs_lancamentos", "apuracao_cbs_registros", "apuracao_observacoes", "apuracao_arquivos",
              "apuracao_cotas", "apuracao_solicitacoes"):
        op.drop_table(t)
