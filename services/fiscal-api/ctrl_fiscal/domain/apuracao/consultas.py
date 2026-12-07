"""Consultas CBS assíncronas (débitos/créditos) executadas pelo worker, com cota, lease/fencing e lacunas explícitas.

Garantias:
- uma solicitação não final por empresa/ambiente/API (índice único em chave_ativa);
- cota: slot único por raiz/ambiente/API/dia (Brasília) reservado ANTES do POST; sem slot, nada é enviado; slot
  devolvido quando garantidamente nada saiu (bloqueio do conector, conector fora do ar antes de enviar);
- POST incerto (timeout depois do envio) => INCERTA, nunca repetido às cegas (lacuna possível na cobertura);
- bruto + observações + estado + CONCLUIDA na MESMA transação, condicionada ao lease (fencing): lease perdido entre o
  download e a gravação => nada é gravado; quem ficou com o lease baixa de novo (arquivo vale 48 h);
- configuração relida no core a cada passo (módulo, vínculo à raiz, credencial): desabilitar vale na hora.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from ctrl_common.clock import Clock

from ...clients import ApuracaoClient, ApuracaoErro, CoreClient, UpstreamError
from ...models import ApuracaoCota, ApuracaoSolicitacao
from ..common import DomainError, audit
from ..leases import lease_free, try_acquire
from . import cbs
from .comum import (
    APIS_CBS,
    APIS_CONSULTA,
    APIS_SO_SIMULADAS,
    COTA_POR_API_DIA,
    LIMITE_PROCESSAMENTO_MIN,
    SP,
    VALIDADE_ARQUIVO_HORAS,
    dia_sp,
)

log = logging.getLogger("ctrl.apuracao")
ATIVOS = ("AGENDADA", "AGUARDANDO", "BAIXANDO")
FINAIS = ("CONCLUIDA", "NAO_ENVIADA", "ERRO", "EXPIRADA", "INCERTA")
MAX_TENTATIVAS_CONECTOR = 5
NOMES = {"AGENDADA": "Agendada", "AGUARDANDO": "Aguardando o órgão", "BAIXANDO": "Baixando o arquivo",
         "CONCLUIDA": "Concluída", "NAO_ENVIADA": "Não enviada (nada saiu)", "ERRO": "Recusada pelo órgão",
         "EXPIRADA": "Expirada (lacuna)", "INCERTA": "Incerta (lacuna possível)"}


def chave_ativa(company_id: str, ambiente: str, api: str) -> str:
    return f"{company_id}|{ambiente}|{api}"


def cota_usada(s: Session, raiz: str, ambiente: str, now: datetime) -> dict:
    dia = dia_sp(now)
    rows = s.execute(select(ApuracaoCota.api, func.count()).where(
        ApuracaoCota.cnpj_raiz == raiz, ApuracaoCota.ambiente == ambiente, ApuracaoCota.dia == dia)
        .group_by(ApuracaoCota.api)).all()
    usados = {api: 0 for api in APIS_CONSULTA} | {a: n for a, n in rows}
    return {"dia": dia.isoformat(), "limite_por_api": COTA_POR_API_DIA, "usadas": usados,
            "restantes": {a: max(0, COTA_POR_API_DIA - n) for a, n in usados.items()}}


def criar(s: Session, *, company_id: str, ambiente: str, raiz: str, api: str, origem: str, user_id: str | None,
          now: datetime, trace_id: str | None = None) -> ApuracaoSolicitacao:
    if api in APIS_SO_SIMULADAS and ambiente != "mock":
        raise DomainError(422, "API_NAO_LIBERADA", f"Consulta de {api}: só documentada pela RFB (liberação não "
                                                   "confirmada). Disponível apenas no ambiente Simulação.")
    if api not in APIS_CONSULTA:
        raise DomainError(422, "API_NAO_LIBERADA", "Só débitos e créditos foram liberados pela RFB.")
    if cota_usada(s, raiz, ambiente, now)["restantes"][api] <= 0:
        raise DomainError(409, "COTA_ESGOTADA", f"As {COTA_POR_API_DIA} consultas de hoje para {api} já foram usadas "
                                                "(limite do órgão por API, por dia e por credencial).")
    sol = ApuracaoSolicitacao(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, orgao="CBS", api=api,
                              origem=origem, status="AGENDADA", chave_ativa=chave_ativa(company_id, ambiente, api),
                              proxima_em=now, verificacoes=0, fencing_token=0, attempts=0, solicitado_por=user_id,
                              created_at=now)
    s.add(sol)
    try:
        s.flush()
    except IntegrityError:
        s.rollback()
        raise DomainError(409, "CONSULTA_EM_ANDAMENTO", f"Já existe consulta de {api} em andamento neste ambiente.") \
            from None
    audit(s, now, "apuracao.consulta_agendada", company_id=company_id, actor_id=user_id,
          actor_type="user" if user_id else "system", target_type="apuracao_solicitacao", target_id=sol.id,
          details={"api": api, "ambiente": ambiente, "origem": origem}, trace_id=trace_id)
    return sol


def solicitacao_out(sol: ApuracaoSolicitacao) -> dict:
    return {"id": sol.id, "api": sol.api, "ambiente": sol.ambiente, "origem": sol.origem, "status": sol.status,
            "status_nome": NOMES.get(sol.status, sol.status), "tiquete": sol.tiquete, "simulado": sol.simulado,
            "codigo": sol.codigo, "mensagem": sol.mensagem, "verificacoes": sol.verificacoes,
            "cota": {"dia": sol.cota_dia.isoformat() if sol.cota_dia else None, "slot": sol.cota_slot},
            "solicitado_em": sol.solicitado_em, "concluido_em": sol.concluido_em, "proxima_em": sol.proxima_em,
            "arquivo_id": sol.arquivo_id, "created_at": sol.created_at, "finished_at": sol.finished_at}


# ------------------------------------------------------------------------------------------- worker
def acquire(sessions: sessionmaker, clock: Clock, owner: str, lease_seconds: int) -> tuple[str, int] | None:
    now = clock.now()
    with sessions() as s, s.begin():
        rows = s.execute(select(ApuracaoSolicitacao.id, ApuracaoSolicitacao.fencing_token).where(
            ApuracaoSolicitacao.status.in_(ATIVOS), ApuracaoSolicitacao.proxima_em <= now,
            lease_free(ApuracaoSolicitacao, now)).order_by(ApuracaoSolicitacao.proxima_em, ApuracaoSolicitacao.id)
            .limit(3).with_for_update(skip_locked=True)).all()
        for sid, tok in rows:
            if try_acquire(s, ApuracaoSolicitacao, sid, tok, owner, now, lease_seconds):
                return sid, tok + 1
    return None


def _travar(s: Session, sid: str, token: int, owner: str) -> ApuracaoSolicitacao | None:
    return s.scalar(select(ApuracaoSolicitacao).where(
        ApuracaoSolicitacao.id == sid, ApuracaoSolicitacao.fencing_token == token,
        ApuracaoSolicitacao.lease_owner == owner).with_for_update())


def _soltar(sol: ApuracaoSolicitacao) -> None:
    sol.lease_owner, sol.lease_expires_at = None, None


def _finalizar(s: Session, sol: ApuracaoSolicitacao, status: str, now: datetime, codigo: str | None = None,
               mensagem: str | None = None) -> None:
    sol.status, sol.finished_at, sol.chave_ativa = status, now, None
    if codigo is not None:
        sol.codigo, sol.mensagem = codigo[:60], (mensagem or "")[:500] or None
    _soltar(sol)
    audit(s, now, "apuracao.consulta_" + status.lower(), company_id=sol.company_id, actor_type="system",
          actor_id="fiscal-worker", target_type="apuracao_solicitacao", target_id=sol.id,
          details={"api": sol.api, "ambiente": sol.ambiente, "codigo": sol.codigo, "tiquete": sol.tiquete})


def _dono(sol: ApuracaoSolicitacao) -> dict:
    return {"company_id": sol.company_id, "orgao": "CBS", "ambiente": sol.ambiente, "cnpj_raiz": sol.cnpj_raiz}


def _http_orgao(e: ApuracaoErro) -> int | None:
    """Status HTTP do ÓRGÃO (campo http_NNN que o conector repassa). O e.status é o do CONECTOR (424/429/502/503...),
    nunca o da Receita: decisões sobre a resposta do órgão usam este valor."""
    for d in e.detalhes:
        campo = str(d.get("field") or "") if isinstance(d, dict) else ""
        if campo.startswith("http_") and campo[5:].isdigit():
            return int(campo[5:])
    return None


def _prefixo_http(e: ApuracaoErro) -> str:
    """"[HTTP 401] " para distinguir recusa de autenticação/autorização (401/403) de limite ou falha. Vazio quando o
    órgão não respondeu."""
    st = _http_orgao(e)
    return f"[HTTP {st}] " if st is not None else ""


def _codigo_orgao(e: ApuracaoErro) -> str:
    return str(next((d.get("code") for d in e.detalhes if isinstance(d, dict) and d.get("code")), e.codigo))[:60]


# Situação do tíquete: só estas respostas do órgão encerram o acompanhamento (tíquete inválido/inexistente). As demais
# (401/403 depois da renovação do token, 429, 5xx, respostas de gateway sem corpo) seguem conferindo o MESMO tíquete
# até o prazo documentado: conferir não gasta cota nem reenvia a solicitação.
HTTP_ENCERRA_SITUACAO = (400, 404)


def _aguardando(e: ApuracaoErro, quando: datetime, oque: str) -> str:
    texto = _msg_erro(e) or e.codigo
    return (f"{_prefixo_http(e)}{_codigo_orgao(e)}: {texto} Nova tentativa ({oque} do mesmo tíquete, sem nova "
            f"solicitação) às {quando.astimezone(SP).strftime('%d/%m %H:%M')}.")[:500]


def conexao(s: Session, company_id: str, ambiente: str, credencial_desde: datetime | None) -> dict:
    """Estados 4 e 5 da conexão CBS, SÓ pelo que o órgão respondeu a consultas reais da credencial atual:
    - consulta autorizada: o órgão aceitou um pedido (devolveu tíquete) ou recusou com 401/403 (sem tíquete);
    - sincronização concluída: arquivo baixado e gravado (CONCLUIDA).
    Antes da primeira consulta, nada é presumido (SEM_CONSULTA / SEM_SINCRONIZACAO)."""
    if credencial_desde is None:
        return {"credencial_desde": None,
                "consulta": {"situacao": "SEM_CREDENCIAL", "em": None, "api": None, "codigo": None, "mensagem": None},
                "sincronizacao": {"situacao": "SEM_CREDENCIAL", "em": None, "api": None}}
    base = select(ApuracaoSolicitacao).where(ApuracaoSolicitacao.company_id == company_id,
                                             ApuracaoSolicitacao.ambiente == ambiente,
                                             ApuracaoSolicitacao.created_at >= credencial_desde)
    consulta = {"situacao": "SEM_CONSULTA", "em": None, "api": None, "codigo": None, "mensagem": None}
    for sol in s.scalars(base.where(ApuracaoSolicitacao.status.in_(("AGUARDANDO", "BAIXANDO", "CONCLUIDA", "ERRO",
                                                                    "EXPIRADA")))
                         .order_by(ApuracaoSolicitacao.created_at.desc()).limit(20)):
        if sol.tiquete:
            consulta = {"situacao": "AUTORIZADA", "em": sol.solicitado_em, "api": sol.api, "codigo": None,
                        "mensagem": None}
            break
        if sol.status == "ERRO" and (sol.mensagem or "").startswith(("[HTTP 401]", "[HTTP 403]")):
            consulta = {"situacao": "RECUSADA", "em": sol.finished_at, "api": sol.api, "codigo": sol.codigo,
                        "mensagem": sol.mensagem}
            break
    ultima = s.scalar(base.where(ApuracaoSolicitacao.status == "CONCLUIDA")
                      .order_by(ApuracaoSolicitacao.finished_at.desc()).limit(1))
    sinc = ({"situacao": "CONCLUIDA", "em": ultima.finished_at, "api": ultima.api} if ultima is not None
            else {"situacao": "SEM_SINCRONIZACAO", "em": None, "api": None})
    return {"credencial_desde": credencial_desde, "consulta": consulta, "sincronizacao": sinc}


def _msg_erro(e: ApuracaoErro) -> str:
    partes = [e.mensagem] + [str(d.get("message")) for d in e.detalhes if isinstance(d, dict) and d.get("message")]
    return " ".join(p for p in partes if p)[:500]


class _Alvo:
    def __init__(self, envelope: str | None, bloqueios: list[str], indisponivel: bool = False) -> None:
        self.envelope, self.bloqueios, self.indisponivel = envelope, bloqueios, indisponivel


def _alvo(core: CoreClient, sol: ApuracaoSolicitacao) -> _Alvo:
    try:
        for a in core.apuracao_alvos(sol.company_id):
            if a["ambiente"] == sol.ambiente and a["orgao"] == "CBS" and a["cnpj_raiz"] == sol.cnpj_raiz:
                return _Alvo(a.get("credencial_envelope"), [])
        cfg = core.apuracao(sol.company_id)
    except UpstreamError:
        return _Alvo(None, [], indisponivel=True)
    if cfg is None:
        return _Alvo(None, ["EMPRESA_INEXISTENTE"])
    if cfg.get("cnpj_raiz") != sol.cnpj_raiz:
        return _Alvo(None, ["RAIZ_DIVERGENTE"])
    mod = next((m for m in cfg.get("modulos", []) if m["orgao"] == "CBS" and m["ambiente"] == sol.ambiente), None)
    return _Alvo(None, (mod or {}).get("bloqueios") or ["MODULO_INEXISTENTE"])


def processar(sessions: sessionmaker, clock: Clock, owner: str, sid: str, token: int, conector: ApuracaoClient | None,
              core: CoreClient, lease_seconds: int, apos_download=None) -> str:  # noqa: ANN001
    """Executa o próximo passo da solicitação. Devolve o status final do passo (ou LOST_LEASE)."""
    with sessions() as s:
        sol = s.get(ApuracaoSolicitacao, sid)
        etapa = sol.status
    if etapa == "AGENDADA":
        r = _enviar(sessions, clock, owner, sid, token, conector, core)
        if r != "AGUARDANDO":
            return r
        etapa = "AGUARDANDO"
    if etapa == "AGUARDANDO":
        r = _verificar(sessions, clock, owner, sid, token, conector, core)
        if r != "BAIXANDO":
            return r
    return _baixar(sessions, clock, owner, sid, token, conector, core, apos_download)


def _reagendar(sessions: sessionmaker, sid: str, token: int, owner: str, quando: datetime, **campos) -> str:  # noqa: ANN003
    with sessions() as s, s.begin():
        sol = _travar(s, sid, token, owner)
        if sol is None:
            return "LOST_LEASE"
        for k, v in campos.items():
            setattr(sol, k, v)
        sol.proxima_em = quando
        _soltar(sol)
        return sol.status


def _final(sessions: sessionmaker, clock: Clock, sid: str, token: int, owner: str, status: str, codigo: str,
           mensagem: str, liberar_cota: bool = False, **campos) -> str:  # noqa: ANN003
    with sessions() as s, s.begin():
        sol = _travar(s, sid, token, owner)
        if sol is None:
            return "LOST_LEASE"
        for k, v in campos.items():
            setattr(sol, k, v)
        if liberar_cota and sol.cota_slot is not None:
            s.execute(delete(ApuracaoCota).where(ApuracaoCota.solicitacao_id == sol.id))
            sol.cota_dia, sol.cota_slot = None, None
        _finalizar(s, sol, status, clock.now(), codigo, mensagem)
        return status


def _enviar(sessions, clock, owner, sid, token, conector, core) -> str:  # noqa: ANN001
    now = clock.now()
    if conector is None:
        return _final(sessions, clock, sid, token, owner, "NAO_ENVIADA", "CONECTOR_NAO_CONFIGURADO",
                      "Conector da apuração não configurado no worker: nada foi enviado.")
    with sessions() as s:
        sol = s.get(ApuracaoSolicitacao, sid)
        alvo = _alvo(core, sol)
    if alvo.indisponivel:
        return _reagendar(sessions, sid, token, owner, now + timedelta(minutes=5))
    if alvo.envelope is None:
        return _final(sessions, clock, sid, token, owner, "NAO_ENVIADA", "CONFIGURACAO_BLOQUEIA",
                      "Configuração atual não permite consultar: " + ", ".join(alvo.bloqueios or ["sem credencial"]))
    # reserva de cota (slot único) - sem slot, nada é enviado
    with sessions() as s, s.begin():
        sol = _travar(s, sid, token, owner)
        if sol is None:
            return "LOST_LEASE"
        if sol.cota_slot is None:
            dia = dia_sp(now)
            for slot in range(1, COTA_POR_API_DIA + 1):
                try:
                    with s.begin_nested():
                        s.add(ApuracaoCota(cnpj_raiz=sol.cnpj_raiz, ambiente=sol.ambiente, api=sol.api, dia=dia,
                                           slot=slot, solicitacao_id=sol.id, created_at=now))
                    sol.cota_dia, sol.cota_slot = dia, slot
                    break
                except IntegrityError:
                    continue
            if sol.cota_slot is None:
                _finalizar(s, sol, "NAO_ENVIADA", now, "COTA_ESGOTADA",
                           f"As {COTA_POR_API_DIA} chamadas de hoje para {sol.api} já foram usadas: nada foi enviado.")
                return "NAO_ENVIADA"
        dono, api = _dono(sol), sol.api
    inicio = clock.now()
    try:
        r = conector.cbs_solicitar(dono, alvo.envelope, api)
    except ApuracaoErro as e:
        if e.enviado is False:
            if e.codigo == "CONECTOR_INDISPONIVEL":
                with sessions() as s:
                    tentativas = s.get(ApuracaoSolicitacao, sid).attempts
                if tentativas < MAX_TENTATIVAS_CONECTOR:
                    with sessions() as s, s.begin():
                        sol = _travar(s, sid, token, owner)
                        if sol is None:
                            return "LOST_LEASE"
                        s.execute(delete(ApuracaoCota).where(ApuracaoCota.solicitacao_id == sol.id))
                        sol.cota_dia, sol.cota_slot, sol.attempts = None, None, sol.attempts + 1
                        sol.proxima_em = clock.now() + timedelta(minutes=2 * (sol.attempts))
                        _soltar(sol)
                        return "AGENDADA"
            return _final(sessions, clock, sid, token, owner, "NAO_ENVIADA", e.codigo,
                          "Nada foi enviado ao órgão. " + _msg_erro(e), liberar_cota=True)
        if e.enviado is None:
            return _final(sessions, clock, sid, token, owner, "INCERTA", e.codigo,
                          "O pedido pode ter chegado ao órgão sem resposta: não será repetido automaticamente. "
                          "Lacuna possível na cobertura.", solicitado_em=inicio)
        codigo = next((d.get("code") for d in e.detalhes if isinstance(d, dict) and d.get("code")), e.codigo)
        return _final(sessions, clock, sid, token, owner, "ERRO", str(codigo), _prefixo_http(e) + _msg_erro(e),
                      solicitado_em=inicio)
    tea = int(r.get("tea_segundos") or 60)
    with sessions() as s, s.begin():
        sol = _travar(s, sid, token, owner)
        if sol is not None:
            sol.tiquete, sol.tea_segundos, sol.simulado = r["tiquete"], tea, bool(r.get("simulado"))
            sol.solicitado_em, sol.status = inicio, "AGUARDANDO"
            sol.proxima_em = clock.now() + timedelta(seconds=max(tea, 5))
            _soltar(sol)
            return "AGUARDANDO_TEA"
    # Lease perdido depois do POST: o órgão já recebeu. Registra o tíquete mesmo assim (sem ele, o tíquete se perderia
    # e o cursor do servidor andaria sem os dados chegarem), desde que ninguém tenha enviado outro pedido.
    with sessions() as s2, s2.begin():
        perdido = s2.get(ApuracaoSolicitacao, sid, with_for_update=True)
        if perdido.tiquete is None and perdido.status == "AGENDADA":
            perdido.tiquete, perdido.solicitado_em, perdido.status = r["tiquete"], inicio, "AGUARDANDO"
            perdido.tea_segundos, perdido.simulado = tea, bool(r.get("simulado"))
            perdido.proxima_em = clock.now() + timedelta(seconds=max(tea, 5))
    return "LOST_LEASE"


def _prazo(sol: ApuracaoSolicitacao) -> datetime:
    base = sol.solicitado_em or sol.created_at
    return base + timedelta(minutes=LIMITE_PROCESSAMENTO_MIN, hours=VALIDADE_ARQUIVO_HORAS)


def _verificar(sessions, clock, owner, sid, token, conector, core) -> str:  # noqa: ANN001
    now = clock.now()
    with sessions() as s:
        sol = s.get(ApuracaoSolicitacao, sid)
        prazo, dono, tiq, tea, v = _prazo(sol), _dono(sol), sol.tiquete, sol.tea_segundos or 60, sol.verificacoes
        alvo = _alvo(core, sol)
    if now > prazo:
        return _final(sessions, clock, sid, token, owner, "EXPIRADA", "SEM_CONCLUSAO",
                      "O órgão não concluiu o tíquete no prazo: lacuna na cobertura.")
    espera = now + timedelta(seconds=min(max(tea, 30) * 2 ** min(v, 6), 1800))
    if conector is None or alvo.envelope is None:
        return _reagendar(sessions, sid, token, owner, now + timedelta(minutes=15), verificacoes=v + 1,
                          mensagem="Configuração ou conector indisponível; o tíquete será conferido de novo.")
    try:
        r = conector.cbs_situacao(dono, alvo.envelope, tiq)
    except ApuracaoErro as e:
        if e.enviado is True and _http_orgao(e) in HTTP_ENCERRA_SITUACAO:
            return _final(sessions, clock, sid, token, owner, "ERRO", _codigo_orgao(e),
                          _prefixo_http(e) + _msg_erro(e))
        return _reagendar(sessions, sid, token, owner, espera, verificacoes=v + 1,
                          codigo=_codigo_orgao(e) if e.enviado is True else None,
                          mensagem=_aguardando(e, espera, "situação"))
    sit = r.get("situacao")
    if sit == "CONCLUIDA":
        with sessions() as s, s.begin():
            sol = _travar(s, sid, token, owner)
            if sol is None:
                return "LOST_LEASE"
            # sem resíduo de falha passageira (ex.: HTTP 500 numa verificação anterior do mesmo tíquete)
            sol.status, sol.concluido_em, sol.verificacoes, sol.codigo, sol.mensagem = "BAIXANDO", now, v + 1, None, None
        return "BAIXANDO"
    if sit in ("ERRO", "EXPIRADA"):
        return _final(sessions, clock, sid, token, owner, "ERRO" if sit == "ERRO" else "EXPIRADA",
                      str(r.get("codigo_erro") or sit), str(r.get("mensagem_erro") or "")[:500])
    return _reagendar(sessions, sid, token, owner, espera, verificacoes=v + 1, mensagem=None)


def _baixar(sessions, clock, owner, sid, token, conector, core, apos_download) -> str:  # noqa: ANN001
    now = clock.now()
    with sessions() as s:
        sol = s.get(ApuracaoSolicitacao, sid)
        dono, tiq, api, raiz = _dono(sol), sol.tiquete, sol.api, sol.cnpj_raiz
        limite = (sol.concluido_em or now) + timedelta(hours=VALIDADE_ARQUIVO_HORAS)
        v = sol.verificacoes
        alvo = _alvo(core, sol)
    if now > limite:
        return _final(sessions, clock, sid, token, owner, "EXPIRADA", "ARQUIVO_EXPIRADO",
                      "Arquivo não obtido em 48 h após o aviso de pronto: lacuna na cobertura.")
    espera = now + timedelta(seconds=min(60 * 2 ** min(v, 5), 1800))
    if conector is None or alvo.envelope is None:
        return _reagendar(sessions, sid, token, owner, now + timedelta(minutes=15), verificacoes=v + 1,
                          mensagem="Configuração ou conector indisponível; o download será tentado de novo.")
    try:
        dados, meta = conector.cbs_arquivo(dono, alvo.envelope, tiq)
    except ApuracaoErro as e:
        return _reagendar(sessions, sid, token, owner, espera, verificacoes=v + 1,
                          codigo=_codigo_orgao(e) if e.enviado is True else None,
                          mensagem=_aguardando(e, espera, "download"))
    if meta.get("sha256") and meta["sha256"] != hashlib.sha256(dados).hexdigest():
        return _reagendar(sessions, sid, token, owner, espera, verificacoes=v + 1,
                          mensagem="Arquivo recebido corrompido (sha256 divergente); será baixado de novo.")
    if apos_download is not None:
        apos_download(sid)
    with sessions() as s, s.begin():
        sol = _travar(s, sid, token, owner)
        if sol is None:  # lease perdido entre o download e a gravação: nada é gravado
            return "LOST_LEASE"
        arq = cbs.integrar(s, company_id=sol.company_id, ambiente=sol.ambiente, raiz=raiz, api=api, dados=dados,
                           now=clock.now(), solicitacao_id=sol.id, tiquete=tiq, simulado=bool(meta.get("simulado")))
        sol.arquivo_id = arq.id
        if arq.status == "REJEITADO":
            erro = (arq.erros or [{}])[0]
            _finalizar(s, sol, "ERRO", clock.now(), erro.get("code", "ARQUIVO_REJEITADO"),
                       "Arquivo guardado, mas rejeitado: " + str(erro.get("message", "")))
            return "ERRO"
        sol.codigo = sol.mensagem = None  # falhas passageiras do download não ficam numa consulta concluída
        _finalizar(s, sol, "CONCLUIDA", clock.now(), None, None)
        return "CONCLUIDA"


def agendar_automaticas(sessions: sessionmaker, core: CoreClient, clock: Clock) -> int:
    """Uma consulta por API por dia para os módulos com consulta automática ligada (a janela do órgão é de 8 dias)."""
    try:
        alvos = [a for a in core.apuracao_alvos() if a.get("consulta_automatica")]
    except UpstreamError:
        return 0
    criadas = 0
    now = clock.now()
    for a in alvos:
        for api in APIS_CBS:
            with sessions() as s:
                recente = s.scalar(select(ApuracaoSolicitacao.id).where(
                    ApuracaoSolicitacao.company_id == a["company_id"], ApuracaoSolicitacao.ambiente == a["ambiente"],
                    ApuracaoSolicitacao.api == api, ApuracaoSolicitacao.created_at >= now - timedelta(hours=20))
                    .limit(1))
                if recente is not None:
                    continue
                try:
                    criar(s, company_id=a["company_id"], ambiente=a["ambiente"], raiz=a["cnpj_raiz"], api=api,
                          origem="AUTOMATICA", user_id=None, now=now)
                    s.commit()
                    criadas += 1
                except DomainError:
                    s.rollback()
    return criadas
