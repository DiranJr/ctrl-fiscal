"""Conector da apuração assistida (interno; não roteado pelo gateway; exige identidade de serviço).

Módulos isolados por órgão (CBS/RFB e IBS/CGIBS). Sem banco: credenciais chegam como envelope cifrado (guardado pelo
core) e só abrem aqui, com o mesmo dono (empresa, órgão, ambiente, raiz). Token, credencial e URL assinada nunca saem
deste serviço nem vão para log. CBS real: só em produção, só débitos e créditos, só com o ambiente liberado na
instalação (APURACAO_CBS_REAL_AMBIENTES) e pela saída apuracao-saida; quem chama (core/worker) confere antes a ativação
do workspace. IBS real: bloqueado em código. O ambiente "mock" usa o governo simulado quando habilitado (testes).
"""
from __future__ import annotations

import base64
import hashlib
import logging
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from ctrl_common.clock import Clock, SystemClock
from ctrl_common.cofre import Cofre, CofreIndisponivel, EnvelopeInvalido
from ctrl_common.problems import ProblemError, install_problem_handlers
from ctrl_common.service_auth import ServiceAuthenticator
from ctrl_common.web import BodySizeLimitMiddleware, TraceMiddleware

from . import credencial as cred_mod
from .modulos.base import ErroOrgao, ModuloBloqueado, NaoEnviado, ResultadoIncerto
from .modulos.cbs import contrato as cbs_contrato
from .modulos.cbs.real import ProvedorCbsReal
from .modulos.cbs.simulado import GovernoCbsSimulado, ProvedorCbsSimulado
from .modulos.ibs import contrato as ibs_contrato
from .settings import ConectorSettings

log = logging.getLogger("apuracao_conector")
Ambiente = Literal["mock", "restricted", "production"]
Orgao = Literal["CBS", "IBS"]
RAIZ = r"^[0-9]{8}$"
UUID = r"^[0-9a-f-]{36}$"


class DonoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    company_id: str = Field(pattern=UUID)
    orgao: Orgao
    ambiente: Ambiente
    cnpj_raiz: str = Field(pattern=RAIZ)

    def dono(self) -> cred_mod.Dono:
        return cred_mod.Dono(self.company_id, self.orgao, self.ambiente, self.cnpj_raiz)


class CifrarIn(DonoIn):
    client_id: str = Field(min_length=1, max_length=200)
    client_secret: str = Field(min_length=1, max_length=500)

    def __repr__(self) -> str:
        return f"CifrarIn(orgao={self.orgao}, ambiente={self.ambiente}, client_id=***, client_secret=***)"

    __str__ = __repr__


class EnvelopeIn(DonoIn):
    envelope: str = Field(min_length=16, max_length=4000)


class CbsSolicitarIn(EnvelopeIn):
    api: Literal["debitos", "creditos", "pagamentos", "recolhimentos"]


class CbsTiqueteIn(EnvelopeIn):
    tiquete: str = Field(min_length=8, max_length=120, pattern=r"^[A-Za-z0-9._-]+$")


def create_app(settings: ConectorSettings, clock: Clock | None = None,
               governo_cbs: GovernoCbsSimulado | None = None, transporte_rfb=None) -> FastAPI:  # noqa: ANN001
    """governo_cbs: governo simulado injetado pelos testes (só vale com simulado_habilitado).
    transporte_rfb: httpx.BaseTransport do servidor SIMULADO da Receita (só testes do provedor real)."""
    settings.validate()
    clock = clock or SystemClock()
    cofre = Cofre(settings.chaves_cofre, settings.chave_atual)
    auth = ServiceAuthenticator(settings.internal_clients)
    simulado_cbs = None
    if settings.simulado_habilitado:
        simulado_cbs = ProvedorCbsSimulado(governo_cbs or GovernoCbsSimulado(clock))
    app = FastAPI(title="CTRL Fiscal — conector da apuração assistida (interno)", version="0.1.0",
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.simulado_cbs = simulado_cbs
    # Um provedor real por ambiente, para a vida do processo: o cache de tokens (limite de 2 por hora) mora nele.
    reais_cbs = {a: ProvedorCbsReal(a, clock, habilitados=settings.cbs_real_ambientes, saida_url=settings.saida_url,
                                    hosts_download=settings.hosts_download, transporte=transporte_rfb)
                 for a in ("restricted", "production")}
    app.state.reais_cbs = reais_cbs
    install_problem_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware, default_limit=16 * 1024)
    app.add_middleware(TraceMiddleware)

    def provedor_cbs(ambiente: str):  # noqa: ANN202
        if ambiente == "mock":
            if simulado_cbs is None:
                raise ModuloBloqueado("SIMULACAO_DESLIGADA", ["Governo simulado desligado neste ambiente de execução."])
            return simulado_cbs
        return reais_cbs[ambiente]

    def abrir(body: EnvelopeIn) -> cred_mod.Credencial:
        try:
            return cred_mod.abrir(cofre, body.dono(), body.envelope)
        except CofreIndisponivel:
            raise ProblemError(503, "COFRE_INDISPONIVEL", "Cofre do conector sem chave configurada.") from None
        except (EnvelopeInvalido, ValueError, KeyError):
            raise ProblemError(422, "CREDENCIAL_INVALIDA",
                               "Credencial cifrada inválida para esta empresa, órgão, ambiente e raiz.") from None

    def chamar(fn, *args):  # noqa: ANN001, ANN002, ANN202
        try:
            return fn(*args)
        except ModuloBloqueado as exc:
            raise ProblemError(503, "CONECTOR_BLOQUEADO", "Integração com o órgão bloqueada.",
                               errors=[{"code": exc.codigo, "message": m} for m in exc.motivos]) from None
        except NaoEnviado as exc:
            raise ProblemError(503, "NAO_ENVIADO", "Nada foi enviado ao órgão.",
                               errors=[{"code": exc.codigo, "message": exc.mensagem[:300],
                                        **({"field": f"http_{exc.status}"} if exc.status else {})}]) from None
        except ResultadoIncerto:
            raise ProblemError(504, "RESULTADO_INCERTO",
                               "O órgão pode ter aceitado o pedido sem responder: não repita às cegas.") from None
        except ErroOrgao as exc:
            raise ProblemError(502 if exc.status >= 500 else (429 if exc.status == 429 else 424), "ORGAO_ERRO",
                               "O órgão recusou ou falhou ao atender o pedido.",
                               errors=[{"code": exc.codigo, "message": exc.mensagem[:300],
                                        "field": f"http_{exc.status}"}]) from None

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "service": "apuracao-conector"}

    @app.get("/ready")
    def ready() -> dict:
        if not cofre.disponivel:
            raise ProblemError(503, "COFRE_INDISPONIVEL", "Cofre do conector sem chave configurada.")
        return {"status": "ready"}

    @app.get("/internal/v1/modulos")
    def modulos(request: Request) -> dict:
        auth.authenticate(request, "modulos:read")
        def cbs(a: str) -> dict:
            mot = (cbs_contrato.bloqueios_reais(a) if a == "mock" else reais_cbs[a].motivos())
            return {"real_bloqueado": bool(mot), "motivos": [m for _, m in mot],
                    "bloqueios": [{"code": c, "message": m} for c, m in mot],
                    "apis_reais": list(cbs_contrato.APIS_LIBERADAS) if not mot else [],
                    "simulado": a == "mock" and simulado_cbs is not None}

        return {"orgaos": [
            {"orgao": "CBS", "contrato": cbs_contrato.CONTRATO, "documentos": list(cbs_contrato.DOCUMENTOS),
             "ambientes": {a: cbs(a) for a in ("mock", "restricted", "production")}},
            {"orgao": "IBS", "contrato": ibs_contrato.CONTRATO, "documentos": list(ibs_contrato.DOCUMENTOS),
             "ambientes": {a: {"real_bloqueado": True, "motivos": ibs_contrato.bloqueios_reais(a),
                               "bloqueios": [{"code": "CONTRATO_NAO_CONFIRMADO", "message": m}
                                             for m in ibs_contrato.bloqueios_reais(a)],
                               "apis_reais": [], "simulado": False}
                           for a in ("mock", "restricted", "production")}},
        ], "cofre": {"disponivel": cofre.disponivel, "chave_atual": cofre.atual}}

    @app.post("/internal/v1/credenciais/cifrar")
    def cifrar(body: CifrarIn, request: Request) -> dict:
        auth.authenticate(request, "credenciais:write")
        try:
            return cred_mod.cifrar(cofre, body.dono(), cred_mod.Credencial(body.client_id, body.client_secret))
        except CofreIndisponivel:
            raise ProblemError(503, "COFRE_INDISPONIVEL", "Cofre do conector sem chave configurada.") from None

    @app.post("/internal/v1/credenciais/verificar")
    def verificar(body: EnvelopeIn, request: Request) -> dict:
        """Conferência do cofre (backup, restauração, troca de chave): só ABRE o envelope com as chaves daqui e o
        mesmo dono. Não chama o órgão, não devolve a credencial e não muda nada."""
        auth.authenticate(request, "credenciais:write")
        cred = abrir(body)
        kid = Cofre.kid_de(base64.b64decode(body.envelope, validate=True))
        return {"abre": True, "kid": kid, "chave_atual": cofre.atual, "precisa_recifrar": kid != cofre.atual,
                "impressao": cred.impressao()}

    @app.post("/internal/v1/credenciais/recifrar")
    def recifrar(body: EnvelopeIn, request: Request) -> dict:
        """Troca de chave: o core manda o envelope antigo e guarda o novo (mesma credencial, chave atual)."""
        auth.authenticate(request, "credenciais:write")
        cred = abrir(body)
        return cred_mod.cifrar(cofre, body.dono(), cred)

    # ---------------------------------------------------------------- CBS (contrato interno da E3)
    def exigir_cbs(body: DonoIn) -> None:
        if body.orgao != "CBS":
            raise ProblemError(422, "ORGAO_INVALIDO", "Rota exclusiva do módulo CBS.")

    @app.post("/internal/v1/cbs/autenticacao/testar")
    def cbs_testar_autenticacao(body: EnvelopeIn, request: Request) -> dict:
        """Teste de conexão pedido pelo administrador: obtém (ou reaproveita) o token NO SERVIDOR. Não consulta débitos
        nem créditos, não consome a cota de 4 consultas e nunca devolve token, client_id ou segredo."""
        auth.authenticate(request, "credenciais:testar")
        exigir_cbs(body)
        prov = chamar(provedor_cbs, body.ambiente)
        if not prov.simulado:
            chamar(prov.exigir_liberado)  # bloqueado antes de abrir a credencial
        r = chamar(prov.testar_autenticacao, abrir(body))
        return {"autenticado": bool(r.get("autenticado")), "token_reaproveitado": bool(r.get("token_reaproveitado")),
                "token_valido_ate": r.get("token_valido_ate"), "token_obtido_em": r.get("token_obtido_em"),
                "simulado": prov.simulado,
                "contrato": cbs_contrato.CONTRATO}

    @app.post("/internal/v1/cbs/solicitacoes")
    def cbs_solicitar(body: CbsSolicitarIn, request: Request) -> dict:
        auth.authenticate(request, "cbs:consultar")
        exigir_cbs(body)
        prov = chamar(provedor_cbs, body.ambiente)
        if not prov.simulado:
            chamar(prov.exigir_liberado, body.api)  # bloqueado antes de abrir a credencial
        r = chamar(prov.solicitar, abrir(body), body.api, body.cnpj_raiz)
        return {"tiquete": r["tiqueteSolicitacao"], "tea_segundos": r.get("tEASegundos"), "contrato": cbs_contrato.CONTRATO,
                "simulado": prov.simulado}

    @app.post("/internal/v1/cbs/situacao")
    def cbs_situacao(body: CbsTiqueteIn, request: Request) -> dict:
        auth.authenticate(request, "cbs:consultar")
        exigir_cbs(body)
        prov = chamar(provedor_cbs, body.ambiente)
        if not prov.simulado:
            chamar(prov.exigir_liberado)
        r = chamar(prov.situacao, abrir(body), body.tiquete)
        return {"tiquete": body.tiquete, "situacao": r["situacao"], "codigo_erro": r.get("codigoErro"),
                "mensagem_erro": r.get("mensagemErro"), "simulado": prov.simulado}

    @app.post("/internal/v1/cbs/arquivo")
    def cbs_arquivo(body: CbsTiqueteIn, request: Request) -> Response:
        """Baixa o arquivo pela URL assinada (que nunca sai daqui) e devolve os bytes com o sha256."""
        auth.authenticate(request, "cbs:consultar")
        exigir_cbs(body)
        prov = chamar(provedor_cbs, body.ambiente)
        if not prov.simulado:
            chamar(prov.exigir_liberado)
        dados = chamar(prov.baixar, abrir(body), body.tiquete)
        return Response(dados, media_type="application/json",
                        headers={"X-Arquivo-Sha256": hashlib.sha256(dados).hexdigest(),
                                 "X-Contrato": cbs_contrato.CONTRATO.encode("ascii", "replace").decode(),
                                 "X-Simulado": "true" if prov.simulado else "false"})  # no-store vem do TraceMiddleware

    return app
