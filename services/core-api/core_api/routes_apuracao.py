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
- credencial (cadastrar, trocar, remover, testar) exige admin E apuracao_config: ela pode autorizar serviços além da
  consulta, e o CTRL limita no servidor o que se faz com ela (só consulta CBS; guias e outras operações não existem
  aqui). "Testar conexão" só obtém o token NO CONECTOR (nunca volta ao navegador) e não consome a cota de consultas.
  Estados separados: módulo habilitado, credencial cadastrada, autenticação validada (teste), consulta autorizada e
  sincronização concluída (essas duas só o órgão confirma, numa consulta real: ver fiscal-api);
- "pronto para consultar" é calculado (módulo habilitado + vínculo ATIVO + credencial + workspace ativo + terceiros
  informados + conector liberado + conexão real ATIVADA, fora da Simulação). A conexão real é uma ação explícita por
  workspace e ambiente (admin + apuracao_config, confirmação da raiz e do ambiente, auditoria), nasce desativada e
  se soma à trava da instalação (o conector só opera o real nos ambientes liberados em APURACAO_CBS_REAL_AMBIENTES).
  Só débitos e créditos da CBS em Produção; pagamentos, recolhimentos, guias e IBS por API continuam indisponíveis.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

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
VALIDADE_AVISO_DIAS = 30
PORTAL = {
    "titulo": "Portal de Serviços da Receita Federal — Gerar Credencial de Acesso para API",
    "urls": ["https://servicos.receitafederal.gov.br", "https://consumo.tributos.gov.br"],
    "api": "Reforma Tributária CBS – Apuração Assistida e Devolução de CBS – v2",
    "orientacao": [
        "A credencial é gerada no portal oficial, com login gov.br do representante legal ou procurador da matriz "
        "(ou e-CNPJ). O CTRL nunca pede senha gov.br nem concede o consentimento: ele é dado só no portal.",
        "No portal, escolha a modalidade \"Chaves Secretas\" e a API \"Reforma Tributária CBS – Apuração Assistida "
        "e Devolução de CBS – v2\". Copie o client_id e o client_secret entregues e cadastre-os aqui.",
        "A credencial vale para o estabelecimento matriz (raiz do CNPJ). Remover aqui apaga só a cópia cifrada do "
        "CTRL: para revogar, use o próprio portal.",
    ],
    "fonte": "Receita Integra v1.4 (17/07/2026) e regras das APIs assíncronas v1.1 (14/10/2026).",
}

# Funções que dependem de contratos externos incompletos: aparecem DESABILITADAS, com o motivo (nunca escondidas).
FUNCOES_DESABILITADAS = [
    {"funcao": "CBS_PRODUCAO_RESTRITA", "titulo": "Consulta CBS real na Produção Restrita (testes)",
     "motivo": "A Receita Federal não publicou o endereço da produção restrita das APIs da CBS. A consulta real "
               "existe só em Produção (débitos e créditos), com a conexão real ativada no workspace."},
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


def hoje_de(c: Company, now: datetime) -> date:
    return now.astimezone(ZoneInfo(c.timezone or "America/Sao_Paulo")).date()


def situacao_validade(m: ApuracaoModulo | None, hoje: date) -> dict:
    """Validade INFORMADA pelo administrador (o portal pode não entregá-la). Sem data = não informada, nunca vigente."""
    v = m.credencial_validade if m is not None and m.credencial_envelope else None
    if v is None:
        return {"validade": None, "situacao": "NAO_INFORMADA", "dias": None}
    dias = (v - hoje).days
    sit = "VENCIDA" if dias < 0 else ("VENCE_EM_BREVE" if dias <= VALIDADE_AVISO_DIAS else "VIGENTE")
    return {"validade": v.isoformat(), "situacao": sit, "dias": dias}


def validacao_atual(m: ApuracaoModulo | None) -> dict | None:
    """Último teste de conexão DA CREDENCIAL ATUAL (trocar a credencial descarta o resultado anterior)."""
    if (m is None or not m.credencial_envelope or not m.credencial_validacao_resultado
            or m.credencial_validacao_impressao != m.credencial_impressao
            or (m.credencial_atualizada_em and m.credencial_validacao_em
                and m.credencial_validacao_em < m.credencial_atualizada_em)):
        return None
    return {"resultado": m.credencial_validacao_resultado, "em": m.credencial_validacao_em,
            "codigo": m.credencial_validacao_codigo, "mensagem": m.credencial_validacao_mensagem}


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


def _vinculo_de_outro(s: Session, c: Company, ambiente: str) -> ApuracaoVinculoRaiz | None:
    """Vínculo vigente (pedido ou ativo) da MESMA raiz neste ambiente em OUTRO workspace (matriz ou filial). A consulta
    da CBS abrange a raiz inteira: só um workspace por raiz e ambiente consulta (chave_ativa única no banco)."""
    return s.scalar(select(ApuracaoVinculoRaiz).where(
        ApuracaoVinculoRaiz.cnpj_raiz == raiz_de(c.cnpj), ApuracaoVinculoRaiz.ambiente == ambiente,
        ApuracaoVinculoRaiz.status.in_(VIGENTES), ApuracaoVinculoRaiz.company_id != c.id)
        .order_by(ApuracaoVinculoRaiz.solicitado_em.desc()))


def estabelecimento(cnpj: str) -> str:
    """MATRIZ quando a ordem do estabelecimento (posições 9 a 12 do CNPJ) é 0001; senão FILIAL."""
    return "MATRIZ" if (cnpj or "")[8:12] == "0001" else "FILIAL"


def cnpj_formatado(cnpj: str) -> str:
    v = cnpj or ""
    return f"{v[:2]}.{v[2:5]}.{v[5:8]}/{v[8:12]}-{v[12:14]}" if len(v) == 14 else v


def _msg_raiz_de_outro(c: Company, o: ApuracaoVinculoRaiz, ambiente: str) -> str:
    tipo = "da matriz" if estabelecimento(o.cnpj) == "MATRIZ" else "de uma filial"
    situacao = "tem o vínculo ativo" if o.status == "ATIVO" else "pediu o vínculo (aguardando o SUPER_ADMIN)"
    return (f"A raiz {raiz_de(c.cnpj)} já está com outro workspace em {NOME_AMBIENTE[ambiente]}: o workspace {tipo} "
            f"(CNPJ {cnpj_formatado(o.cnpj)}) {situacao}. A consulta da CBS cobre a raiz inteira e é feita só por "
            "lá; este workspace não testa nem consulta, para não duplicar consultas nem gastar a cota e os tokens da "
            "mesma raiz. A credencial não é copiada nem compartilhada entre workspaces. Para trocar, o SUPER_ADMIN "
            "encerra aquele vínculo (menu “Vínculos da apuração”) e este workspace pede o vínculo.")


def bloqueios(c: Company, w: Workspace | None, m: ApuracaoModulo | None, v: ApuracaoVinculoRaiz | None,
              conector: dict | None, orgao: str, ambiente: str, hoje: date,
              outro: ApuracaoVinculoRaiz | None = None) -> list[dict]:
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
    if v is None and outro is not None:
        add("VINCULO_RAIZ_DE_OUTRO_WORKSPACE", _msg_raiz_de_outro(c, outro, ambiente), "workspace")
    elif v is None:
        add("VINCULO_RAIZ_AUSENTE", "Vínculo à raiz do CNPJ não solicitado neste ambiente.", "workspace")
    elif v.status != "ATIVO":
        add("VINCULO_RAIZ_PENDENTE", "Vínculo à raiz aguardando validação do SUPER_ADMIN.", "workspace")
    if orgao == "CBS" and ambiente != "mock" and (m is None or m.conexao_real_ativada_em is None):
        add("CONEXAO_REAL_DESATIVADA", f"Conexão real com a Receita Federal desativada neste workspace em "
                                       f"{NOME_AMBIENTE[ambiente]} (ativação explícita do administrador).", "workspace")
    if orgao == "CBS":
        if m is None or not m.credencial_envelope:
            add("CREDENCIAL_AUSENTE", "Credencial da API (client_id/client_secret) não cadastrada.", "workspace")
        elif m.credencial_raiz != raiz_de(c.cnpj):
            add("CREDENCIAL_DE_OUTRA_RAIZ", "Credencial cifrada para outra raiz: cadastre de novo.", "workspace")
        else:
            if situacao_validade(m, hoje)["situacao"] == "VENCIDA":
                add("CREDENCIAL_VENCIDA", "Credencial vencida (pela validade informada): gere outra no portal e "
                                          "troque aqui.", "workspace")
            val = validacao_atual(m)
            if val is not None and val["resultado"] == "RECUSADA":
                add("AUTENTICACAO_RECUSADA", "O órgão recusou a autenticação desta credencial no último teste de "
                                             "conexão: confira no portal e troque a credencial.", "workspace")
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
            if orgao == "CBS" and not (conector.get("cofre") or {}).get("disponivel"):
                add("COFRE_INDISPONIVEL", "Cofre do conector sem chave: nenhuma credencial pode ser cifrada nem "
                                          "aberta. O administrador da instalação precisa instalar a chave "
                                          "(deploy/gerar-segredos.sh ou a cópia da custódia).", "instalacao")
            info = ((conector.get("orgaos") or {}).get(orgao) or {}).get("ambientes", {}).get(ambiente) or {}
            if orgao == "IBS":
                add("IBS_SOMENTE_ARQUIVO", "IBS por API indisponível (contrato do CGIBS incompleto): use a "
                                           "importação do arquivo do portal.", "orgao")
            elif ambiente == "mock":
                if not info.get("simulado"):
                    add("SIMULACAO_DESLIGADA", "Governo simulado desligado nesta instalação.", "instalacao")
            elif info.get("real_bloqueado", True):
                itens = info.get("bloqueios") or [{"code": "CONTRATO_NAO_CONFIRMADO", "message": m}
                                                  for m in info.get("motivos") or []]
                for b in itens or [{"code": "CONTRATO_NAO_CONFIRMADO",
                                    "message": "Integração real bloqueada no conector."}]:
                    add(str(b.get("code") or "CONTRATO_NAO_CONFIRMADO"), str(b.get("message") or ""),
                        "instalacao" if b.get("code") in ("REAL_DESLIGADO_NA_INSTALACAO", "SAIDA_NAO_CONFIGURADA")
                        else "orgao")
    return out


AVISO = ("Consulta real da CBS: só débitos e créditos, só em Produção, e só depois que o administrador ATIVAR a conexão "
         "real neste workspace (além da instalação liberada, do vínculo validado e da credencial). Cada solicitação "
         "consome a cota da Receita (4 por API por dia) e lê dados fiscais reais. Pagamentos, recolhimentos, guias e "
         "IBS por API continuam indisponíveis. O ambiente Simulação nunca fala com a Receita.")


def _conexao_real_out(m: ApuracaoModulo | None) -> dict:
    return {"ativa": bool(m is not None and m.conexao_real_ativada_em is not None),
            "ativada_em": m.conexao_real_ativada_em if m is not None else None,
            "ativada_por": m.conexao_real_ativada_por if m is not None else None}


def _cred_out(m: ApuracaoModulo | None, hoje: date) -> dict:
    """Só metadados: nunca client_id, segredo, envelope ou token. "presente" = Credencial cadastrada (não validada)."""
    if m is None or not m.credencial_envelope:
        return {"presente": False, "impressao": None, "kid": None, "atualizada_em": None, "nome": None, "raiz": None,
                "validade": situacao_validade(None, hoje), "validacao": None}
    return {"presente": True, "impressao": m.credencial_impressao, "kid": m.credencial_kid,
            "atualizada_em": m.credencial_atualizada_em, "nome": m.credencial_nome, "raiz": m.credencial_raiz,
            "validade": situacao_validade(m, hoje), "validacao": validacao_atual(m)}


def _vinculo_out(v: ApuracaoVinculoRaiz | None) -> dict | None:
    if v is None:
        return None
    return {"id": v.id, "company_id": v.company_id, "cnpj": v.cnpj, "cnpj_raiz": v.cnpj_raiz, "ambiente": v.ambiente,
            "status": v.status, "solicitado_por": v.solicitado_por, "solicitado_em": v.solicitado_em,
            "decidido_por": v.decidido_por, "decidido_em": v.decidido_em, "motivo": v.motivo}


def config_out(s: Session, c: Company, conector: dict | None, now: datetime) -> dict:
    hoje = hoje_de(c, now)
    w = s.scalar(select(Workspace).where(Workspace.company_id == c.id))
    mods = {(m.orgao, m.ambiente): m for m in s.scalars(select(ApuracaoModulo).where(ApuracaoModulo.company_id == c.id))}
    vinc = {a: _vinculo_vigente(s, c.id, a) for a in AMBIENTES}
    outros = {a: None if vinc[a] is not None else _vinculo_de_outro(s, c, a) for a in AMBIENTES}
    modulos = []
    for orgao in ORGAOS:
        for amb in AMBIENTES:
            m = mods.get((orgao, amb))
            bl = bloqueios(c, w, m, vinc[amb], conector, orgao, amb, hoje, outros[amb])
            modulos.append({
                "orgao": orgao, "orgao_nome": NOME_ORGAO[orgao], "ambiente": amb, "ambiente_nome": NOME_AMBIENTE[amb],
                "habilitado": bool(m and m.habilitado), "consulta_automatica": bool(m and m.consulta_automatica),
                "terceiros_consomem": m.terceiros_consomem if m else "NAO_INFORMADO",
                "version": m.version if m else 0, "credencial": _cred_out(m, hoje) if orgao == "CBS" else None,
                "conexao_real": _conexao_real_out(m) if orgao == "CBS" and amb != "mock" else None,
                # IBS nesta versão: só importação de arquivo (exige módulo habilitado e vínculo ativo).
                "importacao_arquivo": orgao == "IBS" and not [b for b in bl if b["code"] in (
                    "MODULO_DESABILITADO", "VINCULO_RAIZ_AUSENTE", "VINCULO_RAIZ_DE_OUTRO_WORKSPACE",
                    "VINCULO_RAIZ_PENDENTE", "WORKSPACE_INATIVO", "DEMO_OFICIAL")],
                "pronto_para_consultar": orgao == "CBS" and not bl,
                "bloqueios": bl,
            })
    hist = s.scalars(select(ApuracaoVinculoRaiz).where(ApuracaoVinculoRaiz.company_id == c.id)
                     .order_by(ApuracaoVinculoRaiz.solicitado_em.desc()).limit(20)).all()
    return {"company_id": c.id, "cnpj": c.cnpj, "cnpj_raiz": raiz_de(c.cnpj),
            "workspace_status": w.status if w else None, "modulos": modulos,
            # Identificação mostrada na tela (carregada do workspace: o usuário não redigita nada disso).
            "workspace": {"nome": (w.name if w and w.name else c.name), "razao_social": c.name, "cnpj": c.cnpj,
                          "cnpj_raiz": raiz_de(c.cnpj), "estabelecimento": estabelecimento(c.cnpj)},
            "vinculos": {a: _vinculo_out(vinc[a]) for a in AMBIENTES},
            # Raiz vinculada a OUTRO workspace (só o CNPJ e a situação; nenhum dado da credencial de lá).
            "vinculos_de_outro_workspace": {a: None if outros[a] is None else {
                "cnpj": outros[a].cnpj, "estabelecimento": estabelecimento(outros[a].cnpj), "status": outros[a].status}
                for a in AMBIENTES},
            "historico_vinculos": [_vinculo_out(v) for v in hist],
            "conector": None if conector is None else {
                "configurado": conector.get("configurado"), "disponivel": conector.get("disponivel"),
                # Só se o cofre tem chave (nunca o identificador nem a chave): o estado basta para a tela explicar.
                "cofre_disponivel": bool((conector.get("cofre") or {}).get("disponivel"))},
            "funcoes_desabilitadas": FUNCOES_DESABILITADAS, "portal_credencial": PORTAL,
            "aviso": AVISO}


# ------------------------------------------------------------------------------------------- rotas do workspace
@router.get("/companies/{company_id}/apuracao/config", responses=ERRS,
            summary="Configuração da apuração assistida: módulos por órgão e ambiente, credencial (só metadados), "
                    "vínculo à raiz e por que cada módulo não consulta.")
def get_config(request: Request, acc: CompanyAccess = Depends(acesso("apuracao_config", "apuracao_view")),
               s: Session = Depends(db_session)) -> dict:
    return config_out(s, s.get(Company, acc.company.id), situacao_conector(request), ctx(request).clock.now())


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
                       "conexao_real_ativa": m.conexao_real_ativada_em is not None})
        s.commit()
    return config_out(s, c, situacao_conector(request), ctx(request).clock.now())


NomeCred = Field(None, min_length=1, max_length=80, description="Nome dado à credencial no portal (identificação).")
ValidadeCred = Field(None, description="Validade informada pelo administrador, se o portal a mostrar (opcional).")


class CredencialIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: SecretStr = Field(min_length=1, max_length=200)
    client_secret: SecretStr = Field(min_length=1, max_length=500)
    confirmation_cnpj_raiz: str = Field(pattern=r"^[0-9A-Z]{8}$", description="Repete a raiz do CNPJ do workspace.")
    nome: str | None = NomeCred
    validade: date | None = ValidadeCred


class CredencialMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nome: str | None = NomeCred
    validade: date | None = ValidadeCred
    version: int = Field(ge=1, description="Versão lida do módulo. Divergente = 409.")


ADMIN_CREDENCIAL = acesso("admin", "apuracao_config", todas=True)


def _recusar_raiz_de_outro(s: Session, c: Company, ambiente: str) -> None:
    """Testar e ativar a conexão real falam (ou passam a falar) com a Receita por esta raiz: recusados enquanto a raiz
    estiver com outro workspace e este não tiver vínculo próprio. Nada é enviado nem alterado."""
    if _vinculo_vigente(s, c.id, ambiente) is None:
        o = _vinculo_de_outro(s, c, ambiente)
        if o is not None:
            raise ProblemError(409, "VINCULO_RAIZ_DE_OUTRO_WORKSPACE", _msg_raiz_de_outro(c, o, ambiente) +
                               " Nada foi enviado nem alterado.")


def _validade_ok(c: Company, validade: date | None, now: datetime) -> None:
    if validade is not None and validade < hoje_de(c, now):
        raise ProblemError(422, "VALIDADE_VENCIDA", "A validade informada já passou: gere outra credencial no portal. "
                                                    "Nada foi alterado.",
                           errors=[{"field": "validade", "code": "VALIDADE_VENCIDA"}])


def _limpar_validacao(m: ApuracaoModulo) -> None:
    m.credencial_validacao_em = m.credencial_validacao_resultado = m.credencial_validacao_codigo = None
    m.credencial_validacao_mensagem = m.credencial_validacao_impressao = None


@router.put("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial", responses=ERRS,
            summary="Cadastra/troca a credencial do órgão (SÓ GRAVAÇÃO): cifrada no conector; nunca devolvida.")
def put_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                   body: CredencialIn, request: Request, acc: CompanyAccess = Depends(ADMIN_CREDENCIAL),
                   s: Session = Depends(db_session)) -> dict:
    """Salvar NÃO testa a conexão e NÃO inicia sincronização: o teste é uma ação explícita (…/credencial/testar)."""
    c = s.get(Company, acc.company.id, with_for_update=True)
    raiz = raiz_de(c.cnpj)
    if body.confirmation_cnpj_raiz != raiz:
        raise ProblemError(409, "RAIZ_CONFIRMATION_MISMATCH", "A raiz confirmada não é a deste workspace. Nada foi "
                                                              "alterado.")
    _validade_ok(c, body.validade, ctx(request).clock.now())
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
    m.credencial_nome, m.credencial_validade = body.nome, body.validade
    _limpar_validacao(m)  # credencial nova = autenticação ainda não validada
    m.version = (m.version or 0) + 1
    m.updated_by, m.updated_at = acc.user.id, now
    audit(s, now, "apuracao.credencial_" + ("trocada" if troca else "cadastrada"), actor_id=acc.user.id,
          company_id=c.id, target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
          details={"orgao": orgao, "ambiente": ambiente, "impressao": env["impressao"], "kid": env["kid"],
                   "nome": body.nome, "validade": body.validade.isoformat() if body.validade else None,
                   "sincronizacao_iniciada": False})
    s.commit()
    return config_out(s, c, situacao_conector(request), ctx(request).clock.now())


@router.patch("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial", responses=ERRS,
              summary="Atualiza só o nome e a validade informada da credencial cadastrada (o segredo não muda).")
def patch_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                     body: CredencialMeta, request: Request, acc: CompanyAccess = Depends(ADMIN_CREDENCIAL),
                     s: Session = Depends(db_session)) -> dict:
    c = s.get(Company, acc.company.id)
    now = ctx(request).clock.now()
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    if m is None or not m.credencial_envelope:
        raise ProblemError(409, "CREDENCIAL_AUSENTE", "Nenhuma credencial cadastrada neste ambiente.")
    if body.version != m.version:
        raise ProblemError(409, "VERSION_CONFLICT", "O módulo foi alterado em outra sessão. Recarregue e revise. "
                                                    "Nada foi alterado.")
    if "validade" in body.model_fields_set:
        _validade_ok(c, body.validade, now)

    def meta() -> dict:
        return {"nome": m.credencial_nome,
                "validade": m.credencial_validade.isoformat() if m.credencial_validade else None}

    antes = meta()
    if "nome" in body.model_fields_set:
        m.credencial_nome = body.nome
    if "validade" in body.model_fields_set:
        m.credencial_validade = body.validade
    depois = meta()
    if antes != depois:
        m.version += 1
        m.updated_by, m.updated_at = acc.user.id, now
        audit(s, now, "apuracao.credencial_metadados", actor_id=acc.user.id, company_id=c.id,
              target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
              details={"orgao": orgao, "ambiente": ambiente, "impressao": m.credencial_impressao, "de": antes,
                       "para": depois})
    s.commit()
    return config_out(s, c, situacao_conector(request), now)


def _http_do_orgao(d: dict) -> int | None:
    for e in d.get("errors") or []:
        campo = str(e.get("field") or "") if isinstance(e, dict) else ""
        if campo.startswith("http_") and campo[5:].isdigit():
            return int(campo[5:])
    return None


# Falhas de rede do conector real com diagnóstico próprio (nada chegou ao órgão): mostradas como vieram.
DIAGNOSTICOS_SEM_ENVIO = ("TLS_NAO_CONFIAVEL", "SAIDA_RECUSOU")


@router.post("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial/testar", responses=ERRS,
             summary="Testar conexão (ação explícita): o conector obtém ou reaproveita o token NO SERVIDOR. Não consulta "
                     "débitos nem créditos, não consome a cota e não devolve token.")
def testar_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                      request: Request, acc: CompanyAccess = Depends(ADMIN_CREDENCIAL),
                      s: Session = Depends(db_session)) -> dict:
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    c = s.get(Company, acc.company.id)
    raiz = raiz_de(c.cnpj)
    if c.cnpj in DEMO_CNPJS and ambiente != "mock":
        raise ProblemError(422, "DEMO_COMPANY_OFFICIAL_BLOCKED", "Empresa de demonstração não usa ambientes oficiais.")
    m = _modulo(s, c.id, orgao, ambiente)
    if m is None or not m.credencial_envelope:
        raise ProblemError(409, "CREDENCIAL_AUSENTE", "Nenhuma credencial cadastrada neste ambiente: nada a testar.")
    if m.credencial_raiz != raiz:
        raise ProblemError(409, "CREDENCIAL_DE_OUTRA_RAIZ", "Credencial cifrada para outra raiz: cadastre de novo.")
    _recusar_raiz_de_outro(s, c, ambiente)
    if ambiente != "mock" and m.conexao_real_ativada_em is None:
        raise ProblemError(409, "CONEXAO_REAL_DESATIVADA", "O teste fala com a Receita Federal: ative antes a conexão "
                                                           "real deste workspace neste ambiente. Nada foi enviado.")
    envelope, impressao = m.credencial_envelope, m.credencial_impressao
    s.rollback()  # não segura o registro durante a chamada ao conector
    http = _conector(request)
    try:
        r = http.post("/internal/v1/cbs/autenticacao/testar", headers=_headers(request), timeout=30.0, json={
            "company_id": c.id, "orgao": orgao, "ambiente": ambiente, "cnpj_raiz": raiz, "envelope": envelope})
    except httpx.HTTPError:
        raise ProblemError(503, "APURACAO_CONECTOR_INDISPONIVEL", "Conector da apuração indisponível. Nada foi "
                                                                  "testado.") from None
    try:
        d = r.json()
    except ValueError:
        d = {}
    d = d if isinstance(d, dict) else {}
    http_orgao = _http_do_orgao(d)
    erro = next((e for e in d.get("errors") or [] if isinstance(e, dict)), {})
    if r.status_code == 200 and d.get("autenticado"):
        resultado, codigo = "VALIDADA", None
        if d.get("token_reaproveitado"):
            mensagem = ("Token ainda válido reaproveitado do servidor: a autenticação foi confirmada pelo órgão em "
                        f"{d.get('token_obtido_em')} (UTC). Uma revogação feita depois no portal só aparece quando o "
                        "token expirar.")
        else:
            mensagem = "Autenticação aceita agora pelo órgão (token obtido e guardado só no servidor)."
        mensagem = (mensagem + (" Governo SIMULADO." if d.get("simulado") else ""))[:300]
    elif r.status_code == 424 and http_orgao in (401, 403):
        resultado, codigo = "RECUSADA", str(erro.get("code") or f"HTTP_{http_orgao}")[:60]
        mensagem = (f"O órgão recusou a autenticação (HTTP {http_orgao}): " + str(erro.get("message") or ""))[:300]
    else:
        resultado, codigo, mensagem = None, None, None
    now = ctx(request).clock.now()
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    if m is None or m.credencial_impressao != impressao or m.credencial_envelope != envelope:
        s.rollback()
        raise ProblemError(409, "CREDENCIAL_ALTERADA", "A credencial foi trocada ou removida durante o teste. "
                                                       "Recarregue e teste de novo.")
    detalhes = {"orgao": orgao, "ambiente": ambiente, "impressao": impressao, "resultado": resultado or "SEM_RESULTADO",
                "http_conector": r.status_code, "http_orgao": http_orgao, "codigo": codigo or d.get("code"),
                "codigo_detalhe": str(erro.get("code"))[:60] if erro.get("code") else None,
                "token_reaproveitado": bool(d.get("token_reaproveitado")), "token_obtido_em": d.get("token_obtido_em"),
                "simulado": bool(d.get("simulado"))}
    if resultado is not None:
        m.credencial_validacao_em, m.credencial_validacao_resultado = now, resultado
        m.credencial_validacao_codigo, m.credencial_validacao_mensagem = codigo, mensagem
        m.credencial_validacao_impressao = impressao
    audit(s, now, "apuracao.credencial_testada", actor_id=acc.user.id, company_id=c.id,
          target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
          details=detalhes)
    s.commit()
    if resultado is None:
        if r.status_code == 503 and d.get("code") == "CONECTOR_BLOQUEADO":
            raise ProblemError(409, "TESTE_BLOQUEADO", "Teste indisponível neste ambiente: a integração real com a "
                               "Receita Federal não está liberada nesta instalação para este ambiente. Nada foi "
                               "enviado.",
                               errors=[{"code": e.get("code"), "message": e.get("message")}
                                       for e in d.get("errors") or [] if isinstance(e, dict)])
        if r.status_code == 429 or http_orgao == 429:
            raise ProblemError(429, "LIMITE_TOKEN", "O órgão limita a 2 tokens por hora por credencial. Tente mais "
                                                    "tarde; o resultado anterior foi mantido.")
        if r.status_code == 422:
            raise ProblemError(409, "CREDENCIAL_INVALIDA", "A credencial cifrada não abre para este workspace, órgão, "
                                                           "ambiente e raiz: cadastre de novo.")
        if erro.get("code") in DIAGNOSTICOS_SEM_ENVIO:  # mensagem do próprio conector: só o host, nada sensível
            raise ProblemError(503, str(erro["code"]), str(erro.get("message") or "Nada foi enviado.")[:300])
        raise ProblemError(503, "ORGAO_INDISPONIVEL", "O órgão ou o conector não responderam como esperado. Nada foi "
                                                      "concluído; o resultado anterior foi mantido.")
    return {"resultado": resultado, "mensagem": mensagem, "codigo": codigo, "em": now,
            "token_reaproveitado": bool(d.get("token_reaproveitado")), "token_obtido_em": d.get("token_obtido_em"),
            "config": config_out(s, c, situacao_conector(request), now)}


class ConexaoRealIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ativar: bool
    confirmation_cnpj_raiz: str | None = Field(None, pattern=r"^[0-9A-Z]{8}$",
                                               description="Ativar: repete a raiz do CNPJ do workspace.")
    confirmation_ambiente: Literal["restricted", "production"] | None = Field(
        None, description="Ativar: repete o ambiente (o mesmo da rota).")
    version: int = Field(ge=0, description="Versão lida do módulo (ativar). Divergente = 409.")


@router.put("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/conexao-real", responses=ERRS,
            summary="Ativa/desativa a conexão REAL com a Receita Federal (CBS: teste de autenticação e consultas de "
                    "débitos e créditos) neste workspace e ambiente. Não consulta nada ao ativar.")
def put_conexao_real(company_id: str, orgao: Literal["CBS"], ambiente: Literal["restricted", "production"],
                     body: ConexaoRealIn, request: Request, acc: CompanyAccess = Depends(ADMIN_CREDENCIAL),
                     s: Session = Depends(db_session)) -> dict:
    """Ativar exige: confirmação da raiz e do ambiente, versão lida e a consulta automática DESLIGADA (a primeira
    consulta real é sempre pedida por alguém). Desativar vale na hora e sempre é aceito: o worker relê a configuração
    a cada passo e não envia mais nada (tíquetes em andamento deixam de ser acompanhados e podem virar lacuna)."""
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    c = s.get(Company, acc.company.id, with_for_update=True)
    now = ctx(request).clock.now()
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    ativa = m is not None and m.conexao_real_ativada_em is not None
    if body.ativar:
        if c.cnpj in DEMO_CNPJS:
            raise ProblemError(422, "DEMO_COMPANY_OFFICIAL_BLOCKED", "Empresa de demonstração não usa ambientes "
                                                                     "oficiais.")
        if body.confirmation_cnpj_raiz != raiz_de(c.cnpj) or body.confirmation_ambiente != ambiente:
            raise ProblemError(409, "CONFIRMACAO_DIVERGENTE", "Confirme a raiz do CNPJ deste workspace e o ambiente. "
                                                              "Nada foi alterado.")
        if body.version != (m.version if m else 0):
            raise ProblemError(409, "VERSION_CONFLICT", "O módulo foi alterado em outra sessão. Recarregue e revise. "
                                                        "Nada foi alterado.")
        _recusar_raiz_de_outro(s, c, ambiente)
        if m is not None and m.consulta_automatica:
            raise ProblemError(409, "CONSULTA_AUTOMATICA_LIGADA", "Desligue a consulta automática antes de ativar a "
                                                                  "conexão real: a primeira consulta real deve ser "
                                                                  "pedida na tela. Nada foi alterado.")
        if ativa:
            return config_out(s, c, situacao_conector(request), now)
        if m is None:
            m = ApuracaoModulo(company_id=c.id, orgao=orgao, ambiente=ambiente, version=0, created_at=now,
                               updated_at=now)
            s.add(m)
        m.conexao_real_ativada_em, m.conexao_real_ativada_por = now, acc.user.id
    else:
        if not ativa:
            return config_out(s, c, situacao_conector(request), now)
        m.conexao_real_ativada_em = m.conexao_real_ativada_por = None
    m.version = (m.version or 0) + 1
    m.updated_by, m.updated_at = acc.user.id, now
    audit(s, now, "apuracao.conexao_real_" + ("ativada" if body.ativar else "desativada"), actor_id=acc.user.id,
          company_id=c.id, target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}",
          trace_id=trace_id_for(request),
          details={"orgao": orgao, "ambiente": ambiente, "cnpj_raiz": raiz_de(c.cnpj), "consulta_iniciada": False,
                   "consulta_automatica": bool(m.consulta_automatica)})
    s.commit()
    return config_out(s, c, situacao_conector(request), now)


@router.delete("/companies/{company_id}/apuracao/modulos/{orgao}/{ambiente}/credencial", responses=ERRS,
               summary="Remove a cópia local da credencial (o envelope é apagado; consultas param). NÃO revoga no "
                       "portal da Receita Federal: a revogação é feita lá.")
def delete_credencial(company_id: str, orgao: Literal["CBS"], ambiente: Literal["mock", "restricted", "production"],
                      request: Request, acc: CompanyAccess = Depends(ADMIN_CREDENCIAL),
                      s: Session = Depends(db_session)) -> dict:
    c = s.get(Company, acc.company.id)
    m = _modulo(s, c.id, orgao, ambiente, lock=True)
    if m is not None and m.credencial_envelope:
        now = ctx(request).clock.now()
        impressao = m.credencial_impressao
        m.credencial_envelope = m.credencial_kid = m.credencial_impressao = m.credencial_raiz = None
        m.credencial_nome = m.credencial_validade = None
        _limpar_validacao(m)
        m.credencial_atualizada_em, m.credencial_atualizada_por = now, acc.user.id
        m.version += 1
        m.updated_by, m.updated_at = acc.user.id, now
        audit(s, now, "apuracao.credencial_removida", actor_id=acc.user.id, company_id=c.id,
              target_type="apuracao_modulo", target_id=f"{orgao}:{ambiente}", trace_id=trace_id_for(request),
              details={"orgao": orgao, "ambiente": ambiente, "impressao": impressao, "revogada_no_portal": False})
        s.commit()
    return config_out(s, c, situacao_conector(request), ctx(request).clock.now())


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
def _interno(s: Session, c: Company, com_credencial: bool, now: datetime) -> dict:
    from .seed import DEMO_CNPJS  # noqa: PLC0415

    hoje = hoje_de(c, now)
    w = s.scalar(select(Workspace).where(Workspace.company_id == c.id))
    mods = {(m.orgao, m.ambiente): m for m in s.scalars(select(ApuracaoModulo).where(ApuracaoModulo.company_id == c.id))}
    vinc = {a: _vinculo_vigente(s, c.id, a) for a in AMBIENTES}
    outros = {a: None if vinc[a] is not None else _vinculo_de_outro(s, c, a) for a in AMBIENTES}
    modulos = []
    for orgao in ORGAOS:
        for amb in AMBIENTES:
            m = mods.get((orgao, amb))
            bl = bloqueios(c, w, m, vinc[amb], None, orgao, amb, hoje, outros[amb])  # o conector confere os seus bloqueios ao ser chamado
            item = {"orgao": orgao, "ambiente": amb, "habilitado": bool(m and m.habilitado),
                    "consulta_automatica": bool(m and m.consulta_automatica),
                    "terceiros_consomem": m.terceiros_consomem if m else "NAO_INFORMADO",
                    "vinculo_status": vinc[amb].status if vinc[amb] else None,
                    "credencial_presente": bool(m and m.credencial_envelope),
                    "credencial_atualizada_em": m.credencial_atualizada_em if (m and m.credencial_envelope) else None,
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
    return _interno(s, c, False, ctx(request).clock.now())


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
        d = _interno(s, c, True, ctx(request).clock.now())
        for m in d["modulos"]:
            if m["orgao"] == "CBS" and not m["bloqueios"]:
                alvos.append({"company_id": c.id, "cnpj_raiz": d["cnpj_raiz"], "timezone": c.timezone,
                              "orgao": "CBS", "ambiente": m["ambiente"], "consulta_automatica": m["consulta_automatica"],
                              "credencial_envelope": m["credencial_envelope"]})
    return {"alvos": alvos}
