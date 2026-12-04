"""Exportação da apuração assistida: Excel (abas) e PDF "Resumo do CTRL Fiscal" - job APURACAO do worker.

O cabeçalho sempre traz a cobertura (inferida), as lacunas e "CARGA PARCIAL" quando for o caso, e a marca de
SIMULAÇÃO quando algum arquivo veio do governo simulado. Nunca se apresenta como apuração oficial completa.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ctrl_common.clock import Clock

from ...clients import CompanyInfo
from ...models import ApuracaoArquivo, ApuracaoCbsRegistro, ApuracaoIbsLancamento, ApuracaoSolicitacao, Job
from ..common import audit
from ..jobs import _add_error, _cell
from ..leases import fenced_update
from . import cbs, ibs
from .cobertura import cobertura
from .conciliacao import conciliar

TIPO = "APURACAO"
AVISO = ("Resumo do CTRL Fiscal - NÃO é a apuração oficial completa. Valores oficiais só do que foi carregado; "
         "cobertura estimada pela regra publicada do recorte incremental.")


def criar_job(s: Session, *, company: CompanyInfo, user_id: str, ambiente: str, pa: str | None, formato: str,
              now: datetime, trace_id: str | None) -> Job:
    job = Job(company_id=company.id, environment=ambiente, type=TIPO, status="QUEUED",
              params={"pa": pa, "format": formato}, company_info=company.as_dict(), processed_count=0, error_count=0,
              fencing_token=0, attempts=0, created_by=user_id, created_at=now)
    s.add(job)
    s.flush()
    audit(s, now, "apuracao.exportacao_agendada", company_id=company.id, actor_id=user_id, target_type="job",
          target_id=job.id, details={"pa": pa, "format": formato, "ambiente": ambiente}, trace_id=trace_id)
    return job


def _fmt(d: datetime | None, tz: ZoneInfo) -> str:
    return d.astimezone(tz).strftime("%d/%m/%Y %H:%M") if d else "-"


def dados(s: Session, company_id: str, ambiente: str, pa: str | None, now: datetime) -> dict:
    cob = cobertura(s, company_id, ambiente, now)
    simulado = s.scalar(select(ApuracaoArquivo.id).where(ApuracaoArquivo.company_id == company_id,
                                                        ApuracaoArquivo.ambiente == ambiente,
                                                        ApuracaoArquivo.simulado.is_(True)).limit(1)) is not None
    pas = sorted({p for (p,) in s.execute(select(ApuracaoCbsRegistro.pa).where(
        ApuracaoCbsRegistro.company_id == company_id, ApuracaoCbsRegistro.ambiente == ambiente).distinct())})
    alvo_pas = [pa] if pa else pas
    return {
        "cobertura": cob, "simulado": simulado, "pas": alvo_pas,
        "carga_parcial": any(a["carga_parcial"] for a in cob["apis"].values()),
        "totais": {p: {api: cbs.totais(s, company_id, ambiente, api, p) for api in ("debitos", "creditos")}
                   for p in alvo_pas},
        "conciliacao": {p: {api: conciliar(s, company_id, ambiente, api, p, cob["apis"][api], 1, 100000)
                            for api in ("debitos", "creditos")} for p in alvo_pas},
        "ibs": ibs.totais(s, company_id, ambiente),
    }


def run(sessions: sessionmaker, clock: Clock, owner: str, job_id: str, token: int, export_dir: str,
        ttl_hours: int = 24) -> str:
    now = clock.now()
    with sessions() as s:
        job = s.get(Job, job_id)
        company = CompanyInfo.from_dict(job.company_info)
        params = job.params or {}
        tz = ZoneInfo(company.timezone)
        d = dados(s, company.id, job.environment, params.get("pa"), now)
        formato = params.get("format", "xlsx")
        os.makedirs(export_dir, exist_ok=True)
        path = os.path.join(export_dir, f"{job_id}.{formato}")
        tmp = path + ".tmp"
        if formato == "pdf":
            _pdf(tmp, company, job.environment, d, tz, now)
        else:
            _xlsx(s, tmp, company, job.environment, params.get("pa"), d, tz, now)
    os.replace(tmp, path)
    local = now.astimezone(tz).strftime("%Y%m%d-%H%M")
    with sessions() as s, s.begin():
        ok = fenced_update(s, Job, job_id, token, owner, status="SUCCEEDED", finished_at=clock.now(), lease_owner=None,
                           lease_expires_at=None, output_path=path, output_expires_at=now + timedelta(hours=ttl_hours),
                           output_name=f"ctrl-fiscal-apuracao-{local}.{formato}",
                           result={"carga_parcial": d["carga_parcial"], "simulado": d["simulado"], "pas": d["pas"]})
    return "SUCCEEDED" if ok else "LOST_LEASE"


def falhar(sessions: sessionmaker, clock: Clock, owner: str, job_id: str, token: int, code: str, msg: str) -> None:
    with sessions() as s, s.begin():
        job = s.get(Job, job_id)
        _add_error(s, job, None, code, msg, 1)
        fenced_update(s, Job, job_id, token, owner, status="FAILED", finished_at=clock.now(), lease_owner=None,
                      lease_expires_at=None)


def _cabecalho(company: CompanyInfo, ambiente: str, d: dict, tz: ZoneInfo, now: datetime) -> list[list]:
    linhas = [["Resumo do CTRL Fiscal - Apuração assistida IBS/CBS"], [AVISO],
              ["Empresa", company.name], ["CNPJ (raiz)", f"{company.cnpj} ({company.cnpj[:8]})"],
              ["Ambiente", ambiente + (" - SIMULAÇÃO (governo simulado, sem validade)" if d["simulado"] else "")],
              ["Gerado em", _fmt(now, tz)],
              ["Situação da carga", "CARGA PARCIAL" if d["carga_parcial"] else "sem lacuna conhecida (estimativa)"]]
    for api, c in d["cobertura"]["apis"].items():
        linhas.append([f"Cobertura {api}", f"{_fmt(c['desde'], tz)} a {_fmt(c['ate'], tz)} | estado {c['estado']} | "
                                          f"última sincronização {_fmt(c['ultima_sincronizacao'], tz)}"])
        for l in c["lacunas"]:
            linhas.append([f"Lacuna {api}", f"{_fmt(l['de'], tz)} a {_fmt(l['ate'], tz)}: {l['texto']}"])
    return linhas


def _xlsx(s: Session, tmp: str, company: CompanyInfo, ambiente: str, pa: str | None, d: dict, tz: ZoneInfo,
          now: datetime) -> None:
    from openpyxl import Workbook

    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Resumo")
    for ln in _cabecalho(company, ambiente, d, tz, now):
        ws.append([_cell(v) for v in ln])
    ws.append([])
    ws.append(["PA", "API", "Registros somados", "Fora dos totais", "Zero por regra do contrato", "Valores"])
    for p, por_api in d["totais"].items():
        for api, t in por_api.items():
            ws.append([p, api, t["registros_somados"], str(t["fora_dos_totais"] or "-"),
                       t["registros_com_zero_por_regra"],
                       "; ".join(f"{k}={v if v is not None else 'não carregado'}" for k, v in t["valores"].items())])
    t = d["ibs"]
    ws.append([])
    ws.append(["IBS (arquivo do portal)", f"{t['lancamentos_somados']} lançamentos de {t['operacoes']} operações",
               str(t["fora_dos_totais"] or "-"),
               "; ".join(f"{k}={v if v is not None else 'não carregado'}" for k, v in t["valores"].items())])
    for api, campos in (("debitos", cbs.CAMPOS_DEBITO), ("creditos", cbs.CAMPOS_CREDITO)):
        w = wb.create_sheet("Débitos" if api == "debitos" else "Créditos")
        w.append(["PA", "Origem", "Documento", "Chave", "Emissão", "Registro", "Atualização", "Situação",
                  "Zero por regra do contrato", *campos])
        q = select(ApuracaoCbsRegistro).where(ApuracaoCbsRegistro.company_id == company.id,
                                             ApuracaoCbsRegistro.ambiente == ambiente, ApuracaoCbsRegistro.api == api)
        if pa:
            q = q.where(ApuracaoCbsRegistro.pa == pa)
        for r in s.scalars(q.order_by(ApuracaoCbsRegistro.pa, ApuracaoCbsRegistro.chave)):
            o = cbs.registro_out(r)
            w.append([_cell(x) for x in (o["pa"], o["origem"], o["documento_nome"] or o["documento"], o["chave"],
                                         o["emissao"], o["registro"], _fmt(o["atualizacao"], tz), o["situacao"],
                                         ", ".join(o["zeros_por_regra"]) or "-",
                                         *[o["valores"][c] for c in campos])])
    w = wb.create_sheet("Conciliação")
    w.append(["PA", "API", "Chave", "Situação", "Documento (vCBS do XML)", "Conferência RTC salva",
              "Oficial (apurado)", "Motivo"])
    for p, por_api in d["conciliacao"].items():
        for api, c in por_api.items():
            for ln in c["itens"]:
                of = ln["oficial"]
                w.append([_cell(x) for x in (p, api, ln["chave"], ln["situacao"],
                                             (ln["documento"] or {}).get("vcbs") if ln["documento"] else "sem documento",
                                             "sem conferência salva",
                                             of.get("apurado") if isinstance(of, dict) else ("várias" if of else "-"),
                                             ln["motivo"] or "")])
    w = wb.create_sheet("IBS lançamentos")
    w.append(["Operação", "Lançamento", "Papel", "Chave de acesso", "Data", "MOV (texto provisório)", "Situação",
              *ibs.IBS_COLUNAS.values()])
    for lan in s.scalars(select(ApuracaoIbsLancamento).where(ApuracaoIbsLancamento.company_id == company.id,
                                                              ApuracaoIbsLancamento.ambiente == ambiente)
                         .order_by(ApuracaoIbsLancamento.operacao_id, ApuracaoIbsLancamento.lancamento_id)):
        o = ibs.lancamento_out(lan)
        w.append([_cell(x) for x in (o["operacao_id"], o["lancamento_id"], o["papel"], o["chave_acesso"],
                                     o["dth_lancto"], o["mov"], o["situacao"], *o["valores"].values())])
    w = wb.create_sheet("Sincronizações")
    w.append(["API", "Status", "Código", "Mensagem", "Tíquete", "Pedido", "Concluída", "Simulado"])
    for sol in s.scalars(select(ApuracaoSolicitacao).where(ApuracaoSolicitacao.company_id == company.id,
                                                            ApuracaoSolicitacao.ambiente == ambiente)
                         .order_by(ApuracaoSolicitacao.created_at)):
        w.append([_cell(x) for x in (sol.api, sol.status, sol.codigo, sol.mensagem, sol.tiquete,
                                     _fmt(sol.solicitado_em, tz), _fmt(sol.finished_at, tz),
                                     "sim" if sol.simulado else "não")])
    w = wb.create_sheet("Arquivos")
    w.append(["Órgão", "Origem", "Nome", "SHA-256", "Bytes", "Status", "Recebido", "Simulado"])
    for a in s.scalars(select(ApuracaoArquivo).where(ApuracaoArquivo.company_id == company.id,
                                                    ApuracaoArquivo.ambiente == ambiente)
                       .order_by(ApuracaoArquivo.recebido_em)):
        w.append([_cell(x) for x in (a.orgao, a.origem, a.nome, a.sha256, a.tamanho, a.status,
                                     _fmt(a.recebido_em, tz), "sim" if a.simulado else "não")])
    wb.save(tmp)


def _pdf(tmp: str, company: CompanyInfo, ambiente: str, d: dict, tz: ZoneInfo, now: datetime) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    st = getSampleStyleSheet()
    els = []
    cab = _cabecalho(company, ambiente, d, tz, now)
    els.append(Paragraph(escape(cab[0][0]), st["Title"]))
    els.append(Paragraph("<b>" + escape(AVISO) + "</b>", st["Normal"]))
    if d["carga_parcial"]:
        els.append(Paragraph("<b>CARGA PARCIAL</b>", st["Heading2"]))
    if d["simulado"]:
        els.append(Paragraph("<b>SIMULAÇÃO - dados do governo simulado, sem validade fiscal</b>", st["Heading2"]))
    els.append(Table([[escape(str(a)), Paragraph(escape(str(b)), st["Normal"])] for a, b in cab[2:]],
                     colWidths=[4.5 * cm, 12.5 * cm],
                     style=TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP")])))
    for p, por_api in d["totais"].items():
        els.append(Spacer(1, 0.4 * cm))
        els.append(Paragraph(f"PA {escape(p)}", st["Heading3"]))
        rows = [["API", "Somados", "Fora dos totais", "Valores (não carregado = -)"]]
        for api, t in por_api.items():
            rows.append([api, str(t["registros_somados"]), str(t["fora_dos_totais"] or "-"),
                         Paragraph(escape("; ".join(f"{k}: {v if v is not None else '-'}"
                                                    for k, v in t["valores"].items())), st["Normal"])])
        conc = {api: c["contagem"] for api, c in d["conciliacao"][p].items()}
        els.append(Table(rows, colWidths=[2.2 * cm, 1.8 * cm, 3 * cm, 10 * cm],
                         style=TableStyle([("FONTSIZE", (0, 0), (-1, -1), 8), ("GRID", (0, 0), (-1, -1), 0.3, "grey"),
                                           ("VALIGN", (0, 0), (-1, -1), "TOP")])))
        els.append(Paragraph(escape("Conciliação: " + "; ".join(f"{api}: {dict(c) or 'sem itens'}"
                                                                  for api, c in conc.items())), st["Normal"]))
    t = d["ibs"]
    els.append(Spacer(1, 0.4 * cm))
    els.append(Paragraph("IBS (arquivo do portal do CGIBS)", st["Heading3"]))
    els.append(Paragraph(escape(f"{t['lancamentos_somados']} lançamentos de {t['operacoes']} operações; fora dos "
                                f"totais: {t['fora_dos_totais'] or '-'}; " + "; ".join(
                                    f"{k}: {v if v is not None else '-'}" for k, v in t["valores"].items())),
                         st["Normal"]))
    SimpleDocTemplate(tmp, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm, topMargin=1.5 * cm,
                      bottomMargin=1.5 * cm, title="Resumo do CTRL Fiscal - Apuração IBS/CBS").build(els)
