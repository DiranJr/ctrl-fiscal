"""Perfis de serviço do workspace (revisão pelo usuário autorizado) e rotas internas usadas pelo fiscal-api
(preparação a partir das notas emitidas e consulta do perfil aplicado a um rascunho)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ctrl_common import dominios
from ctrl_common.problems import ProblemError, problem_responses, trace_id_for

from . import perfis_servico as ps
from .app import CompanyAccess, audit, company_access, ctx, db_session
from .models import Company, ServiceProfile, ServiceProfileVersion

router = APIRouter(tags=["service-profiles"])
internal = APIRouter(prefix="/internal/v1", include_in_schema=False)
ERRS = problem_responses(401, 403, 404, 409, 422)


class Strict(BaseModel):
    model_config = {"extra": "forbid"}


class IbsCbsRegular(Strict):
    cst: str = Field(pattern=r"^[0-9]{3}$")
    class_code: str = Field(pattern=r"^[0-9]{6}$")


class IbsCbsProfile(Strict):
    operation_indicator: str = Field(pattern=r"^[0-9]{6}$", description="cIndOp (Anexo C; com a NT 009, Anexo VII)")
    cst: str = Field(pattern=r"^[0-9]{3}$", description="CST = 3 primeiros dígitos do cClassTrib (E0959)")
    class_code: str = Field(pattern=r"^[0-9]{6}$", description="cClassTrib (tabela oficial para NFS-e)")
    personal_use: str | None = Field(None, pattern="^[01]$", description="indFinal")
    regular: IbsCbsRegular | None = Field(None, description="gTribRegular, só quando a classificação exige")


class ServiceProfileIn(Strict):
    name: str = Field(min_length=2, max_length=120)
    national_code: str = Field(pattern=r"^[0-9]{6}$")
    municipal_code: str | None = Field(None, pattern=r"^[0-9A-Za-z]{1,20}$")
    nbs_code: str | None = Field(None, pattern=r"^[0-9]{9}$")
    description: str | None = Field(None, max_length=2000)
    issqn_taxation: str | None = Field(None, pattern="^(TAXABLE|IMMUNE|EXPORT|NOT_INCIDENT)$")
    pis_cofins_cst: str | None = Field(None, pattern=r"^[0-9]{2}$")
    ibs_cbs: IbsCbsProfile | None = None
    source: str | None = Field(None, max_length=300)
    valid_from: date | None = None
    valid_to: date | None = None


class ServiceProfilePatch(ServiceProfileIn):
    name: str | None = Field(None, min_length=2, max_length=120)  # type: ignore[assignment]
    national_code: str | None = Field(None, pattern=r"^[0-9]{6}$")  # type: ignore[assignment]
    is_active: bool | None = Field(None, description="Compatibilidade: false inativa, true reativa (volta à revisão).")
    expected_version: int = Field(ge=1)


class VersionRef(Strict):
    expected_version: int = Field(ge=1)


class ApproveIn(VersionRef):
    valid_from: date | None = Field(None, description="Início da vigência (padrão: hoje).")
    note: str | None = Field(None, max_length=500)


def profile_out(p: ServiceProfile, company: Company | None, hoje: date) -> dict:
    pend = ps.pendencias(p, company, hoje)
    return {"id": p.id, "name": p.name, "national_code": p.national_code, "municipal_code": p.municipal_code,
            "nbs_code": p.nbs_code, "description": p.description, "issqn_taxation": p.issqn_taxation,
            "pis_cofins_cst": p.pis_cofins_cst, "ibs_cbs": p.ibs_cbs, "source": p.source, "is_active": p.is_active,
            "status": p.status, "origin_key": p.origin_key, "evidence": p.evidence, "field_sources": p.field_sources or {},
            "suggestions": p.suggestions or [], "valid_from": p.valid_from, "valid_to": p.valid_to,
            "approved_by": p.approved_by, "approved_at": p.approved_at, "version": p.version, "updated_at": p.updated_at,
            "descriptions": ps.descricoes(p), "pending": pend,
            "can_approve": p.status == "PENDING_REVIEW" and not [i for i in pend if i["severity"] == "error"]}


def _check_codes(data: dict) -> None:
    """Formato/existência nas tabelas oficiais na gravação (a compatibilidade completa vira pendência)."""
    errs = []
    if data.get("national_code") and not dominios.servico_nacional(data["national_code"]):
        errs.append({"field": "national_code", "code": "E0310", "message": "cTribNac não existe na lista nacional (Anexo B)."})
    if data.get("nbs_code") and not dominios.nbs(data["nbs_code"]):
        errs.append({"field": "nbs_code", "code": "E0316", "message": "cNBS não existe na tabela NBS (Anexo B)."})
    ibs = data.get("ibs_cbs")
    if ibs:
        if not dominios.cindop_valido(ibs["operation_indicator"]):
            errs.append({"field": "ibs_cbs.operation_indicator", "code": "E0901", "message": "cIndOp fora das tabelas oficiais (Anexo C nem Anexo VII da NT 009)."})
        c = ps.classificacao(ibs["class_code"])
        if c is None:
            errs.append({"field": "ibs_cbs.class_code", "code": "E0958",
                         "message": "cClassTrib inexistente na tabela oficial para NFS-e."})
        elif c["cst"] != ibs["cst"]:
            errs.append({"field": "ibs_cbs.cst", "code": "E0959", "message": "CST deve ser os 3 primeiros dígitos do cClassTrib."})
    if data.get("valid_from") and data.get("valid_to") and data["valid_to"] < data["valid_from"]:
        errs.append({"field": "valid_to", "code": "VIGENCIA", "message": "Fim da vigência anterior ao início."})
    if errs:
        raise ProblemError(422, "SERVICE_PROFILE_INVALID", "Perfil de serviço inválido.", errors=errs)


def _get(s: Session, company_id: str, profile_id: str, lock: bool = True) -> ServiceProfile:
    q = select(ServiceProfile).where(ServiceProfile.id == profile_id, ServiceProfile.company_id == company_id)
    p = s.scalar(q.with_for_update() if lock else q)
    if p is None:
        raise ProblemError(404, "SERVICE_PROFILE_NOT_FOUND", "Perfil de serviço não encontrado.")
    return p


def _versao(p: ServiceProfile, expected: int) -> None:
    if expected != p.version:
        raise ProblemError(409, "VERSION_CONFLICT", "Perfil alterado por outra pessoa. Recarregue antes de salvar.")


def _today(request: Request, company: Company) -> date:
    from zoneinfo import ZoneInfo

    return ctx(request).clock.now().astimezone(ZoneInfo(company.timezone or "America/Sao_Paulo")).date()


# ---------------------------------------------------------------- rotas públicas
@router.get("/companies/{company_id}/service-profiles", responses=ERRS,
            summary="Perfis de serviço do workspace, com descrições oficiais dos códigos, origem dos campos e pendências.")
def list_profiles(company_id: str, request: Request, acc: CompanyAccess = Depends(company_access("view")),
                  s: Session = Depends(db_session)) -> list[dict]:
    c = s.get(Company, acc.company.id)
    hoje = _today(request, c)
    rows = s.scalars(select(ServiceProfile).where(ServiceProfile.company_id == c.id)
                     .order_by(ServiceProfile.status != "PENDING_REVIEW", ServiceProfile.status, ServiceProfile.name))
    return [profile_out(p, c, hoje) for p in rows]


@router.get("/companies/{company_id}/service-profiles/{profile_id}/versions", responses=ERRS,
            summary="Histórico completo do perfil (conteúdo de cada versão, ação, responsável e horário).")
def versions(company_id: str, profile_id: str, acc: CompanyAccess = Depends(company_access("view")),
             s: Session = Depends(db_session)) -> list[dict]:
    p = _get(s, acc.company.id, profile_id, lock=False)
    return [{"version": v.version, "action": v.action, "snapshot": v.snapshot, "actor_type": v.actor_type,
             "actor_id": v.actor_id, "created_at": v.created_at}
            for v in s.scalars(select(ServiceProfileVersion).where(ServiceProfileVersion.profile_id == p.id)
                               .order_by(ServiceProfileVersion.version.desc()))]


@router.post("/companies/{company_id}/service-profiles", status_code=201, responses=ERRS,
             summary="Cadastra perfil manual (fica pendente de revisão).")
def create_profile(company_id: str, body: ServiceProfileIn, request: Request,
                   acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    data = body.model_dump()
    _check_codes(data)
    now = ctx(request).clock.now()
    data["ibs_cbs"] = _ibs(data.get("ibs_cbs"))
    preenchidos = [k for k, v in data.items() if v not in (None, "")]
    p = ServiceProfile(company_id=acc.company.id, **data, is_active=True, status="PENDING_REVIEW", version=1,
                       field_sources=ps.fontes_usuario(preenchidos, acc.user.id, now), created_by=acc.user.id,
                       updated_by=acc.user.id, created_at=now, updated_at=now)
    s.add(p)
    s.flush()
    ps.registrar_versao(s, p, "created", now, acc.user.id)
    audit(s, now, "service_profile.created", actor_id=acc.user.id, company_id=acc.company.id,
          target_type="service_profile", target_id=p.id, details={"version": 1, "fields": preenchidos},
          trace_id=trace_id_for(request))
    s.commit()
    return profile_out(p, s.get(Company, acc.company.id), _today(request, acc.company))


def _ibs(v: dict | None) -> dict | None:
    if not v:
        return None
    return {k: x for k, x in v.items() if not (k in ("regular", "personal_use") and x in (None, {}))}


def _jsonable(v):  # noqa: ANN001, ANN202
    return v.isoformat() if isinstance(v, date) else v


@router.patch("/companies/{company_id}/service-profiles/{profile_id}", responses=ERRS,
              summary="Edita o perfil. Perfil aprovado volta a 'pendente de revisão' (nova versão).")
def patch_profile(company_id: str, profile_id: str, body: ServiceProfilePatch, request: Request,
                  acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    p = _get(s, acc.company.id, profile_id)
    changes = body.model_dump(exclude_unset=True)
    _versao(p, changes.pop("expected_version"))
    ativo = changes.pop("is_active", None)
    if ativo is False:
        return _set_status(s, request, acc, p, "INACTIVE", "inactivated")
    if ativo is True and p.status == "INACTIVE":
        return _set_status(s, request, acc, p, "PENDING_REVIEW", "reactivated")
    if "ibs_cbs" in changes:
        changes["ibs_cbs"] = _ibs(changes["ibs_cbs"])
    merged = {k: getattr(p, k) for k in ps.CAMPOS} | changes
    _check_codes(merged)
    alterados = {k: {"de": _jsonable(getattr(p, k)), "para": _jsonable(v)} for k, v in changes.items() if getattr(p, k) != v}
    if not alterados:
        return profile_out(p, s.get(Company, acc.company.id), _today(request, acc.company))
    now = ctx(request).clock.now()
    for k in alterados:
        setattr(p, k, changes[k])
    p.field_sources = ps.fontes_usuario(list(alterados), acc.user.id, now, p.field_sources)
    estava_aprovado = p.status == "APPROVED"
    if p.status == "APPROVED":
        p.status, p.approved_by, p.approved_at = "PENDING_REVIEW", None, None
    p.version += 1
    p.updated_by, p.updated_at = acc.user.id, now
    ps.registrar_versao(s, p, "updated", now, acc.user.id)
    audit(s, now, "service_profile.updated", actor_id=acc.user.id, company_id=acc.company.id,
          target_type="service_profile", target_id=p.id,
          details={"version": p.version, "changes": alterados, "approval_revoked": estava_aprovado},
          trace_id=trace_id_for(request))
    s.commit()
    return profile_out(p, s.get(Company, acc.company.id), _today(request, acc.company))


@router.post("/companies/{company_id}/service-profiles/{profile_id}/approve", responses=ERRS,
             summary="Aprova o perfil revisado: exige que não haja pendência bloqueante; confirma a origem dos campos.")
def approve(company_id: str, profile_id: str, body: ApproveIn, request: Request,
            acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    p = _get(s, acc.company.id, profile_id)
    _versao(p, body.expected_version)
    company = s.get(Company, acc.company.id)
    hoje = _today(request, company)
    if p.status != "PENDING_REVIEW":
        raise ProblemError(409, "SERVICE_PROFILE_NOT_PENDING", f"Perfil em {p.status}: só um perfil pendente de "
                                                               "revisão pode ser aprovado.")
    blk = ps.bloqueios(p, company, hoje)
    if blk:
        raise ProblemError(409, "SERVICE_PROFILE_HAS_PENDENCIES", "O perfil ainda tem dados obrigatórios ausentes ou "
                                                                  "incompatíveis.",
                           errors=[{"field": i["field"], "code": i["code"], "message": i["message"]} for i in blk])
    now = ctx(request).clock.now()
    preenchidos = [k for k in ps.CAMPOS if getattr(p, k) not in (None, "")]
    confirmados = {}
    for k in preenchidos:
        src = dict((p.field_sources or {}).get(k) or {"origem": "usuario"})
        src.update(confirmado_por=acc.user.id, em=now.isoformat())
        confirmados[k] = src
    p.field_sources = {**(p.field_sources or {}), **confirmados}
    p.valid_from = body.valid_from or p.valid_from or hoje
    p.status, p.approved_by, p.approved_at = "APPROVED", acc.user.id, now
    p.version += 1
    p.updated_by, p.updated_at = acc.user.id, now
    ps.registrar_versao(s, p, "approved", now, acc.user.id)
    audit(s, now, "service_profile.approved", actor_id=acc.user.id, company_id=acc.company.id,
          target_type="service_profile", target_id=p.id,
          details={"version": p.version, "valid_from": p.valid_from.isoformat(), "confirmed_fields": preenchidos,
                   "note": body.note}, trace_id=trace_id_for(request))
    s.commit()
    return profile_out(p, company, hoje)


def _set_status(s: Session, request: Request, acc: CompanyAccess, p: ServiceProfile, status: str, action: str) -> dict:
    now = ctx(request).clock.now()
    p.status, p.is_active = status, status != "INACTIVE"
    if status != "APPROVED":
        p.approved_by, p.approved_at = None, None
    p.version += 1
    p.updated_by, p.updated_at = acc.user.id, now
    ps.registrar_versao(s, p, action, now, acc.user.id)
    audit(s, now, f"service_profile.{action}", actor_id=acc.user.id, company_id=acc.company.id,
          target_type="service_profile", target_id=p.id, details={"version": p.version}, trace_id=trace_id_for(request))
    s.commit()
    return profile_out(p, s.get(Company, acc.company.id), _today(request, acc.company))


@router.post("/companies/{company_id}/service-profiles/{profile_id}/inactivate", responses=ERRS)
def inactivate(company_id: str, profile_id: str, body: VersionRef, request: Request,
               acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    p = _get(s, acc.company.id, profile_id)
    _versao(p, body.expected_version)
    return _set_status(s, request, acc, p, "INACTIVE", "inactivated")


@router.post("/companies/{company_id}/service-profiles/{profile_id}/reactivate", responses=ERRS,
             summary="Reativa um perfil inativo: volta a 'pendente de revisão' (precisa de nova aprovação).")
def reactivate(company_id: str, profile_id: str, body: VersionRef, request: Request,
               acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    p = _get(s, acc.company.id, profile_id)
    _versao(p, body.expected_version)
    if p.status != "INACTIVE":
        raise ProblemError(409, "SERVICE_PROFILE_NOT_INACTIVE", "Somente perfil inativo pode ser reativado.")
    return _set_status(s, request, acc, p, "PENDING_REVIEW", "reactivated")


# ---------------------------------------------------------------- propostas de revisão
class ProposalFields(Strict):
    national_code: str | None = Field(None, pattern=r"^[0-9]{6}$")
    municipal_code: str | None = Field(None, pattern=r"^[0-9A-Za-z]{1,20}$")
    nbs_code: str | None = Field(None, pattern=r"^[0-9]{9}$")
    issqn_taxation: str | None = Field(None, pattern="^(TAXABLE|IMMUNE|EXPORT|NOT_INCIDENT)$")
    pis_cofins_cst: str | None = Field(None, pattern=r"^[0-9]{2}$")
    ibs_cbs: IbsCbsProfile | None = None


class ProposalAlternative(Strict):
    id: str = Field(pattern=r"^[A-Z]$")
    rotulo: str = Field(min_length=3, max_length=200)
    condicao: str = Field(min_length=3, max_length=1500, description="O que precisa ser confirmado para valer.")
    campos: ProposalFields
    fundamento: list[str] = Field(min_length=1, max_length=20)


class ProposalQuestion(Strict):
    id: str = Field(pattern=r"^[A-Z0-9-]{1,20}$")
    texto: str = Field(min_length=3, max_length=1500)
    responsavel: str = Field(max_length=120)


class ProposalIn(Strict):
    id: str = Field(pattern=r"^[A-Z0-9-]{3,40}$")
    resumo: str = Field(min_length=3, max_length=2000)
    alternativas: list[ProposalAlternative] = Field(default_factory=list, max_length=6)
    perguntas: list[ProposalQuestion] = Field(default_factory=list, max_length=30)
    proxima_acao: str = Field(min_length=3, max_length=1000)
    analise: dict = Field(default_factory=dict, description="Serviço, códigos, histórico, obra e dados por emissão.")

    @model_validator(mode="after")
    def _ids_unicos(self) -> ProposalIn:
        if len({a.id for a in self.alternativas}) != len(self.alternativas):
            raise ValueError("Alternativas com id repetido.")
        return self


def _proposta_campos(alt: ProposalAlternative) -> dict:
    out = alt.campos.model_dump(exclude_none=True)  # proposta nunca apaga um campo do perfil
    if out.get("ibs_cbs"):
        out["ibs_cbs"] = _ibs(out["ibs_cbs"])
    return out


class ProposalResolveIn(VersionRef):
    decision: str = Field(pattern="^(APPLY|DISCARD)$")
    alternative: str | None = Field(None, pattern=r"^[A-Z]$")
    note: str = Field(min_length=5, max_length=1000, description="Confirmação recebida (contrato, contabilidade) "
                                                                 "ou motivo do descarte.")


@router.post("/companies/{company_id}/service-profiles/{profile_id}/proposals/{proposal_id}/resolve", responses=ERRS,
             summary="Resolve uma proposta de revisão: aplica a alternativa confirmada (o perfil continua pendente de "
                     "revisão) ou a descarta. Nunca aprova o perfil.")
def resolve_proposal(company_id: str, profile_id: str, proposal_id: str, body: ProposalResolveIn, request: Request,
                     acc: CompanyAccess = Depends(company_access("admin")), s: Session = Depends(db_session)) -> dict:
    import copy

    p = _get(s, acc.company.id, profile_id)
    _versao(p, body.expected_version)
    if p.status != "PENDING_REVIEW":
        raise ProblemError(409, "SERVICE_PROFILE_NOT_PENDING", f"Perfil em {p.status}: propostas só são resolvidas em "
                                                               "perfil pendente de revisão.")
    sugestoes = copy.deepcopy(p.suggestions or [])
    prop = next((x for x in sugestoes if isinstance(x, dict) and x.get("tipo") == ps.PROPOSTA
                 and x.get("id") == proposal_id), None)
    if prop is None:
        raise ProblemError(404, "PROPOSAL_NOT_FOUND", "Proposta de revisão não encontrada.")
    if prop.get("status") != "ABERTA":
        raise ProblemError(409, "PROPOSAL_ALREADY_RESOLVED", f"Proposta já {str(prop.get('status')).lower()}.")
    now = ctx(request).clock.now()
    alterados: dict = {}
    if body.decision == "APPLY":
        alt = next((a for a in prop.get("alternativas") or [] if a.get("id") == body.alternative), None)
        if alt is None:
            raise ProblemError(422, "PROPOSAL_ALTERNATIVE_REQUIRED", "Escolha uma das alternativas da proposta.")
        campos = _proposta_campos(ProposalAlternative.model_validate(alt))
        merged = {k: getattr(p, k) for k in ps.CAMPOS} | campos
        _check_codes(merged)
        alterados = {k: {"de": _jsonable(getattr(p, k)), "para": _jsonable(v)} for k, v in campos.items()
                     if getattr(p, k) != v}
        for k in alterados:
            setattr(p, k, campos[k])
        fontes = ps.fontes_usuario(list(campos), acc.user.id, now, p.field_sources)
        for k in campos:
            fontes[k]["proposta"] = f"{proposal_id}/{body.alternative}"
        p.field_sources = fontes
    prop.update(status="APLICADA" if body.decision == "APPLY" else "DESCARTADA", alternativa_aplicada=body.alternative
                if body.decision == "APPLY" else None, resolvida_por=acc.user.id, resolvida_em=now.isoformat(),
                nota=body.note)
    p.suggestions = sugestoes
    p.version += 1
    p.updated_by, p.updated_at = acc.user.id, now
    acao = "proposal_applied" if body.decision == "APPLY" else "proposal_discarded"
    ps.registrar_versao(s, p, acao, now, acc.user.id)
    audit(s, now, f"service_profile.{acao}", actor_id=acc.user.id, company_id=acc.company.id,
          target_type="service_profile", target_id=p.id,
          details={"version": p.version, "proposal": proposal_id, "alternative": body.alternative,
                   "changes": alterados, "note": body.note}, trace_id=trace_id_for(request))
    s.commit()
    return profile_out(p, s.get(Company, acc.company.id), _today(request, acc.company))


# ---------------------------------------------------------------- rotas internas (fiscal-api)
class PreparedProposal(Strict):
    origin_key: str = Field(min_length=3, max_length=80)
    name: str = Field(min_length=2, max_length=120)
    fields: dict
    field_sources: dict
    evidence: dict
    suggestions: list = Field(default_factory=list)


class PrepareIn(Strict):
    actor_id: str | None = Field(None, max_length=64)
    actor_type: str = Field("user", pattern="^(user|system)$")
    proposals: list[PreparedProposal] = Field(max_length=200)


CAMPOS_PREPARO = ("national_code", "municipal_code", "nbs_code", "description", "issqn_taxation", "pis_cofins_cst",
                  "ibs_cbs")


@internal.post("/companies/{company_id}/service-profiles/prepare")
def prepare(company_id: str, body: PrepareIn, request: Request, s: Session = Depends(db_session)) -> dict:
    """Cria perfis PENDENTES a partir do inventário das notas emitidas. Idempotente por origin_key; perfil já
    existente (mesma origem) NUNCA é sobrescrito — apenas listado como existente."""
    c = ctx(request)
    c.service_auth.authenticate(request, "service_profiles:prepare")
    company = s.get(Company, company_id)
    if company is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    now = c.clock.now()
    criados, existentes = [], []
    for prop in body.proposals:
        found = s.scalar(select(ServiceProfile).where(ServiceProfile.company_id == company_id,
                                                      ServiceProfile.origin_key == prop.origin_key))
        if found is not None:
            existentes.append({"origin_key": prop.origin_key, "id": found.id, "status": found.status})
            continue
        data = {k: prop.fields.get(k) for k in CAMPOS_PREPARO}
        # Código fora da tabela oficial não entra no perfil (fica só na evidência, como divergência a revisar).
        if data.get("nbs_code") and not dominios.nbs(data["nbs_code"]):
            data["nbs_code"] = None
        if data.get("national_code") and not dominios.servico_nacional(data["national_code"]):
            continue
        p = ServiceProfile(company_id=company_id, name=prop.name, **data, is_active=True, status="PENDING_REVIEW",
                           version=1, origin_key=prop.origin_key, evidence=prop.evidence,
                           field_sources=prop.field_sources, suggestions=prop.suggestions,
                           source="Preparado a partir das notas emitidas (XML oficial)",
                           created_by=body.actor_id if body.actor_type == "user" else None,
                           updated_by=body.actor_id if body.actor_type == "user" else None,
                           created_at=now, updated_at=now)
        try:
            with s.begin_nested():
                s.add(p)
                s.flush()
        except IntegrityError:  # preparação concorrente da mesma origem: a outra venceu
            existentes.append({"origin_key": prop.origin_key, "id": None, "status": "CONCURRENT"})
            continue
        ps.registrar_versao(s, p, "prepared", now, body.actor_id, body.actor_type)
        audit(s, now, "service_profile.prepared", actor_type=body.actor_type, actor_id=body.actor_id,
              company_id=company_id, target_type="service_profile", target_id=p.id,
              details={"origin_key": prop.origin_key, "notes": prop.evidence.get("total_notas"),
                       "fields": sorted(k for k, v in data.items() if v)}, trace_id=trace_id_for(request))
        criados.append({"origin_key": prop.origin_key, "id": p.id})
    s.commit()
    return {"created": criados, "existing": existentes}


class ProposalItem(Strict):
    origin_key: str = Field(min_length=3, max_length=80)
    proposal: ProposalIn


class ProposalsIn(Strict):
    actor_id: str | None = Field(None, max_length=64)
    actor_type: str = Field("system", pattern="^(user|system)$")
    items: list[ProposalItem] = Field(max_length=200)


@internal.post("/companies/{company_id}/service-profiles/proposals")
def register_proposals(company_id: str, body: ProposalsIn, request: Request, s: Session = Depends(db_session)) -> dict:
    """Registra propostas de revisão em perfis PENDENTES. Não altera nenhum campo do perfil (só acrescenta a proposta,
    que bloqueia a aprovação até ser resolvida por pessoa autorizada). Idempotente pelo id da proposta: uma proposta
    já registrada nunca é substituída."""
    c = ctx(request)
    c.service_auth.authenticate(request, "service_profiles:prepare")
    if s.get(Company, company_id) is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    now = c.clock.now()
    out: dict[str, list] = {"registered": [], "existing": [], "skipped": []}
    for item in body.items:
        p = s.scalar(select(ServiceProfile).where(ServiceProfile.company_id == company_id,
                                                  ServiceProfile.origin_key == item.origin_key).with_for_update())
        if p is None:
            out["skipped"].append({"origin_key": item.origin_key, "reason": "NOT_FOUND"})
            continue
        if p.status != "PENDING_REVIEW":
            out["skipped"].append({"origin_key": item.origin_key, "reason": p.status})
            continue
        prop = item.proposal
        if any(x.get("id") == prop.id for x in ps.propostas(p)):
            out["existing"].append({"origin_key": item.origin_key, "proposal": prop.id})
            continue
        for alt in prop.alternativas:  # códigos das alternativas também precisam existir nas tabelas oficiais
            _check_codes({k: getattr(p, k) for k in ps.CAMPOS} | _proposta_campos(alt))
        registro = {"tipo": ps.PROPOSTA, "status": "ABERTA", "registrada_em": now.isoformat(),
                    "registrada_por": f"{body.actor_type}:{body.actor_id or '-'}", **prop.model_dump(mode="json")}
        p.suggestions = [*(p.suggestions or []), registro]
        p.version += 1
        p.updated_at = now
        ps.registrar_versao(s, p, "proposal_registered", now, body.actor_id, body.actor_type)
        audit(s, now, "service_profile.proposal_registered", actor_type=body.actor_type, actor_id=body.actor_id,
              company_id=company_id, target_type="service_profile", target_id=p.id,
              details={"version": p.version, "proposal": prop.id,
                       "alternatives": [a.id for a in prop.alternativas],
                       "questions": [q.id for q in prop.perguntas]}, trace_id=trace_id_for(request))
        out["registered"].append({"origin_key": item.origin_key, "proposal": prop.id, "version": p.version})
    s.commit()
    return out


@internal.get("/companies/{company_id}/service-profiles/{profile_id}")
def internal_profile(company_id: str, profile_id: str, request: Request, s: Session = Depends(db_session)) -> dict:
    c = ctx(request)
    c.service_auth.authenticate(request, "service_profiles:read")
    p = _get(s, company_id, profile_id, lock=False)
    company = s.get(Company, company_id)
    hoje = c.clock.now().date()
    return {**ps.snapshot(p), "id": p.id, "version": p.version,
            "blocking": ps.bloqueios(p, company, hoje)}


class OperationIn(Strict):
    national_code: str | None = Field(None, max_length=6)
    nbs_code: str | None = Field(None, max_length=9)
    issqn_taxation: str | None = Field(None, max_length=16)
    pis_cofins_cst: str | None = Field(None, max_length=2)
    ibs_cbs: dict | None = None


class ResolveOperationIn(Strict):
    actor_id: str | None = Field(None, max_length=64)
    operation: OperationIn
    origin: dict = Field(description="kind=document (nota de referência) | manual; documento, rascunho.")
    field_sources: dict = Field(default_factory=dict)
    create: bool = Field(True, description="false = só procura configuração equivalente (não cria variante).")


def _sig(p: ServiceProfile) -> dict:
    from ctrl_common import operacao

    return operacao.assinatura(p.national_code, p.nbs_code, p.issqn_taxation, p.pis_cofins_cst, p.ibs_cbs)


def _codigos_invalidos(op_: OperationIn) -> list[dict]:
    """Códigos que não podem compor uma configuração: inexistentes nas tabelas oficiais ou incoerentes entre si."""
    errs = []
    if not op_.national_code:
        errs.append({"field": "national_code", "code": "REQUIRED", "message": "Informe o cTribNac da operação."})
    elif not dominios.servico_nacional(op_.national_code):
        errs.append({"field": "national_code", "code": "E0310", "message": "cTribNac inexistente na lista nacional."})
    if op_.nbs_code and not dominios.nbs(op_.nbs_code):
        errs.append({"field": "nbs_code", "code": "E0316", "message": "cNBS inexistente na tabela NBS."})
    if op_.issqn_taxation and op_.issqn_taxation not in ps.ISSQN:
        errs.append({"field": "issqn_taxation", "code": "INVALID", "message": "tribISSQN inválido."})
    ibs = op_.ibs_cbs or {}
    if ibs.get("operation_indicator") and not dominios.cindop_valido(ibs["operation_indicator"]):
        errs.append({"field": "ibs_cbs.operation_indicator", "code": "E0901", "message": "cIndOp fora das tabelas oficiais (Anexo C nem Anexo VII da NT 009)."})
    c = ps.classificacao(ibs.get("class_code")) if ibs.get("class_code") else None
    if ibs.get("class_code") and c is None:
        errs.append({"field": "ibs_cbs.class_code", "code": "E0958",
                     "message": "cClassTrib inexistente na tabela oficial para NFS-e."})
    elif c is not None and ibs.get("cst") and ibs["cst"] != c["cst"]:
        errs.append({"field": "ibs_cbs.cst", "code": "E0959", "message": "CST deve ser os 3 primeiros dígitos do "
                                                                      "cClassTrib."})
    return errs


@internal.post("/companies/{company_id}/service-profiles/resolve-operation")
def resolve_operation(company_id: str, body: ResolveOperationIn, request: Request,
                      s: Session = Depends(db_session)) -> dict:
    """Configuração tributária de UMA operação (rascunho por nota de referência ou preenchido do zero).

    1. Configuração APROVADA equivalente (mesma assinatura de códigos oficiais) → reutilizada.
    2. Senão, configuração pendente equivalente → vinculada (sem duplicar).
    3. Senão, cria uma VARIANTE pendente de revisão com os dados da operação; perfis existentes (aprovados ou não)
       NUNCA são alterados. As divergências em relação aos perfis aprovados do mesmo serviço são devolvidas.
    Equivalente INATIVADA não é reativada nem duplicada: volta como pendência para decisão do usuário."""
    from ctrl_common import operacao

    c = ctx(request)
    c.service_auth.authenticate(request, "service_profiles:prepare")
    company = s.get(Company, company_id)
    if company is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    errs = _codigos_invalidos(body.operation)
    if errs:
        raise ProblemError(422, "OPERATION_CODES_INVALID", "A operação ainda não tem códigos válidos para compor uma "
                                                           "configuração tributária.", errors=errs)
    op_ = body.operation
    ibs = {k: v for k, v in (op_.ibs_cbs or {}).items() if k in ("operation_indicator", "cst", "class_code", "regular")
           and v not in (None, "", {})} or None
    sig = operacao.assinatura(op_.national_code, op_.nbs_code, op_.issqn_taxation, op_.pis_cofins_cst, ibs)
    perfis = list(s.scalars(select(ServiceProfile).where(ServiceProfile.company_id == company_id)
                            .order_by(ServiceProfile.created_at, ServiceProfile.id)))
    iguais = [p for p in perfis if _sig(p) == sig]
    aprovados_servico = [p for p in perfis if p.status == "APPROVED" and p.national_code == op_.national_code
                         and (p.nbs_code or None) == (op_.nbs_code or None)]
    diverge = [{"id": p.id, "name": p.name, "version": p.version, "fields": operacao.diferencas(_sig(p), sig)}
               for p in aprovados_servico if _sig(p) != sig]
    hoje = c.clock.now().date()

    def saida(p: ServiceProfile | None, resolucao: str) -> dict:
        perfil = None if p is None else {**ps.snapshot(p), "id": p.id, "version": p.version,
                                         "blocking": ps.bloqueios(p, company, hoje)}
        return {"resolution": resolucao, "profile": perfil, "divergent_from": diverge, "signature": sig}

    aprovado = sorted((p for p in iguais if p.status == "APPROVED"), key=lambda p: p.approved_at or p.created_at)
    if aprovado:
        return saida(aprovado[-1], "REUSED_APPROVED")
    pendente = [p for p in iguais if p.status == "PENDING_REVIEW"]
    if pendente:
        return saida(pendente[0], "LINKED_PENDING")
    if iguais:  # só inativas
        return saida(iguais[0], "INACTIVE_EQUIVALENT")
    if not body.create:
        return saida(None, "NOT_FOUND")
    now = c.clock.now()
    key = operacao.chave(sig)
    ctn = op_.national_code or ""
    nome = (f"{ctn[:2]}.{ctn[2:4]}.{ctn[4:]} · {dominios.nbs(op_.nbs_code) or 'sem NBS'} — operação "
            f"{(ibs or {}).get('operation_indicator') or 's/ cIndOp'}/{(ibs or {}).get('class_code') or 's/ cClassTrib'}")
    p = ServiceProfile(company_id=company_id, name=nome[:120], national_code=op_.national_code,
                       nbs_code=op_.nbs_code or None, issqn_taxation=op_.issqn_taxation or None,
                       pis_cofins_cst=op_.pis_cofins_cst or None, ibs_cbs=ibs, is_active=True,
                       status="PENDING_REVIEW", version=1, origin_key=key,
                       evidence={"tipo": "variante_operacao", "origem": body.origin, "diverge_de": diverge},
                       field_sources=body.field_sources,
                       source=("Variante a partir da nota de referência (XML oficial)"
                               if body.origin.get("kind") == "document" else "Operação preenchida manualmente"),
                       created_by=body.actor_id, updated_by=body.actor_id, created_at=now, updated_at=now)
    try:
        with s.begin_nested():
            s.add(p)
            s.flush()
    except IntegrityError:  # a mesma variante foi registrada em paralelo: usa a que venceu
        s.expire_all()
        outro = s.scalar(select(ServiceProfile).where(ServiceProfile.company_id == company_id,
                                                      ServiceProfile.origin_key == key))
        return saida(outro, "LINKED_PENDING" if outro is not None and outro.status != "APPROVED" else "REUSED_APPROVED")
    ps.registrar_versao(s, p, "variant_prepared", now, body.actor_id)
    audit(s, now, "service_profile.variant_prepared", actor_id=body.actor_id, company_id=company_id,
          target_type="service_profile", target_id=p.id,
          details={"origin": body.origin, "diverges_from": [{"id": d["id"], "fields": d["fields"]} for d in diverge]},
          trace_id=trace_id_for(request))
    s.commit()
    return saida(p, "CREATED_VARIANT")


class ProviderCompleteIn(Strict):
    actor_id: str | None = Field(None, max_length=64)
    actor_type: str = Field("user", pattern="^(user|system)$")
    values: dict = Field(description="Valores lidos de forma CONSISTENTE das notas emitidas (grupo emit).")
    sources: dict = Field(default_factory=dict, description="Campo → notas de referência.")


CAMPOS_PRESTADOR = ("municipal_registration", "phone", "email", "postal_code", "municipality_code")
CAMPOS_ENDERECO = ("street", "number", "complement", "district", "city", "state")


@internal.post("/companies/{company_id}/provider-data/complete")
def provider_complete(company_id: str, body: ProviderCompleteIn, request: Request, s: Session = Depends(db_session)) -> dict:
    """Completa o cadastro do prestador SOMENTE nos campos vazios; valor divergente do cadastro nunca é sobrescrito
    (volta como divergência para decisão do usuário)."""
    c = ctx(request)
    c.service_auth.authenticate(request, "provider:complete")
    company = s.scalar(select(Company).where(Company.id == company_id).with_for_update())
    if company is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    aplicados, iguais, divergentes = {}, [], []
    for k in CAMPOS_PRESTADOR:
        novo = body.values.get(k)
        if not novo:
            continue
        atual = getattr(company, k)
        if not atual:
            setattr(company, k, novo)
            aplicados[k] = novo
        elif str(atual) == str(novo):
            iguais.append(k)
        else:
            divergentes.append({"field": k, "cadastro": atual, "notas": novo})
    end_novo = body.values.get("address") or {}
    if end_novo:
        atual = dict(company.address or {})
        for k in CAMPOS_ENDERECO:
            v = end_novo.get(k)
            if not v:
                continue
            if not atual.get(k):
                atual[k] = v
                aplicados[f"address.{k}"] = v
            elif atual[k] == v:
                iguais.append(f"address.{k}")
            else:
                divergentes.append({"field": f"address.{k}", "cadastro": atual[k], "notas": v})
        company.address = atual or None
    now = c.clock.now()
    if aplicados:
        company.updated_at = company.fiscal_profile_updated_at = now
        audit(s, now, "company.provider_data_completed", actor_type=body.actor_type, actor_id=body.actor_id,
              company_id=company_id, target_type="company", target_id=company_id,
              details={"applied": sorted(aplicados), "divergent": [d["field"] for d in divergentes],
                       "sources": {k: body.sources.get(k.split(".")[0]) or body.sources.get(k) for k in aplicados}},
              trace_id=trace_id_for(request))
    s.commit()
    return {"applied": aplicados, "equal": iguais, "divergent": divergentes}
