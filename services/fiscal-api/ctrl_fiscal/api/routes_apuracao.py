"""Rotas da apuração assistida IBS/CBS (fiscal-api). Permissões separadas:
- apuracao_view: cobertura, sincronizações, débitos, créditos, conciliação, arquivos e lançamentos IBS;
- apuracao_config: pedir consulta CBS (consome cota) e importar o arquivo IBS do portal;
- apuracao_export: gerar e baixar Excel/PDF. (apuracao_guia: reservada, sem rota.)
A configuração (módulo, vínculo à raiz, credencial) é do core e é relida a cada pedido: nada aqui a presume.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ctrl_common.problems import ProblemError, problem_responses, trace_id_for

from ..clients import UpstreamError
from ..domain import bundles as bundles_d
from ..domain import jobs as jobs_d
from ..domain.apuracao import cbs as cbs_d
from ..domain.apuracao import consultas as consultas_d
from ..domain.apuracao import exportacao as export_d
from ..domain.apuracao import ibs as ibs_d
from ..domain.apuracao import pagamentos as pag_d
from ..domain.apuracao.cobertura import cobertura
from ..domain.apuracao.comum import APIS_CBS, DOCUMENTOS, ORIGENS
from ..domain.apuracao.conciliacao import DIRECAO, _doc, conciliar
from ..models import (
    ApuracaoArquivo,
    ApuracaoCbsPagamento,
    ApuracaoCbsRegistro,
    ApuracaoIbsLancamento,
    ApuracaoObservacao,
    ApuracaoSolicitacao,
    Document,
)
from .app import CompanyCtx, company_ctx, ctx, db_session, require_idempotency_key, run_idempotent

router = APIRouter(prefix="/companies/{company_id}/apuracao", tags=["apuracao"])
E = problem_responses(401, 403, 404, 409, 422, 503)
AmbQ = Query(None, pattern="^(mock|restricted|production)$", description="Ambiente (padrão: o do workspace).")
PaQ = Query(None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$", description="Período de apuração AAAA-MM.")
BLOQUEIOS_IMPORTACAO = ("MODULO_DESABILITADO", "VINCULO_RAIZ_AUSENTE", "VINCULO_RAIZ_DE_OUTRO_WORKSPACE",
                        "VINCULO_RAIZ_PENDENTE", "WORKSPACE_INATIVO", "DEMO_OFICIAL")


def _amb(cc: CompanyCtx, ambiente: str | None) -> str:
    return ambiente or cc.company.environment


def _config(request: Request, cc: CompanyCtx) -> dict:
    try:
        cfg = ctx(request).core.apuracao(cc.company.id)
    except UpstreamError:
        raise ProblemError(503, "AUTHZ_UNAVAILABLE", "Configuração da apuração indisponível (core).") from None
    if cfg is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    return cfg


def _modulo(cfg: dict, orgao: str, ambiente: str) -> dict:
    return next(m for m in cfg["modulos"] if m["orgao"] == orgao and m["ambiente"] == ambiente)


def _pagina(q, s: Session, page: int, size: int) -> tuple[list, int]:  # noqa: ANN001
    total = s.scalar(select(func.count()).select_from(q.subquery()))
    return list(s.scalars(q.offset((page - 1) * size).limit(size))), total


# ------------------------------------------------------------------------------------------- estado
@router.get("/estado", responses=E, summary="Painel da apuração: módulos, cobertura (inferida), lacunas, cota e "
                                            "últimas sincronizações. Nunca \"apuração completa\".")
def estado(request: Request, ambiente: str | None = AmbQ, cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
           s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    cfg = _config(request, cc)
    now = ctx(request).clock.now()
    cbs_mod, ibs_mod = _modulo(cfg, "CBS", amb), _modulo(cfg, "IBS", amb)
    sols = s.scalars(select(ApuracaoSolicitacao).where(ApuracaoSolicitacao.company_id == cc.company.id,
                                                       ApuracaoSolicitacao.ambiente == amb)
                     .order_by(ApuracaoSolicitacao.created_at.desc()).limit(10)).all()
    pas = sorted({p for (p,) in s.execute(select(ApuracaoCbsRegistro.pa).where(
        ApuracaoCbsRegistro.company_id == cc.company.id, ApuracaoCbsRegistro.ambiente == amb).distinct())},
        reverse=True)
    return {"ambiente": amb, "cnpj_raiz": cfg["cnpj_raiz"], "modulos": {"CBS": cbs_mod, "IBS": ibs_mod},
            "cobertura": cobertura(s, cc.company.id, amb, now, cbs_mod),
            "cota": consultas_d.cota_usada(s, cfg["cnpj_raiz"], amb, now),
            "ultimas_solicitacoes": [consultas_d.solicitacao_out(x) for x in sols],
            "periodos": pas, "ibs": ibs_d.totais(s, cc.company.id, amb),
            "pode_consultar": not cbs_mod["bloqueios"] and "apuracao_config" in cc.permissions,
            "pode_importar_ibs": not [b for b in ibs_mod["bloqueios"] if b in BLOQUEIOS_IMPORTACAO]
            and "apuracao_config" in cc.permissions,
            "pode_exportar": "apuracao_export" in cc.permissions,
            "tabelas": {"documentos": DOCUMENTOS, "origens": ORIGENS}}


# ------------------------------------------------------------------------------------------- CBS
class ConsultaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # pagamentos/recolhimentos: só no ambiente Simulação (documentadas; liberação pela RFB não confirmada)
    api: Literal["debitos", "creditos", "pagamentos", "recolhimentos"]
    ambiente: Literal["mock", "restricted", "production"]


@router.post("/cbs/consultas", status_code=202, responses=E,
             summary="Agenda uma consulta CBS (consome 1 das 4 chamadas do dia por API). O worker envia, acompanha "
                     "o tíquete e grava o arquivo bruto e tratado.")
def pedir_consulta(body: ConsultaIn, request: Request, key: str = Depends(require_idempotency_key),
                   cc: CompanyCtx = Depends(company_ctx("apuracao_config")), s: Session = Depends(db_session)) -> dict:
    cfg = _config(request, cc)
    mod = _modulo(cfg, "CBS", body.ambiente)
    if mod["bloqueios"]:
        raise ProblemError(409, "APURACAO_BLOQUEADA", "A configuração atual não permite consultar a CBS neste "
                           "ambiente. Nada foi agendado.",
                           errors=[{"field": "ambiente", "code": b, "message": b} for b in mod["bloqueios"]])
    now = ctx(request).clock.now()

    def action() -> tuple[int, dict]:
        try:
            sol = consultas_d.criar(s, company_id=cc.company.id, ambiente=body.ambiente, raiz=cfg["cnpj_raiz"],
                                    api=body.api, origem="MANUAL", user_id=cc.user_id, now=now,
                                    trace_id=trace_id_for(request))
        except IntegrityError:
            raise ProblemError(409, "CONSULTA_EM_ANDAMENTO", "Já existe consulta em andamento.") from None
        return 202, consultas_d.solicitacao_out(sol) | {"created_at": sol.created_at.isoformat(),
                                                        "proxima_em": sol.proxima_em.isoformat()}

    _, out = run_idempotent(s, cc, "apuracao.cbs.consulta", key, body.model_dump(), now, action)
    return out


@router.get("/cbs/conexao", responses=E,
            summary="Conexão CBS da credencial atual: consulta autorizada (ou recusada) e última sincronização "
                    "concluída, só pelo que o órgão respondeu. Não consulta o órgão.")
def conexao_cbs(request: Request, ambiente: str | None = AmbQ,
                cc: CompanyCtx = Depends(company_ctx(("apuracao_config", "apuracao_view"))),
                s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    mod = _modulo(_config(request, cc), "CBS", amb)
    desde = mod.get("credencial_atualizada_em") if mod.get("credencial_presente") else None
    if isinstance(desde, str):
        desde = datetime.fromisoformat(desde.replace("Z", "+00:00"))
    return {"ambiente": amb} | consultas_d.conexao(s, cc.company.id, amb, desde)


@router.get("/cbs/solicitacoes", responses=E, summary="Sincronizações CBS: tíquete, situação, erros e arquivo.")
def solicitacoes(ambiente: str | None = AmbQ, api: str | None = Query(None, pattern="^(debitos|creditos|pagamentos|recolhimentos)$"),
                 page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                 cc: CompanyCtx = Depends(company_ctx("apuracao_view")), s: Session = Depends(db_session)) -> dict:
    q = select(ApuracaoSolicitacao).where(ApuracaoSolicitacao.company_id == cc.company.id,
                                          ApuracaoSolicitacao.ambiente == _amb(cc, ambiente))
    if api:
        q = q.where(ApuracaoSolicitacao.api == api)
    itens, total = _pagina(q.order_by(ApuracaoSolicitacao.created_at.desc()), s, page, page_size)
    return {"items": [consultas_d.solicitacao_out(x) for x in itens], "total": total, "page": page,
            "page_size": page_size}


@router.get("/cbs/registros", responses=E, summary="Débitos ou créditos CBS (estado atual por identidade candidata), "
                                                   "com totais só do que é único e sem conflito.")
def registros(api: str = Query(..., pattern="^(debitos|creditos)$"), ambiente: str | None = AmbQ,
              pa: str | None = PaQ, situacao: str | None = Query(None, pattern="^(ATUAL|CONFLITO|AMBIGUO)$"),
              chave: str | None = Query(None, max_length=100), page: int = Query(1, ge=1),
              page_size: int = Query(50, ge=1, le=200), cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
              s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    q = select(ApuracaoCbsRegistro).where(ApuracaoCbsRegistro.company_id == cc.company.id,
                                          ApuracaoCbsRegistro.ambiente == amb, ApuracaoCbsRegistro.api == api)
    if pa:
        q = q.where(ApuracaoCbsRegistro.pa == pa)
    if situacao:
        q = q.where(ApuracaoCbsRegistro.situacao == situacao)
    if chave:
        q = q.where(ApuracaoCbsRegistro.chave == chave)
    itens, total = _pagina(q.order_by(ApuracaoCbsRegistro.pa.desc(), ApuracaoCbsRegistro.chave,
                                      ApuracaoCbsRegistro.origem), s, page, page_size)
    return {"items": [cbs_d.registro_out(r) for r in itens], "total": total, "page": page, "page_size": page_size,
            "totais": cbs_d.totais(s, cc.company.id, amb, api, pa),
            "nota": "Campo de valor omitido no registro recebido = 0 por regra do contrato (marcado). Período ou API "
                    "não carregado não aparece como 0."}


NAO_INFORMADO_REGISTRO = {
    "debitos": ["Situação \"Extinto/Não extinto\" como campo: o contrato traz só os valores (extinto e saldo "
                "devedor).",
                "Extinção por forma (pagamento pelo contribuinte, RAD, split payment, compensação com créditos).",
                "Débitos aguardando processamento: a API só devolve débitos já processados (com registro)."],
    "creditos": ["Situação \"Apropriado/Não apropriado\" como campo: o contrato traz só os valores.",
                 "Forma de apropriação (split payment, recolhimento como adquirente, outras)."],
}


@router.get("/cbs/registros/{registro_id}", responses=E,
            summary="Detalhe de um débito ou crédito CBS: valores oficiais, documento de origem no CTRL (pela chave) e "
                    "RAD vinculados à operação (pela chave do documento). Nada é deduzido dos vínculos.")
def registro_detalhe(registro_id: str, cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
                     s: Session = Depends(db_session)) -> dict:
    r = s.get(ApuracaoCbsRegistro, registro_id)
    if r is None or r.company_id != cc.company.id:
        raise ProblemError(404, "REGISTRO_NOT_FOUND", "Registro não encontrado.")
    d = s.scalar(select(Document).where(Document.company_id == cc.company.id, Document.environment == r.ambiente,
                                        Document.direction == DIRECAO[r.api], Document.access_key == r.chave).limit(1))
    return {"registro": cbs_d.registro_out(r), "documento_ctrl": _doc(d) if d is not None else None,
            "documento_ctrl_motivo": None if d is not None else (
                "Documento não está no CTRL (só NFS-e do workspace é importada; NF-e, CT-e e notas de filiais não "
                "entram)."),
            "rad_vinculados": pag_d.vinculados(s, cc.company.id, r.ambiente, r.chave, r.api),
            "rad_vinculados_nota": ("RAD ligado pela chave do documento (composição oficial). É informação de "
                                    "arrecadação: o saldo e o valor extinto/apropriado acima vêm só do registro "
                                    "oficial, nunca da soma dos RAD."),
            "nao_informado": NAO_INFORMADO_REGISTRO[r.api]}


@router.get("/cbs/pagamentos", responses=E,
            summary="Itens de pagamentos (PCONT e RAD recebidos) ou de recolhimentos como adquirente (RAD), como "
                    "vieram. Sem alocação nem saldo não utilizado (o contrato não informa).")
def pagamentos(api: str = Query("pagamentos", pattern="^(pagamentos|recolhimentos)$"), ambiente: str | None = AmbQ,
               pa: str | None = PaQ, tipo: int | None = Query(None, ge=1, le=2),
               chave: str | None = Query(None, max_length=100), page: int = Query(1, ge=1),
               page_size: int = Query(50, ge=1, le=200), cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
               s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    q = select(ApuracaoCbsPagamento).where(ApuracaoCbsPagamento.company_id == cc.company.id,
                                           ApuracaoCbsPagamento.ambiente == amb, ApuracaoCbsPagamento.api == api)
    if pa:
        q = q.where(ApuracaoCbsPagamento.pa == pa)
    if tipo:
        q = q.where(ApuracaoCbsPagamento.tipo == tipo)
    if chave:
        q = q.where(ApuracaoCbsPagamento.chave_dfe == chave)
    itens, total = _pagina(q.order_by(ApuracaoCbsPagamento.data_arrecadacao.desc(), ApuracaoCbsPagamento.numero_darf,
                                      ApuracaoCbsPagamento.sequencial), s, page, page_size)
    return {"items": [pag_d.pagamento_out(p) for p in itens], "total": total, "page": page, "page_size": page_size,
            "totais": pag_d.totais(s, cc.company.id, amb, pa), "somente_simulacao": amb == "mock",
            "liberacao": "Documentada pela RFB; liberação não confirmada: só o governo simulado responde nesta versão.",
            "nao_informado": pag_d.NAO_INFORMADO}


@router.get("/cbs/resumo", responses=E,
            summary="Resumo do período em blocos SEPARADOS: débitos (apurado, extinto, saldo devedor), créditos "
                    "(a apropriar, apropriado, utilizado, saldo credor) e pagamentos arrecadados. O resultado da "
                    "apuração não vem no contrato e não é calculado.")
def resumo(pa: str = Query(..., pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"), ambiente: str | None = AmbQ,
           cc: CompanyCtx = Depends(company_ctx("apuracao_view")), s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    return {"pa": pa, "ambiente": amb,
            "debitos": cbs_d.totais(s, cc.company.id, amb, "debitos", pa),
            "creditos": cbs_d.totais(s, cc.company.id, amb, "creditos", pa),
            "pagamentos": pag_d.totais(s, cc.company.id, amb, pa),
            "resultado_apuracao": {"valor": None, "situacao": "NAO_INFORMADO",
                                   "motivo": "O resultado da apuração (débitos menos créditos apropriados, com ajustes "
                                             "e extinções do período) é mostrado no portal, mas não vem nas APIs de "
                                             "débitos e créditos. O CTRL não o calcula."},
            "avisos": ["Saldo devedor, resultado da apuração e pagamentos são grandezas diferentes: não se somam nem "
                       "se substituem.",
                       "Pagamento arrecadado não extingue débito por conta própria: a extinção vem só do registro de "
                       "débito (campo extinto).",
                       "Crédito só aparece apropriado quando o registro oficial de crédito diz apropriado; nota de "
                       "compra no CTRL não gera crédito.",
                       "Guia gerada não é pagamento: só a arrecadação informada pelo órgão aparece em pagamentos."]}


@router.get("/cbs/registros/{registro_id}/versoes", responses=E,
            summary="Todas as observações (versões) recebidas para a identidade do registro, com o resultado.")
def versoes(registro_id: str, cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
            s: Session = Depends(db_session)) -> dict:
    r = s.get(ApuracaoCbsRegistro, registro_id)
    if r is None or r.company_id != cc.company.id:
        raise ProblemError(404, "REGISTRO_NOT_FOUND", "Registro não encontrado.")
    obs = s.scalars(select(ApuracaoObservacao).where(ApuracaoObservacao.identidade == r.identidade,
                                                     ApuracaoObservacao.company_id == cc.company.id)
                    .order_by(ApuracaoObservacao.id)).all()
    arqs = {a.id: a for a in s.scalars(select(ApuracaoArquivo).where(
        ApuracaoArquivo.id.in_({o.arquivo_id for o in obs})))} if obs else {}
    return {"registro": cbs_d.registro_out(r), "versoes": [
        {"id": o.id, "resultado": o.resultado, "atual": o.id == r.observacao_id,
         "conflito": o.id == r.conflito_observacao_id, "conteudo": o.conteudo, "posicao": o.posicao,
         "arquivo": {"id": o.arquivo_id, "sha256": arqs[o.arquivo_id].sha256,
                     "recebido_em": arqs[o.arquivo_id].recebido_em} if o.arquivo_id in arqs else None}
        for o in sorted(obs, key=lambda o: (arqs[o.arquivo_id].recebido_em if o.arquivo_id in arqs else None, o.posicao))]}


@router.get("/conciliacao", responses=E,
            summary="Conciliação pela chave: documento (vCBS do XML) x conferência RTC salva x apuração oficial.")
def conciliacao(request: Request, pa: str = Query(..., pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"),
                api: str = Query("debitos", pattern="^(debitos|creditos)$"), ambiente: str | None = AmbQ,
                situacao: str | None = Query(None, pattern="^(CASADO|DIVERGENTE|SO_NO_OFICIAL|SO_NO_CTRL|"
                                                           "AGUARDANDO_CARGA|AMBIGUO)$"),
                page: int = Query(1, ge=1), page_size: int = Query(100, ge=1, le=500),
                cc: CompanyCtx = Depends(company_ctx("apuracao_view")), s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    cob = cobertura(s, cc.company.id, amb, ctx(request).clock.now())
    return conciliar(s, cc.company.id, amb, api, pa, cob["apis"][api], page, page_size, situacao) | {
        "cobertura": cob["apis"][api]}


@router.get("/arquivos", responses=E, summary="Arquivos brutos recebidos (consulta CBS ou upload IBS), com sha256.")
def arquivos(ambiente: str | None = AmbQ, orgao: str | None = Query(None, pattern="^(CBS|IBS)$"),
             page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
             cc: CompanyCtx = Depends(company_ctx("apuracao_view")), s: Session = Depends(db_session)) -> dict:
    q = select(ApuracaoArquivo).where(ApuracaoArquivo.company_id == cc.company.id,
                                      ApuracaoArquivo.ambiente == _amb(cc, ambiente))
    if orgao:
        q = q.where(ApuracaoArquivo.orgao == orgao)
    itens, total = _pagina(q.order_by(ApuracaoArquivo.recebido_em.desc()), s, page, page_size)
    return {"items": [_arquivo_out(a) for a in itens], "total": total, "page": page, "page_size": page_size}


def _arquivo_out(a: ApuracaoArquivo) -> dict:
    return {"id": a.id, "orgao": a.orgao, "api": a.api, "origem": a.origem, "nome": a.nome, "sha256": a.sha256,
            "tamanho": a.tamanho, "simulado": a.simulado, "contrato": a.contrato, "gerado_em": a.gerado_em,
            "tipo_solicitacao": a.tipo_solicitacao, "periodo_inicio": a.periodo_inicio, "periodo_fim": a.periodo_fim,
            "status": a.status, "resumo": a.resumo, "erros": a.erros, "recebido_em": a.recebido_em,
            "solicitacao_id": a.solicitacao_id}


# ------------------------------------------------------------------------------------------- IBS
@router.post("/ibs/arquivos", status_code=201, responses=problem_responses(401, 403, 409, 413, 422, 503),
             summary="Importa o arquivo JSON da Apuração Assistida do IBS baixado no portal do CGIBS (MOC v1.10, "
                     "Anexo I). Bruto guardado; mesmo arquivo de novo não duplica.")
async def importar_ibs(request: Request, arquivo: UploadFile = File(...),
                       ambiente: Literal["mock", "restricted", "production"] = Form(...),
                       cc: CompanyCtx = Depends(company_ctx("apuracao_config")),
                       s: Session = Depends(db_session)) -> dict:
    c = ctx(request)
    cfg = _config(request, cc)
    bl = [b for b in _modulo(cfg, "IBS", ambiente)["bloqueios"] if b in BLOQUEIOS_IMPORTACAO]
    if bl:
        raise ProblemError(409, "APURACAO_BLOQUEADA", "O módulo IBS não está liberado para importação neste "
                           "ambiente. Nada foi importado.",
                           errors=[{"field": "ambiente", "code": b, "message": b} for b in bl])
    dados = await arquivo.read(c.settings.upload_max_bytes + 1)
    if len(dados) > c.settings.upload_max_bytes:
        raise ProblemError(413, "PAYLOAD_TOO_LARGE", "Arquivo excede o limite configurado.")
    if not dados.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
        raise ProblemError(422, "UNSUPPORTED_FILE", "Envie o arquivo JSON do portal do CGIBS.")
    now = c.clock.now()
    try:
        arq, novo = ibs_d.integrar(s, company_id=cc.company.id, ambiente=ambiente, raiz=cfg["cnpj_raiz"], dados=dados,
                                   nome=arquivo.filename or "ibs.json", now=now, enviado_por=cc.user_id)
        if novo:
            from ..domain.common import audit  # noqa: PLC0415

            audit(s, now, "apuracao.ibs_importado", company_id=cc.company.id, actor_id=cc.user_id,
                  target_type="apuracao_arquivo", target_id=arq.id, trace_id=trace_id_for(request),
                  details={"sha256": arq.sha256, "status": arq.status, "resumo": arq.resumo, "ambiente": ambiente})
        s.commit()
    except IntegrityError:
        s.rollback()
        raise ProblemError(409, "IMPORTACAO_CONCORRENTE", "Outra importação gravou os mesmos lançamentos ao mesmo "
                                                          "tempo. Envie o arquivo de novo.") from None
    return _arquivo_out(arq) | {"novo": novo, "pendencias_contrato": ibs_d.PENDENCIAS}


@router.get("/ibs/lancamentos", responses=E, summary="Lançamentos IBS (linhas imutáveis) e saldos = soma das linhas "
                                                     "válidas.")
def lancamentos(ambiente: str | None = AmbQ, operacao_id: int | None = Query(None, ge=0),
                situacao: str | None = Query(None, pattern="^(VALIDO|CONFLITO|AMBIGUO)$"),
                chave: str | None = Query(None, max_length=60), page: int = Query(1, ge=1),
                page_size: int = Query(50, ge=1, le=200), cc: CompanyCtx = Depends(company_ctx("apuracao_view")),
                s: Session = Depends(db_session)) -> dict:
    amb = _amb(cc, ambiente)
    q = select(ApuracaoIbsLancamento).where(ApuracaoIbsLancamento.company_id == cc.company.id,
                                            ApuracaoIbsLancamento.ambiente == amb)
    if operacao_id is not None:
        q = q.where(ApuracaoIbsLancamento.operacao_id == operacao_id)
    if situacao:
        q = q.where(ApuracaoIbsLancamento.situacao == situacao)
    if chave:
        q = q.where(ApuracaoIbsLancamento.chave_acesso == chave)
    itens, total = _pagina(q.order_by(ApuracaoIbsLancamento.operacao_id, ApuracaoIbsLancamento.lancamento_id),
                           s, page, page_size)
    return {"items": [ibs_d.lancamento_out(x) for x in itens], "total": total, "page": page, "page_size": page_size,
            "totais": ibs_d.totais(s, cc.company.id, amb, operacao_id)}


# ------------------------------------------------------------------------------------------- exportação
class ExportacaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ambiente: Literal["mock", "restricted", "production"]
    formato: Literal["xlsx", "pdf"] = "xlsx"
    pa: str | None = None


@router.post("/exportacoes", status_code=202, responses=E,
             summary="Gera Excel ou PDF \"Resumo do CTRL Fiscal\" (cobertura no cabeçalho; CARGA PARCIAL quando for o "
                     "caso).")
def exportar(body: ExportacaoIn, request: Request, cc: CompanyCtx = Depends(company_ctx("apuracao_export")),
             s: Session = Depends(db_session)) -> dict:
    import re  # noqa: PLC0415

    if body.pa is not None and not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", body.pa):
        raise ProblemError(422, "VALIDATION_ERROR", "pa deve ser AAAA-MM.")
    job = export_d.criar_job(s, company=cc.company, user_id=cc.user_id, ambiente=body.ambiente, pa=body.pa,
                             formato=body.formato, now=ctx(request).clock.now(), trace_id=trace_id_for(request))
    s.commit()
    return {"job_id": job.id, "status": "QUEUED"}


def _job_apuracao(s: Session, cc: CompanyCtx, job_id: str):  # noqa: ANN202
    j = jobs_d.get_job(s, cc.company, job_id)
    if j.type != export_d.TIPO:
        raise ProblemError(404, "JOB_NOT_FOUND", "Exportação não encontrada.")
    return j


@router.get("/exportacoes/{job_id}", responses=E, summary="Situação da exportação.")
def exportacao(job_id: str, cc: CompanyCtx = Depends(company_ctx("apuracao_export")),
               s: Session = Depends(db_session)) -> dict:
    return jobs_d.job_out(s, _job_apuracao(s, cc, job_id))


@router.post("/exportacoes/{job_id}/download-ticket", responses=E,
             summary="Ticket de uso único (60 s) para baixar a exportação por POST de formulário.")
def exportacao_ticket(job_id: str, request: Request, cc: CompanyCtx = Depends(company_ctx("apuracao_export")),
                      s: Session = Depends(db_session)) -> dict:
    from .routes import _job_file  # noqa: PLC0415

    j = _job_apuracao(s, cc, job_id)
    _job_file(j, request)
    ticket, exp = bundles_d.issue_ticket(s, j, cc.user_id, cc.session_id or "", ctx(request).clock.now())
    s.commit()
    return {"ticket": ticket, "expires_at": exp, "method": "POST",
            "action": f"/api/fiscal/v1/companies/{cc.company.id}/jobs/{job_id}/download-file", "field": "ticket"}


__all__ = ["router", "APIS_CBS"]
