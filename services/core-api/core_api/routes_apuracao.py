"""Apuração assistida IBS/CBS: configuração por workspace, cofre de credenciais e vínculo validado à raiz do CNPJ.

Invariantes (aqui e no banco, nunca só na interface):
- tudo nasce DESLIGADO: módulo por órgão (CBS/IBS) e ambiente, consulta automática e permissões novas (ninguém as
  recebe por padrão; apuracao_guia é reservada e nenhuma rota a usa);
- a credencial do órgão é SÓ GRAVAÇÃO: o core manda client_id/client_secret ao conector, que devolve um envelope
  cifrado (AAD = empresa, órgão, ambiente e raiz). O core guarda o envelope e nunca o devolve ao navegador; só a
  rota interna do worker (escopo apuracao:credencial) o recebe, para repassá-lo ao conector;
- vínculo à raiz: pedido por quem administra o workspace (admin + apuracao_config), com confirmação que repete
  empresa, CNPJ e raiz; fica PENDENTE até um SUPER_ADMIN validar. Um só workspace por raiz e ambiente (índice único
  em chave_ativa): conflito = recusa, sem troca automática. O vínculo NÃO dá acesso a documentos de filiais;
- "pronto para consultar" é calculado (módulo habilitado + vínculo ATIVO + credencial + workspace ativo + terceiros
  informados + conector liberado). O conector real está bloqueado em código nesta versão: nenhuma combinação de
  configuração liga uma consulta oficial.
"""
from __future__ import annotations

from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ctrl_common.problems import ProblemError, problem_responses, trace_id_for
from ctrl_common.service_auth import service_headers

from .app import CompanyAccess, CurrentUser, audit, ctx, current_user, db_session
from .models import ApuracaoModulo, ApuracaoVinculoRaiz, Company, Membership, User, Workspace

router = APIRouter(tags=["apuracao"])
admin = APIRouter(prefix="/admin/apuracao", tags=["apuracao"])
internal = APIRouter(prefix="/internal/v1", include_in_schema=False)
ERRS = problem_responses(401, 403, 404, 409, 422, 503)

ORGAOS = ("CBS", "IBS")
AMBIENTES = ("mock", "restricted", "production")
NOME_AMBIENTE = {"mock": "Simulação", "restricted": "Produção Restrita", "production": "Produção"}
NOME_ORGAO = {"CBS": "CBS (Receita Federal)", "IBS": "IBS (Comitê Gestor do IBS)"}
TERCEIROS = ("NAO_INFORMADO", "NAO_CONSOMEM", "CONSOMEM")
VIGENTES = ("PENDENTE", "ATIVO")

# Funções que dependem de contratos externos incompletos: aparecem DESABILITADAS, com o motivo (nunca escondidas).
FUNCOES_DESABILITADAS = [
    {"funcao": "CBS_CONSULTA_REAL", "titulo": "Consulta CBS real (débitos e créditos) na Receita Federal",
     "motivo": "Formato do pedido de token (/token) e endereço da produção restrita não publicados pela RFB. "
               "Ativação em produção não autorizada nesta versão."},
    {"funcao": "CBS_PAGAMENTOS_RECOLHIMENTOS", "titulo": "Consulta CBS de pagamentos e recolhimentos",
     "motivo": "Operações só documentadas: a RFB não confirmou a liberação (só débitos e créditos foram liberados)."},
    {"funcao": "IBS_API", "titulo": "Consulta IBS por API (CGIBS)",
     "motivo": "URL base não publicada; \"Obter Arquivo\" sem método nem rota no MOC v1.10; produção marcada como "
               "\"Implementação Futura\". Use a importação do arquivo baixado no portal."},
    {"funcao": "IBS_WEBHOOK", "titulo": "Notificação de arquivos IBS (webhook)",
     "motivo": "Segurança do webhook não especificada pelo CGIBS."},
    {"funcao": "GUIAS", "titulo": "Guias RAD e PCONT",
     "motivo": "Fora desta implementação: publicações oficiais divergentes (só documentação). Permissão "
               "apuracao_guia reservada."},
]


def raiz_de(cnpj: str) -> str:
    return cnpj[:8]


# ------------------------------------------------------------------------------------------- acesso
def acesso(*permissoes: str, todas: bool = False):  # noqa: ANN201
    """Associação ATUAL ao workspace com alguma (ou todas) das permissões pedidas."""

    def dep(company_id: str, cu: CurrentUser = Depends(current_user), s: Session = Depends(db_session)) -> CompanyAccess:
        m = s.scalar(select(Membership).where(Membership.user_id == cu.user.id, Membership.company_id == company_id))
        company = s.get(Company, company_id) if m else None
        if m is None or company is None or not company.is_active:
            raise ProblemError(403, "COMPANY_FORBIDDEN", "Usuário sem acesso a esta empresa.")
        perms = list(m.permissions or [])
        ok = all(p in perms for p in permissoes) if todas else any(p in perms for p in permissoes)
        if not ok:
            raise ProblemError(403, "PERMISSION_DENIED", "Permissão necessária: " +
                               (" e " if todas else " ou ").join(permissoes) + ".")
        return CompanyAccess(user=cu.user, company=company, permissions=perms)

    return dep


def _require_super(cu: CurrentUser) -> None:
    if not cu.user.is_super_admin:
        raise ProblemError(403, "SUPER_ADMIN_REQUIRED", "Somente SUPER_ADMIN valida vínculos à raiz do CNPJ.")


# ------------------------------------------------------------------------------------------- conector
def _conector(request: Request) -> httpx.Client:
    c = ctx(request)
    if c.apuracao_http is None or not c.settings.apuracao_key:
        raise ProblemError(503, "APURACAO_CONECTOR_NAO_CONFIGURADO",
                           "Conector da apuração não configurado nesta instalação (serviço opcional desligado). "
                           "Nada foi alterado.")
    return c.apuracao_http


def _headers(request: Request) -> dict:
    return service_headers("core-api", ctx(request).settings.apuracao_key or "")


def situacao_conector(request: Request) -> dict:
    """Módulos e bloqueios declarados pelo conector. Indisponível ≠ liberado: sem resposta, nada opera."""
    c = ctx(request)
    if c.apuracao_http is None or not c.settings.apuracao_key:
        return {"configurado": False, "disponivel": False, "orgaos": {}, "cofre": None}
    try:
        r = c.apuracao_http.get("/internal/v1/modulos", headers=_headers(request), timeout=5.0)
    except httpx.HTTPError:
        return {"configurado": True, "disponivel": False, "orgaos": {}, "cofre": None}
    if r.status_code != 200:
        return {"configurado": True, "disponivel": False, "orgaos": {}, "cofre": None}
    d = r.json()
    return {"configurado": True, "disponivel": True, "orgaos": {o["orgao"]: o for o in d.get("orgaos", [])},
            "cofre": d.get("cofre")}


# ------------------------------------------------------------------------------------------- estado
def _modulo(s: Session, company_id: str, orgao: str, ambiente: str, lock: bool = False) -> ApuracaoModulo | None:
    q = select(ApuracaoModulo).where(ApuracaoModulo.company_id == company_id, ApuracaoModulo.orgao == orgao,
                                     ApuracaoModulo.ambiente == ambiente)
    return s.scalar(q.with_for_update() if lock else q)


def _vinculo_vigente(s: Session, company_id: str, ambiente: str) -> ApuracaoVinculoRaiz | None:
    return s.scalar(select(ApuracaoVinculoRaiz).where(
        ApuracaoVinculoRaiz.company_id == company_id, ApuracaoVinculoRaiz.ambiente == ambiente,
        ApuracaoVinculoRaiz.status.in_(VIGENTES)).order_by(ApuracaoVinculoRaiz.solicitado_em.desc()))


def bloqueios(c: Company, w: Workspace | None, m: ApuracaoModulo | None, v: ApuracaoVinculoRaiz | None,
              conector: dict | None, orgao: str, ambiente: str) -> list[dict]:
    """Por que este módulo NÃO consulta o órgão agora. Lista vazia nunca acontece com o conector real bloqueado."""
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    out: list[dict] = []

    def add(code: str, msg: str, onde: str) -> None:
        out.append({"code": code, "message": msg, "escopo": onde})

    if c.cnpj in DEMO_CNPJS and ambiente != "mock":
        add("DEMO_OFICIAL", "Empresa de demonstração não usa ambientes oficiais.", "workspace")
    if w is None or w.status != "ACTIVE":
        add("WORKSPACE_INATIVO", "Workspace não está ativo.", "workspace")
    if m is None or not m.habilitado:
        add("MODULO_DESABILITADO", f"{NOME_ORGAO[orgao]} desabilitado em {NOME_AMBIENTE[ambiente]}.", "workspace")
    if v is None:
        add("VINCULO_RAIZ_AUSENTE", "Vínculo à raiz do CNPJ não solicitado neste ambiente.", "workspace")
    elif v.status != "ATIVO":
        add("VINCULO_RAIZ_PENDENTE", "Vínculo à raiz aguardando validação do SUPER_ADMIN.", "workspace")
    if orgao == "CBS":
        if m is None or not m.credencial_envelope:
            add("CREDENCIAL_AUSENTE", "Credencial da API (client_id/client_secret) não cadastrada.", "workspace")
        elif m.credencial_raiz != raiz_de(c.cnpj):
            add("CREDENCIAL_DE_OUTRA_RAIZ", "Credencial cifrada para outra raiz: cadastre de novo.", "workspace")
        terceiros = m.terceiros_consomem if m is not None else "NAO_INFORMADO"
        if terceiros == "NAO_INFORMADO":
            add("TERCEIROS_NAO_INFORMADO", "Informe se ERP ou contador já consomem a API com a mesma credencial ou "
                                          "CNPJ (o cursor incremental é do servidor).", "workspace")
        elif terceiros == "CONSOMEM":
            add("TERCEIROS_CONSOMEM", "ERP ou contador consomem a mesma API: consultas daqui dividiriam o cursor "
                                     "incremental do servidor e criariam lacunas.", "workspace")
    if conector is not None:
        if not conector.get("configurado"):
            add("CONECTOR_NAO_CONFIGURADO", "Conector da apuração não configurado nesta instalação.", "instalacao")
        elif not conector.get("disponivel"):
            add("CONECTOR_INDISPONIVEL", "Conector da apuração indisponível agora.", "instalacao")
        else:
            info = ((conector.get("orgaos") or {}).get(orgao) or {}).get("ambientes", {}).get(ambiente) or {}
            if orgao == "IBS":
                add("IBS_SOMENTE_ARQUIVO", "IBS por API indisponível (contrato do CGIBS incompleto): use a "
                                           "importação do arquivo do portal.", "orgao")
            elif ambiente == "mock":
                if not info.get("simulado"):
                    add("SIMULACAO_DESLIGADA", "Governo simulado desligado nesta instalação.", "instalacao")
            elif info.get("real_bloqueado", True):
                for motivo in info.get("motivos") or ["Integração real bloqueada nesta versão."]:
                    add("CONTRATO_NAO_CONFIRMADO", motivo, "orgao")
    return out


def _cred_out(m: ApuracaoModulo | None) -> dict:
    if m is None or not m.credencial_envelope:
        return {"presente": False, "impressao": None, "kid": None, "atualizada_em": None}
    return {"presente": True, "impressao": m.credencial_impressao, "kid": m.credencial_kid,
            "atualizada_em": m.credencial_atualizada_em}


def _vinculo_out(v: ApuracaoVinculoRaiz | None) -> dict | None:
    if v is None:
        return None
    return {"id": v.id, "company_id": v.company_id, "cnpj": v.cnpj, "cnpj_raiz": v.cnpj_raiz, "ambiente": v.ambiente,
            "status": v.status, "solicitado_por": v.solicitado_por, "solicitado_em": v.solicitado_em,
            "decidido_por": v.decidido_por, "decidido_em": v.decidido_em, "motivo": v.motivo}


def config_out(s: Session, c: Company, conector: dict | None) -> dict:
    w = s.scalar(select(Workspace).where(Workspace.company_id == c.id))
    mods = {(m.orgao, m.ambiente): m for m in s.scalars(select(ApuracaoModulo).where(ApuracaoModulo.company_id == c.id))}
    vinc = {a: _vinculo_vigente(s, c.id, a) for a in AMBIENTES}
    modulos = []
    for orgao in ORGAOS:
        for amb in AMBIENTES:
            m = mods.get((orgao, amb))
            bl = bloqueios(c, w, m, vinc[amb], conector, orgao, amb)
            modulos.append({
                "orgao": orgao, "orgao_nome": NOME_ORGAO[orgao], "ambiente": amb, "ambiente_nome": NOME_AMBIENTE[amb],
                "habilitado": bool(m and m.habilitado), "consulta_automatica": bool(m and m.consulta_automatica),
                "terceiros_consomem": m.terceiros_consomem if m else "NAO_INFORMADO",
                "version": m.version if m else 0, "credencial": _cred_out(m) if orgao == "CBS" else None,
                # IBS nesta versão: só importação de arquivo (exige módulo habilitado e vínculo ativo).
                "importacao_arquivo": orgao == "IBS" and not [b for b in bl if b["code"] in (
                    "MODULO_DESABILITADO", "VINCULO_RAIZ_AUSENTE", "VINCULO_RAIZ_PENDENTE", "WORKSPACE_INATIVO",
                    "DEMO_OFICIAL")],
                "pronto_para_consultar": orgao == "CBS" and not bl,
                "bloqueios": bl,
            })
    hist = s.scalars(select(ApuracaoVinculoRaiz).where(ApuracaoVinculoRaiz.company_id == c.id)
                     .order_by(ApuracaoVinculoRaiz.solicitado_em.desc()).limit(20)).all()
    return {"company_id": c.id, "cnpj": c.cnpj, "cnpj_raiz": raiz_de(c.cnpj),
            "workspace_status": w.status if w else None, "modulos": modulos,
            "vinculos": {a: _vinculo_out(vinc[a]) for a in AMBIENTES},
            "historico_vinculos": [_vinculo_out(v) for v in hist],
            "conector": None if conector is None else {k: conector.get(k) for k in ("configurado", "disponivel")},
            "funcoes_desabilitadas": FUNCOES_DESABILITADAS,
            "aviso": "A integração real com os órgãos está bloqueada nesta versão: só o governo SIMULADO (ambiente "
                     "Simulação) responde. Nada aqui é apuração oficial."}


# ------------------------------------------------------------------------------------------- rotas do workspace
@router.get("/companies/{company_id}/apuracao/config", responses=ERRS,
            summary="Configuração da apuração assistida: módulos por órgão e ambiente, credencial (só metadados), "
                    "vínculo à raiz e por que cada módulo não consulta.")
def get_config(request: Request, acc: CompanyAccess = Depends(acesso("apuracao_config", "apuracao_view")),
               s: Session = Depends(db_session)) -> dict:
    return config_out(s, s.get(Company, acc.company.id), situacao_conector(request))


class ModuloPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    habilitado: bool
    consulta_automatica: bool = False
    terceiros_consomem: Literal["NAO_INFORMADO", "NAO_CONSOMEM", "CONSOMEM"] = "NAO_INFORMADO"
    version: int = Field(ge=0, description="Versão lida (0 = módulo ainda não configurado). Divergente = 409.")


@router.put("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}", responses=ERRS,
            summary="Habilita/desabilita um módulo (órgão + ambiente) deste workspace. Não liga consulta real.")
def put_modulo(company_id: str, orgao: Literal["CBS", "IBS"], ambiente: Literal["mock", "restricted", "production"],
               body: ModuloPatch, request: Request, acc: CompanyAccess = Depends(acesso("apuracao_config")),
               s: Session = Depends(db_session)) -> dict:
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    c = s.get(Company, acc.company.id, with_for_update=True)
    if body.habilitado and c.cnpj in DEMO_CNPJS and ambiente != "mock":
        raise ProblemError(422, "DEMO_COMPANY_OFFICIAL_BLOCKED", "Empresa de demonstração não usa ambientes oficiais.")
    if orgao == "IBS" and body.consulta_automatica:
        raise ProblemError(422, "IBS_API_INDISPONIVEL", "Consulta automática do IBS indisponível: a API do CGIBS não "
                                                        "foi publicada. Use a importação de arquivo.")
    now = ctx(request).clock.now()
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    atual = m.version if m else 0
    if body.version != atual:
        raise ProblemError(409, "VERSION_CONFLICT", "O módulo foi alterado em outra sessão. Recarregue e revise. "
                                                    "Nada foi alterado.")
    antes = None if m is None else {"habilitado": m.habilitado, "consulta_automatica": m.consulta_automatica,
                                    "terceiros_consomem": m.terceiros_consomem}
    if m is None:
        m = ApuracaoModulo(company_id=c.id, orgao=orgao, ambiente=ambiente, version=0, created_at=now, updated_at=now)
        s.add(m)
    depois = {"habilitado": body.habilitado, "consulta_automatica": body.consulta_automatica and body.habilitado,
              "terceiros_consomem": body.terceiros_consomem}
    if antes != depois:
        m.habilitado, m.consulta_automatica = depois["habilitado"], depois["consulta_automatica"]
        m.terceiros_consomem = depois["terceiros_consomem"]
        m.version = (m.version or 0) + 1
        m.updated_by, m.updated_at = acc.user.id, now
        audit(s, now, "apuracao.modulo_alterado", actor_id=acc.user.id, company_id=c.id, target_type="apuracao_modulo",
              target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
              details={"orgao": orgao, "ambiente": ambiente, "de": antes, "para": depois,
                       "consulta_real_ligada": False})
        s.commit()
    return config_out(s, c, situacao_conector(request))


class CredencialIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: SecretStr = Field(min_length=1, max_length=200)
    client_secret: SecretStr = Field(min_length=1, max_length=500)
    confirmation_cnpj_raiz: str = Field(pattern=r"^[0-9A-Z]{8}$", description="Repete a raiz do CNPJ do workspace.")


@router.put("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial", responses=ERRS,
            summary="Cadastra/troca a credencial do órgão (SÓ GRAVAÇÃO): cifrada no conector; nunca devolvida.")
def put_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                   body: CredencialIn, request: Request, acc: CompanyAccess = Depends(acesso("apuracao_config")),
                   s: Session = Depends(db_session)) -> dict:
    c = s.get(Company, acc.company.id, with_for_update=True)
    raiz = raiz_de(c.cnpj)
    if body.confirmation_cnpj_raiz != raiz:
        raise ProblemError(409, "RAIZ_CONFIRMATION_MISMATCH", "A raiz confirmada não é a deste workspace. Nada foi "
                                                              "alterado.")
    http = _conector(request)
    try:
        r = http.post("/internal/v1/credenciais/cifrar", headers=_headers(request), timeout=10.0, json={
            "company_id": c.id, "orgao": orgao, "ambiente": ambiente, "cnpj_raiz": raiz,
            "client_id": body.client_id.get_secret_value(), "client_secret": body.client_secret.get_secret_value()})
    except httpx.HTTPError:
        raise ProblemError(503, "APURACAO_CONECTOR_INDISPONIVEL", "Conector da apuração indisponível. Nada foi "
                                                                  "alterado.") from None
    if r.status_code != 200:
        code = "APURACAO_COFRE_INDISPONIVEL" if r.status_code == 503 else "APURACAO_CONECTOR_ERRO"
        raise ProblemError(503, code, "O conector não cifrou a credencial (cofre sem chave ou erro interno). Nada foi "
                                      "alterado.")
    env = r.json()
    now = ctx(request).clock.now()
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    if m is None:
        m = ApuracaoModulo(company_id=c.id, orgao=orgao, ambiente=ambiente, version=0, created_at=now, updated_at=now)
        s.add(m)
    troca = bool(m.credencial_envelope)
    m.credencial_envelope, m.credencial_kid = env["envelope"], env["kid"]
    m.credencial_impressao, m.credencial_raiz = env["impressao"], raiz
    m.credencial_atualizada_em, m.credencial_atualizada_por = now, acc.user.id
    m.version = (m.version or 0) + 1
    m.updated_by, m.updated_at = acc.user.id, now
    audit(s, now, "apuracao.credencial_" + ("trocada" if troca else "cadastrada"), actor_id=acc.user.id,
          company_id=c.id, target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
          details={"orgao": orgao, "ambiente": ambiente, "impressao": env["impressao"], "kid": env["kid"]})
    s.commit()
    return config_out(s, c, situacao_conector(request))


@router.delete("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial", responses=ERRS,
               summary="Remove a credencial cadastrada (o envelope é apagado; consultas param).")
def delete_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                      request: Request, acc: CompanyAccess = Depends(acesso("apuracao_config")),
                      s: Session = Depends(db_session)) -> dict:
    c = s.get(Company, acc.company.id)
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    if m is not None and m.credencial_envelope:
        now = ctx(request).clock.now()
        impressao = m.credencial_impressao
        m.credencial_envelope = m.credencial_kid = m.credencial_impressao = m.credencial_raiz = None
        m.credencial_atualizada_em, m.credencial_atualizada_por = now, acc.user.id
        m.version += 1
        m.updated_by, m.updated_at = acc.user.id, now
        audit(s, now, "apuracao.credencial_removida", actor_id=acc.user.id, company_id=c.id,
              target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
              details={"orgao": orgao, "ambiente": ambiente, "impressao": impressao})
        s.commit()
    return config_out(s, c, situacao_conector(request))


class VinculoConfirmacao(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(max_length=36)
    cnpj: str = Field(pattern=r"^[0-9A-Z]{12}[0-9]{2}$")
    cnpj_raiz: str = Field(pattern=r"^[0-9A-Z]{8}$")


class VinculoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ambiente: Literal["mock", "restricted", "production"]
    confirmation: VinculoConfirmacao


@router.post("/companies/{company_id}/apuracao/vinculos", status_code=201, responses=ERRS,
             summary="Pede o vínculo deste workspace à raiz do CNPJ num ambiente (PENDENTE até o SUPER_ADMIN validar).")
def pedir_vinculo(company_id: str, body: VinculoIn, request: Request,
                  acc: CompanyAccess = Depends(acesso("admin", "apuracao_config", todas=True)),
                  s: Session = Depends(db_session)) -> dict:
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    c = s.get(Company, acc.company.id, with_for_update=True)
    raiz = raiz_de(c.cnpj)
    esperado = {"company_id": c.id, "cnpj": c.cnpj, "cnpj_raiz": raiz}
    diverge = [k for k, v in esperado.items() if getattr(body.confirmation, k) != v]
    if diverge:
        raise ProblemError(409, "VINCULO_CONFIRMATION_MISMATCH", "A confirmação não corresponde a este workspace. "
                           "Nada foi alterado.", errors=[{"field": f"confirmation.{k}", "code": "MISMATCH",
                                                          "message": "Divergente."} for k in diverge])
    if c.cnpj in DEMO_CNPJS and body.ambiente != "mock":
        raise ProblemError(422, "DEMO_COMPANY_OFFICIAL_BLOCKED", "Empresa de demonstração não usa ambientes oficiais.")
    proprio = _vinculo_vigente(s, c.id, body.ambiente)
    if proprio is not None:
        raise ProblemError(409, "VINCULO_JA_EXISTE", f"Este workspace já tem vínculo {proprio.status} à raiz em "
                                                     f"{NOME_AMBIENTE[body.ambiente]}.")
    now = ctx(request).clock.now()
    v = ApuracaoVinculoRaiz(company_id=c.id, cnpj=c.cnpj, cnpj_raiz=raiz, ambiente=body.ambiente, status="PENDENTE",
                            chave_ativa=f"{raiz}|{body.ambiente}", solicitado_por=acc.user.id, solicitado_em=now)
    s.add(v)
    try:
        s.flush()
    except IntegrityError:
        s.rollback()
        raise ProblemError(409, "VINCULO_RAIZ_EM_USO", "Outro workspace já tem pedido ou vínculo vigente para esta "
                           "raiz neste ambiente. Não há troca automática: o SUPER_ADMIN precisa encerrar o outro "
                           "vínculo antes. Nada foi alterado.") from None
    audit(s, now, "apuracao.vinculo_solicitado", actor_id=acc.user.id, company_id=c.id, target_type="apuracao_vinculo",
          target_id=v.id, trace_id=trace_id_for(request), details={"cnpj_raiz": raiz, "ambiente": body.ambiente})
    s.commit()
    return _vinculo_out(v)


class EncerrarIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    motivo: str = Field(min_length=3, max_length=300)


@router.post("/companies/{company_id}/apuracao/vinculos/{vinculo_id}/encerrar", responses=ERRS,
             summary="Encerra o vínculo do workspace: pedido PENDENTE vira CANCELADO; ATIVO vira REVOGADO. Os dados "
                     "já carregados ficam preservados.")
def encerrar_vinculo(company_id: str, vinculo_id: str, body: EncerrarIn, request: Request,
                     acc: CompanyAccess = Depends(acesso("admin", "apuracao_config", todas=True)),
                     s: Session = Depends(db_session)) -> dict:
    v = s.get(ApuracaoVinculoRaiz, vinculo_id, with_for_update=True)
    if v is None or v.company_id != acc.company.id:
        raise ProblemError(404, "VINCULO_NOT_FOUND", "Vínculo não encontrado.")
    if v.status not in VIGENTES:
        raise ProblemError(409, "VINCULO_NAO_VIGENTE", f"Vínculo já {v.status}.")
    return _decidir(s, request, v, "CANCELADO" if v.status == "PENDENTE" else "REVOGADO", acc.user, body.motivo,
                    "apuracao.vinculo_encerrado")


def _decidir(s: Session, request: Request, v: ApuracaoVinculoRaiz, status: str, ator: User, motivo: str | None,
             acao: str, extra: dict | None = None) -> dict:
    now = ctx(request).clock.now()
    antes = v.status
    v.status, v.decidido_por, v.decidido_em, v.motivo = status, ator.id, now, motivo
    v.chave_ativa = f"{v.cnpj_raiz}|{v.ambiente}" if status in VIGENTES else None
    audit(s, now, acao, actor_id=ator.id, company_id=v.company_id, target_type="apuracao_vinculo", target_id=v.id,
          trace_id=trace_id_for(request), details={"de": antes, "para": status, "cnpj_raiz": v.cnpj_raiz,
                                                   "ambiente": v.ambiente, "motivo": motivo, **(extra or {})})
    s.commit()
    return _vinculo_out(v)


# ------------------------------------------------------------------------------------------- SUPER_ADMIN
@admin.get("/vinculos", responses=ERRS, summary="SUPER_ADMIN: pedidos e vínculos à raiz (padrão: pendentes).")
def listar_vinculos(status: str = Query("PENDENTE", pattern="^(PENDENTE|ATIVO|RECUSADO|REVOGADO|CANCELADO|TODOS)$"),
                    cu: CurrentUser = Depends(current_user), s: Session = Depends(db_session)) -> list[dict]:
    _require_super(cu)
    q = select(ApuracaoVinculoRaiz, Company).join(Company, Company.id == ApuracaoVinculoRaiz.company_id)
    if status != "TODOS":
        q = q.where(ApuracaoVinculoRaiz.status == status)
    out = []
    for v, c in s.execute(q.order_by(ApuracaoVinculoRaiz.solicitado_em.desc()).limit(200)).all():
        u = s.get(User, v.solicitado_por)
        out.append({**_vinculo_out(v), "company_name": c.name,
                    "solicitante": {"id": v.solicitado_por, "name": u.name if u else None,
                                    "email": u.email if u else None}})
    return out


class DecisaoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisao: Literal["APROVAR", "RECUSAR", "REVOGAR"]
    motivo: str | None = Field(None, max_length=300)
    confirmation_cnpj_raiz: str = Field(pattern=r"^[0-9A-Z]{8}$")
    confirmation_ambiente: Literal["mock", "restricted", "production"]


@admin.post("/vinculos/{vinculo_id}/decisao", responses=ERRS,
            summary="SUPER_ADMIN: aprova ou recusa um pedido PENDENTE, ou revoga um vínculo ATIVO (com confirmação).")
def decidir_vinculo(vinculo_id: str, body: DecisaoIn, request: Request, cu: CurrentUser = Depends(current_user),
                    s: Session = Depends(db_session)) -> dict:
    _require_super(cu)
    v = s.get(ApuracaoVinculoRaiz, vinculo_id, with_for_update=True)
    if v is None:
        raise ProblemError(404, "VINCULO_NOT_FOUND", "Vínculo não encontrado.")
    if (body.confirmation_cnpj_raiz, body.confirmation_ambiente) != (v.cnpj_raiz, v.ambiente):
        raise ProblemError(409, "VINCULO_CONFIRMATION_MISMATCH", "A confirmação não corresponde ao pedido. Nada foi "
                                                                 "alterado.")
    if body.decisao in ("RECUSAR", "REVOGAR") and not (body.motivo or "").strip():
        raise ProblemError(422, "MOTIVO_OBRIGATORIO", "Informe o motivo da recusa ou revogação.")
    if body.decisao == "REVOGAR":
        if v.status != "ATIVO":
            raise ProblemError(409, "VINCULO_NAO_ATIVO", f"Só vínculo ATIVO pode ser revogado (está {v.status}).")
        return _decidir(s, request, v, "REVOGADO", cu.user, body.motivo, "apuracao.vinculo_revogado")
    if v.status != "PENDENTE":
        raise ProblemError(409, "VINCULO_NAO_PENDENTE", f"Pedido já decidido ({v.status}).")
    if body.decisao == "RECUSAR":
        return _decidir(s, request, v, "RECUSADO", cu.user, body.motivo, "apuracao.vinculo_recusado")
    # APROVAR: confere de novo as regras com o estado ATUAL (não o do momento do pedido).
    c = s.get(Company, v.company_id)
    w = s.scalar(select(Workspace).where(Workspace.company_id == v.company_id))
    m = s.scalar(select(Membership).where(Membership.user_id == v.solicitado_por,
                                          Membership.company_id == v.company_id))
    solicitante = s.get(User, v.solicitado_por)
    problemas = []
    if c is None or not c.is_active or c.cnpj != v.cnpj or raiz_de(c.cnpj) != v.cnpj_raiz:
        problemas.append("O CNPJ do workspace não corresponde mais à raiz pedida (ou a empresa está inativa).")
    if w is None or w.status != "ACTIVE":
        problemas.append("O workspace não está ativo.")
    if solicitante is None or not solicitante.is_active or m is None or "admin" not in (m.permissions or []):
        problemas.append("Quem pediu não administra mais o workspace (ou está inativo).")
    if problemas:
        raise ProblemError(409, "VINCULO_REGRAS_NAO_ATENDIDAS", "O pedido não pode ser aprovado: " + " ".join(problemas)
                           + " Recuse o pedido e peça um novo, se for o caso.")
    return _decidir(s, request, v, "ATIVO", cu.user, body.motivo, "apuracao.vinculo_aprovado",
                    {"autoaprovacao": v.solicitado_por == cu.user.id})


# ------------------------------------------------------------------------------------------- interno
def _interno(s: Session, c: Company, com_credencial: bool) -> dict:
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    w = s.scalar(select(Workspace).where(Workspace.company_id == c.id))
    mods = {(m.orgao, m.ambiente): m for m in s.scalars(select(ApuracaoModulo).where(ApuracaoModulo.company_id == c.id))}
    vinc = {a: _vinculo_vigente(s, c.id, a) for a in AMBIENTES}
    modulos = []
    for orgao in ORGAOS:
        for amb in AMBIENTES:
            m = mods.get((orgao, amb))
            bl = bloqueios(c, w, m, vinc[amb], None, orgao, amb)  # o conector confere os seus bloqueios ao ser chamado
            item = {"orgao": orgao, "ambiente": amb, "habilitado": bool(m and m.habilitado),
                    "consulta_automatica": bool(m and m.consulta_automatica),
                    "terceiros_consomem": m.terceiros_consomem if m else "NAO_INFORMADO",
                    "vinculo_status": vinc[amb].status if vinc[amb] else None,
                    "credencial_presente": bool(m and m.credencial_envelope),
                    "bloqueios": [b["code"] for b in bl]}
            if com_credencial:
                item["credencial_envelope"] = m.credencial_envelope if (m and not bl) else None
            modulos.append(item)
    return {"company_id": c.id, "cnpj": c.cnpj, "cnpj_raiz": raiz_de(c.cnpj), "is_active": c.is_active,
            "is_demo": c.cnpj in DEMO_CNPJS, "timezone": c.timezone,
            "workspace_status": w.status if w else None, "modulos": modulos}


@internal.get("/companies/{company_id}/apuracao")
def interno_config(company_id: str, request: Request, s: Session = Depends(db_session)) -> dict:
    """Situação ATUAL da apuração do workspace (sem credencial), para fiscal-api e worker."""
    ctx(request).service_auth.authenticate(request, "apuracao:read")
    c = s.get(Company, company_id)
    if c is None:
        raise ProblemError(404, "COMPANY_NOT_FOUND", "Empresa não encontrada.")
    return _interno(s, c, False)


@internal.get("/apuracao/alvos")
def interno_alvos(request: Request, company_id: str | None = Query(None, max_length=36),
                  s: Session = Depends(db_session)) -> dict:
    """Worker: módulos CBS prontos para consultar (sem nenhum bloqueio do workspace), com o ENVELOPE da credencial —
    que só abre no conector. Lido a cada consulta: desabilitar, revogar ou remover a credencial vale na hora."""
    ctx(request).service_auth.authenticate(request, "apuracao:credencial")
    q = select(Company).where(Company.is_active.is_(True))
    if company_id:
        q = q.where(Company.id == company_id)
    else:
        ids = select(ApuracaoModulo.company_id).where(ApuracaoModulo.habilitado.is_(True))
        q = q.where(Company.id.in_(ids))
    alvos = []
    for c in s.scalars(q.order_by(Company.id)).all():
        d = _interno(s, c, True)
        for m in d["modulos"]:
            if m["orgao"] == "CBS" and not m["bloqueios"]:
                alvos.append({"company_id": c.id, "cnpj_raiz": d["cnpj_raiz"], "timezone": c.timezone,
                              "orgao": "CBS", "ambiente": m["ambiente"], "consulta_automatica": m["consulta_automatica"],
                              "credencial_envelope": m["credencial_envelope"]})
    return {"alvos": alvos}
