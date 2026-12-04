"""Conciliação CBS pela chave do documento, em três colunas: documento (XML autorizado), conferência RTC salva e
apuração oficial (registro CBS de origem NORMAL).

Situações: CASADO, DIVERGENTE, SO_NO_OFICIAL (sem documento local: NF-e, CT-e, filiais...), SO_NO_CTRL,
AGUARDANDO_CARGA (o documento é posterior ao que já foi carregado, ou cai numa lacuna) e AMBIGUO (mais de um
registro NORMAL para a mesma chave, ou registro em conflito/ambíguo).
- Débitos <-> notas EMITIDAS pelo workspace; créditos <-> notas RECEBIDAS. Só NFS-e (documento 91) pode casar.
- Valor do documento = vCBS de infNFSe/IBSCBS (calculado pela Sefin, como veio); sem o grupo => DIVERGENTE com motivo.
- Conferência RTC salva: esta versão NÃO guarda conferências RTC (a calculadora responde sob demanda). A coluna fica
  "sem conferência salva" - nunca é preenchida com a prévia local.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import ApuracaoCbsRegistro, Document
from .comum import DOCUMENTO_NFSE

DIRECAO = {"debitos": "ISSUED", "creditos": "RECEIVED"}
CAMINHO_VCBS = "totCIBS/gCBS/vCBS"
RTC = {"situacao": "SEM_CONFERENCIA_SALVA", "valor": None,
       "texto": "Esta versão não guarda conferências RTC; nada é presumido a partir da prévia local."}


def _vcbs(d: Document) -> Decimal | None:
    v = ((d.ibs_cbs_official or {}).get("valores") or {}).get(CAMINHO_VCBS)
    try:
        return Decimal(v).quantize(Decimal("0.01")) if v is not None else None
    except (InvalidOperation, TypeError):
        return None


def _doc(d: Document) -> dict:
    v = _vcbs(d)
    return {"id": d.id, "numero": d.number, "status": d.status, "competencia": d.competence,
            "emissao": d.issued_at, "vcbs": format(v, "f") if v is not None else None}


def conciliar(s: Session, company_id: str, ambiente: str, api: str, pa: str, cobertura_api: dict | None,
              pagina: int = 1, tamanho: int = 100, situacao: str | None = None) -> dict:
    direcao = DIRECAO[api]
    oficiais = list(s.scalars(select(ApuracaoCbsRegistro).where(
        ApuracaoCbsRegistro.company_id == company_id, ApuracaoCbsRegistro.ambiente == ambiente,
        ApuracaoCbsRegistro.api == api, ApuracaoCbsRegistro.pa == pa)))
    por_chave: dict[str, list[ApuracaoCbsRegistro]] = defaultdict(list)
    eventos: dict[str, list[ApuracaoCbsRegistro]] = defaultdict(list)
    for r in oficiais:
        (por_chave if r.origem == 0 else eventos)[r.chave].append(r)
    docs_pa = list(s.scalars(select(Document).where(
        Document.company_id == company_id, Document.environment == ambiente, Document.direction == direcao,
        Document.competence == pa)))
    chaves = set(por_chave) | {d.access_key for d in docs_pa}
    # documentos de outra competência mas com chave presente no oficial deste PA também casam (pela chave)
    extras = set(por_chave) - {d.access_key for d in docs_pa}
    docs = {d.access_key: d for d in docs_pa}
    if extras:
        for d in s.scalars(select(Document).where(Document.company_id == company_id, Document.environment == ambiente,
                                                  Document.direction == direcao, Document.access_key.in_(extras))):
            docs[d.access_key] = d
    ate: datetime | None = (cobertura_api or {}).get("ate")
    lacunas = (cobertura_api or {}).get("lacunas") or []
    linhas = []
    for chave in sorted(chaves):
        regs, d = por_chave.get(chave, []), docs.get(chave)
        linha = {"chave": chave, "documento": _doc(d) if d else None, "rtc": RTC, "oficial": None,
                 "eventos": [{"origem": e.origem, "pa": e.pa, "apurado": format(e.apurado, "f")
                              if e.apurado is not None else None, "situacao": e.situacao}
                             for e in eventos.get(chave, [])], "motivo": None}
        if len(regs) > 1 or any(r.situacao != "ATUAL" for r in regs):
            linha["situacao"] = "AMBIGUO"
            linha["motivo"] = ("Mais de um registro NORMAL para a mesma chave." if len(regs) > 1
                               else "Registro oficial em conflito ou ambíguo (fora dos totais).")
            linha["oficial"] = [{"id": r.id, "situacao": r.situacao, "documento": r.documento,
                                 "apurado": format(r.apurado, "f") if r.apurado is not None else None} for r in regs]
        elif regs:
            r = regs[0]
            linha["oficial"] = {"id": r.id, "documento": r.documento, "apurado": format(r.apurado, "f"),
                                "saldo": format(r.saldo, "f") if r.saldo is not None else None,
                                "atualizacao": r.atualizacao}
            if d is None:
                linha["situacao"] = "SO_NO_OFICIAL"
                linha["motivo"] = ("Sem documento local: só NFS-e é importada no CTRL Fiscal (NF-e, CT-e e notas de "
                                   "filiais não entram)." if r.documento != DOCUMENTO_NFSE else
                                   "NFS-e não encontrada neste workspace/ambiente.")
            else:
                v = _vcbs(d)
                if v is None:
                    linha["situacao"], linha["motivo"] = "DIVERGENTE", "O XML da nota não tem vCBS (grupo IBSCBS)."
                elif v == r.apurado:
                    linha["situacao"] = "CASADO"
                else:
                    linha["situacao"] = "DIVERGENTE"
                    linha["motivo"] = f"vCBS do documento {format(v, 'f')} x apurado oficial {format(r.apurado, 'f')}."
                    linha["diferenca"] = format(r.apurado - v, "f")
        else:
            momento = d.issued_at
            em_lacuna = momento is not None and any(l["de"] <= momento <= l["ate"] for l in lacunas)
            if ate is None or momento is None or momento > ate or em_lacuna:
                linha["situacao"] = "AGUARDANDO_CARGA"
                linha["motivo"] = ("Nenhuma consulta concluída ainda." if ate is None else
                                   "Emissão numa lacuna de cobertura." if em_lacuna else
                                   "Emitida depois do último trecho carregado.")
            else:
                linha["situacao"] = "SO_NO_CTRL"
                linha["motivo"] = ("Nota dentro do trecho já carregado, sem registro oficial (o registro pode cair em "
                                   "outro período de apuração).")
        linhas.append(linha)
    contagem = defaultdict(int)
    for ln in linhas:
        contagem[ln["situacao"]] += 1
    filtradas = [ln for ln in linhas if situacao is None or ln["situacao"] == situacao]
    ini = (pagina - 1) * tamanho
    return {"api": api, "pa": pa, "ambiente": ambiente, "total": len(filtradas), "pagina": pagina,
            "tamanho": tamanho, "contagem": dict(contagem), "itens": filtradas[ini:ini + tamanho],
            "colunas": ["documento (vCBS do XML autorizado)", "conferência RTC salva", "apuração oficial (apurado)"],
            "rtc": RTC}
