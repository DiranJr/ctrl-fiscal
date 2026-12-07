"""Reprocessamento do MESMO arquivo CBS já guardado (sem nova consulta à Receita, sem gastar cota).

Para quando o arquivo foi recebido e guardado, mas rejeitado por uma regra de leitura que mudou depois (ex.: forma do
campo `ni`). A Receita considera a solicitação atendida (o arquivo foi entregue): uma nova consulta começaria DEPOIS
dela e não traria de novo o que está no arquivo rejeitado. Por isso o caminho é reler o bruto guardado.

Garantias:
- só arquivo CBS (débitos/créditos) REJEITADO, de consulta, ligado à solicitação em ERRO que o recebeu, e sem nenhuma
  observação gravada (a rejeição acontece antes de qualquer registro ser tratado);
- o bruto é o guardado: sha256 do conteúdo = sha256 do registro = sha256 do blob, senão nada é feito;
- a MESMA validação do recebimento (cbs.tratar): raiz do arquivo = raiz da solicitação/workspace, tíquete = tíquete da
  solicitação. Raiz diferente continua rejeitada;
- idempotente: arquivo já PROCESSADO => nada a fazer; quem chama decide o commit (simulação = rollback).
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...models import ApuracaoArquivo, ApuracaoObservacao, ApuracaoSolicitacao, StoredBlob
from ..common import audit, read_blob
from . import cbs


class NaoReprocessavel(Exception):
    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(codigo)
        self.codigo, self.mensagem = codigo, mensagem


def reprocessar(s: Session, arquivo_id: str, now: datetime, ator: str = "reprocessar-apuracao") -> dict:
    """Relê o arquivo e aplica o resultado NA SESSÃO (sem commit). Devolve o que aconteceu, sem valores fiscais."""
    arq = s.scalar(select(ApuracaoArquivo).where(ApuracaoArquivo.id == arquivo_id).with_for_update())
    if arq is None:
        raise NaoReprocessavel("ARQUIVO_INEXISTENTE", "Arquivo não encontrado.")
    base = {"arquivo": arq.id, "sha256": arq.sha256, "api": arq.api, "ambiente": arq.ambiente}
    if arq.orgao != "CBS" or arq.api not in cbs.LISTA or arq.origem != "CONSULTA" or not arq.solicitacao_id:
        raise NaoReprocessavel("ARQUIVO_FORA_DO_ESCOPO", "Só arquivos CBS de débitos/créditos recebidos por consulta.")
    if arq.status == "PROCESSADO":
        return {**base, "resultado": "NADA_A_FAZER", "status": arq.status, "resumo": arq.resumo}
    if arq.status != "REJEITADO":
        raise NaoReprocessavel("STATUS_INESPERADO", f"Arquivo em {arq.status}.")
    sol = s.scalar(select(ApuracaoSolicitacao).where(ApuracaoSolicitacao.id == arq.solicitacao_id).with_for_update())
    if (sol is None or sol.arquivo_id != arq.id or sol.company_id != arq.company_id or sol.ambiente != arq.ambiente
            or sol.cnpj_raiz != arq.cnpj_raiz or sol.api != arq.api or sol.orgao != "CBS"):
        raise NaoReprocessavel("SOLICITACAO_DIVERGENTE", "A solicitação não corresponde a este arquivo.")
    if sol.status != "ERRO":
        raise NaoReprocessavel("STATUS_INESPERADO", f"Solicitação em {sol.status}.")
    if s.scalar(select(func.count()).select_from(ApuracaoObservacao)
                .where(ApuracaoObservacao.arquivo_id == arq.id)):
        raise NaoReprocessavel("JA_TRATADO_EM_PARTE", "O arquivo já tem registros tratados: nada foi feito.")
    blob = s.get(StoredBlob, arq.blob_id)
    if blob is None or blob.company_id != arq.company_id:
        raise NaoReprocessavel("BRUTO_AUSENTE", "Bruto do arquivo não encontrado.")
    dados = read_blob(blob)
    if not hashlib.sha256(dados).hexdigest() == arq.sha256 == blob.sha256:
        raise NaoReprocessavel("BRUTO_DIVERGENTE", "O bruto guardado não confere com o sha256 registrado.")
    antes = [e.get("code") for e in (arq.erros or [])]
    arq.status, arq.erros, arq.resumo = "PROCESSADO", None, None
    cbs.tratar(s, arq, dados, company_id=arq.company_id, ambiente=arq.ambiente, raiz=sol.cnpj_raiz, api=arq.api,
               now=now, tiquete=sol.tiquete)
    if arq.status == "REJEITADO":
        return {**base, "resultado": "CONTINUA_REJEITADO", "status": arq.status,
                "erros": [{k: v for k, v in e.items() if k in ("code", "message", "detalhe")} for e in arq.erros]}
    codigo_anterior = sol.codigo
    sol.status, sol.codigo, sol.mensagem = "CONCLUIDA", None, None
    audit(s, now, "apuracao.arquivo_reprocessado", company_id=arq.company_id, actor_type="system", actor_id=ator,
          target_type="apuracao_arquivo", target_id=arq.id,
          details={"solicitacao": sol.id, "api": arq.api, "ambiente": arq.ambiente, "sha256": arq.sha256,
                   "de": "REJEITADO", "para": "PROCESSADO", "erros_anteriores": antes,
                   "codigo_anterior": codigo_anterior, "resumo": arq.resumo})
    return {**base, "resultado": "PROCESSADO", "status": arq.status, "resumo": arq.resumo,
            "erros_anteriores": antes, "solicitacao": sol.id}
