"""Apuração assistida IBS/CBS ponta a ponta: core (permissões, módulos, cofre, vínculo à raiz), fiscal-api, worker e
conector com o GOVERNO SIMULADO da CBS. Dados fictícios; nenhuma chamada sai da máquina. Nada aqui valida o
comportamento real dos órgãos: só o que os contratos publicados descrevem."""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from conftest import MYSQL, SP, AuthHeaders, cnpj

K_CORE, K_WORKER = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2
CID, SEGREDO = "cliente-ficticio-01", "segredo-ficticio-nao-real-9f3a"
P = "/api/core/v1"
F = "/api/fiscal/v1"


@pytest.fixture
def clock():
    from ctrl_common.clock import FakeClock

    return FakeClock(datetime(2027, 1, 12, 10, 0, tzinfo=SP))


@pytest.fixture
def ap(stack):
    """Stack + conector da apuração (governo simulado) + duas empresas fictícias na MESMA raiz e uma de outra raiz."""
    from apuracao_conector.app import create_app
    from apuracao_conector.modulos.cbs.simulado import GovernoCbsSimulado
    from apuracao_conector.settings import ESCOPOS_CORE, ESCOPOS_WORKER, ConectorSettings
    from core_api.models import User
    from ctrl_fiscal.clients import ApuracaoClient

    gov = GovernoCbsSimulado(stack.clock, tea_segundos=60)
    conector_app = create_app(ConectorSettings(
        chaves_cofre={"k1": os.urandom(32)}, chave_atual="k1", app_env="test", simulado_habilitado=True,
        internal_clients={"core-api": (K_CORE, set(ESCOPOS_CORE)), "fiscal-worker": (K_WORKER, set(ESCOPOS_WORKER))}),
        clock=stack.clock, governo_cbs=gov)
    stack.core_app.state.ctx.apuracao_http = TestClient(conector_app)
    stack.core_settings.apuracao_key = K_CORE
    matriz, filial, outra = cnpj("334445550001"), cnpj("334445550002"), cnpj("667778880001")
    a = stack.add_company("Matriz Fictícia", matriz)
    f = stack.add_company("Filial Fictícia", filial)
    b = stack.add_company("Outra Fictícia", outra)
    raiz = matriz[:8]
    gov.registrar_credencial(CID, SEGREDO, {raiz})
    ua, uf, ub = stack.add_user("adm@ex.com"), stack.add_user("filial@ex.com"), stack.add_user("outra@ex.com")
    leitor, sa = stack.add_user("leitor@ex.com"), stack.add_user("super@ex.com")
    todas = ("view", "admin", "apuracao_config", "apuracao_view", "apuracao_export")
    stack.grant(ua, a, perms=todas)
    stack.grant(uf, f, perms=todas)
    stack.grant(ub, b, perms=todas)
    stack.grant(leitor, a, perms=("view", "apuracao_view"))
    with stack.core_sessions() as s:
        s.get(User, sa).is_super_admin = True
        s.commit()

    def worker(wid: str = "w1"):  # noqa: ANN202
        w = stack.worker(wid)
        w.apuracao = ApuracaoClient(TestClient(conector_app), K_WORKER)
        return w

    return {"stack": stack, "gov": gov, "a": a, "f": f, "b": b, "raiz": raiz, "cnpj": matriz,
            "ha": AuthHeaders(stack, "adm@ex.com"), "hf": AuthHeaders(stack, "filial@ex.com"),
            "hb": AuthHeaders(stack, "outra@ex.com"), "hl": AuthHeaders(stack, "leitor@ex.com"),
            "hs": AuthHeaders(stack, "super@ex.com"), "worker": worker, "ua": ua}


def _cfg(ap, h=None, company=None) -> dict:  # noqa: ANN001
    r = ap["stack"].core.get(f"{P}/companies/{company or ap['a']}/apuracao/config", headers=h or ap["ha"])
    assert r.status_code == 200, r.text
    return r.json()


def _mod(cfg: dict, orgao: str, amb: str) -> dict:
    return next(m for m in cfg["modulos"] if m["orgao"] == orgao and m["ambiente"] == amb)


def _habilitar(ap, orgao="CBS", amb="mock", company=None, h=None, terceiros="NAO_CONSOMEM", auto=False):  # noqa: ANN001, ANN202
    company, h = company or ap["a"], h or ap["ha"]
    v = _mod(_cfg(ap, h, company), orgao, amb)["version"]
    r = ap["stack"].core.put(f"{P}/companies/{company}/apuracao/modulos/{orgao}/{amb}", headers=h, json={
        "habilitado": True, "consulta_automatica": auto, "terceiros_consomem": terceiros, "version": v})
    assert r.status_code == 200, r.text
    return r.json()


def _vinculo(ap, amb="mock", company=None, h=None, aprovar=True):  # noqa: ANN001, ANN202
    company, h = company or ap["a"], h or ap["ha"]
    cfg = _cfg(ap, h, company)
    r = ap["stack"].core.post(f"{P}/companies/{company}/apuracao/vinculos", headers=h, json={
        "ambiente": amb, "confirmation": {"company_id": company, "cnpj": cfg["cnpj"], "cnpj_raiz": cfg["cnpj_raiz"]}})
    if not aprovar:
        return r
    assert r.status_code == 201, r.text
    v = r.json()
    r = ap["stack"].core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["hs"], json={
        "decisao": "APROVAR", "confirmation_cnpj_raiz": v["cnpj_raiz"], "confirmation_ambiente": amb})
    assert r.status_code == 200, r.text
    return r.json()


def _credencial(ap, amb="mock", cid=CID, segredo=SEGREDO):  # noqa: ANN001, ANN202
    r = ap["stack"].core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/{amb}/credencial", headers=ap["ha"],
                             json={"client_id": cid, "client_secret": segredo, "confirmation_cnpj_raiz": ap["raiz"]})
    assert r.status_code == 200, r.text
    return r.json()


def _ativar_real(ap, amb="production", ativar=True, h=None):  # noqa: ANN001, ANN202
    """Ativação EXPLÍCITA da conexão real no workspace A (admin + apuracao_config, confirmação da raiz e do ambiente)."""
    v = _mod(_cfg(ap), "CBS", amb)["version"]
    corpo = {"ativar": ativar, "version": v}
    if ativar:
        corpo.update(confirmation_cnpj_raiz=ap["raiz"], confirmation_ambiente=amb)
    return ap["stack"].core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/{amb}/conexao-real",
                                headers=h or ap["ha"], json=corpo)


def _pronto(ap, amb="mock"):  # noqa: ANN001, ANN202
    _habilitar(ap, amb=amb)
    _vinculo(ap, amb)
    return _credencial(ap, amb)


def _deb(chave: str, atualizacao: str, apurado, saldo, **extra) -> dict:  # noqa: ANN001
    return {"origem": extra.pop("origem", 0), "documento": extra.pop("documento", 91), "chave": chave,
            "emissao": "2027-01-05T10:00:00Z", "registro": "2027-01-06T10:00:00Z", "atualizacao": atualizacao,
            "cbs": {"apurado": apurado, "saldoDevedor": saldo, **extra}}


def _consultar(ap, api="debitos", amb="mock", key=None):  # noqa: ANN001, ANN202
    return ap["stack"].fiscal.post(f"{F}/companies/{ap['a']}/apuracao/cbs/consultas",
                                   headers={**ap["ha"], "Idempotency-Key": key or uuid.uuid4().hex},
                                   json={"api": api, "ambiente": amb})


def _rodar(ap, w=None, vezes=6):  # noqa: ANN001, ANN202
    w = w or ap["worker"]()
    for _ in range(vezes):
        w.run_apuracao()
        ap["stack"].clock.advance(seconds=61)
    return w


def _estado(ap, amb="mock", h=None):  # noqa: ANN001, ANN202
    r = ap["stack"].fiscal.get(f"{F}/companies/{ap['a']}/apuracao/estado", params={"ambiente": amb},
                               headers=h or ap["ha"])
    assert r.status_code == 200, r.text
    return r.json()


# ===================================================================================== core: permissões e módulos
def test_permissoes_novas_no_catalogo_e_nao_concedidas_por_padrao(ap):
    st = ap["stack"]
    r = st.core.get(f"{P}/admin/permissions", headers=ap["hs"])
    if r.status_code == 200:
        ids = [p["id"] for p in r.json()["permissions"]]
        assert {"apuracao_config", "apuracao_view", "apuracao_export", "apuracao_guia"} <= set(ids)
    from core_api.routes_admin import PERMISSOES_PADRAO

    assert not [p for p in PERMISSOES_PADRAO if p.startswith("apuracao")]
    # quem só tem "view" não vê a configuração nem o painel da apuração
    u = st.add_user("so-view@ex.com")
    st.grant(u, ap["a"], perms=("view",))
    h = AuthHeaders(st, "so-view@ex.com")
    assert st.core.get(f"{P}/companies/{ap['a']}/apuracao/config", headers=h).status_code == 403
    assert st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/estado", headers=h).status_code == 403


def test_tudo_nasce_desligado_com_motivos(ap):
    cfg = _cfg(ap)
    assert all(not m["habilitado"] and not m["consulta_automatica"] for m in cfg["modulos"])
    cbs = _mod(cfg, "CBS", "restricted")
    codes = {b["code"] for b in cbs["bloqueios"]}
    assert {"MODULO_DESABILITADO", "VINCULO_RAIZ_AUSENTE", "CREDENCIAL_AUSENTE", "TERCEIROS_NAO_INFORMADO",
            "CONTRATO_NAO_CONFIRMADO"} <= codes
    assert not cbs["pronto_para_consultar"]
    assert {f["funcao"] for f in cfg["funcoes_desabilitadas"]} >= {"CBS_PRODUCAO_RESTRITA", "IBS_API", "GUIAS"}
    assert "CONEXAO_REAL_DESATIVADA" in codes  # conexão real nasce desativada em todo workspace


def test_modulo_versao_e_leitor_sem_config(ap):
    st = ap["stack"]
    r = st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock", headers=ap["hl"],
                    json={"habilitado": True, "version": 0})
    assert r.status_code == 403
    _habilitar(ap)
    r = st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock", headers=ap["ha"],
                    json={"habilitado": False, "version": 0})
    assert r.status_code == 409 and r.json()["code"] == "VERSION_CONFLICT"
    r = st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/IBS/mock", headers=ap["ha"],
                    json={"habilitado": True, "consulta_automatica": True, "version": 0})
    assert r.status_code == 422 and r.json()["code"] == "IBS_API_INDISPONIVEL"


# ===================================================================================== core: cofre
def test_credencial_so_gravacao_nunca_devolvida_nem_auditada(ap, caplog):
    from core_api.models import ApuracaoModulo, AuditEvent

    st = ap["stack"]
    _habilitar(ap)
    r = st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial", headers=ap["ha"],
                    json={"client_id": CID, "client_secret": SEGREDO, "confirmation_cnpj_raiz": "00000000"})
    assert r.status_code == 409
    out = _credencial(ap)
    texto = json.dumps(out) + json.dumps(_cfg(ap)) + json.dumps(_cfg(ap, ap["hl"]))
    assert SEGREDO not in texto and CID not in texto and "envelope" not in texto.replace("credencial_envelope", "")
    cred = _mod(out, "CBS", "mock")["credencial"]
    assert cred["presente"] and cred["impressao"] and cred["kid"] == "k1"
    with st.core_sessions() as s:
        m = s.query(ApuracaoModulo).filter_by(company_id=ap["a"], orgao="CBS", ambiente="mock").one()
        assert SEGREDO not in m.credencial_envelope and CID not in m.credencial_envelope
        aud = json.dumps([e.details for e in s.query(AuditEvent).all()], default=str)
    assert SEGREDO not in aud and CID not in aud and SEGREDO not in caplog.text
    # remoção
    r = st.core.delete(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial", headers=ap["ha"])
    assert r.status_code == 200 and not _mod(r.json(), "CBS", "mock")["credencial"]["presente"]


def test_credencial_sem_conector_configurado(ap):
    st = ap["stack"]
    st.core_app.state.ctx.apuracao_http = None
    r = st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial", headers=ap["ha"],
                    json={"client_id": CID, "client_secret": SEGREDO, "confirmation_cnpj_raiz": ap["raiz"]})
    assert r.status_code == 503 and r.json()["code"] == "APURACAO_CONECTOR_NAO_CONFIGURADO"
    assert SEGREDO not in r.text
    assert {b["code"] for b in _mod(_cfg(ap), "CBS", "mock")["bloqueios"]} >= {"CONECTOR_NAO_CONFIGURADO"}


# ===================================================================================== core: vínculo à raiz
def test_vinculo_pendente_ate_super_admin_e_um_workspace_por_raiz(ap):
    st = ap["stack"]
    r = _vinculo(ap, aprovar=False)
    assert r.status_code == 201 and r.json()["status"] == "PENDENTE"
    v = r.json()
    assert "VINCULO_RAIZ_PENDENTE" in {b["code"] for b in _mod(_cfg(ap), "CBS", "mock")["bloqueios"]}
    # filial da mesma raiz não consegue vínculo enquanto o da matriz está vigente (sem troca automática)
    r2 = _vinculo(ap, company=ap["f"], h=ap["hf"], aprovar=False)
    assert r2.status_code == 409 and r2.json()["code"] == "VINCULO_RAIZ_EM_USO"
    # o mesmo workspace não pede dois
    assert _vinculo(ap, aprovar=False).json()["code"] == "VINCULO_JA_EXISTE"
    # admin do workspace não decide; confirmação errada não muda nada
    d = {"decisao": "APROVAR", "confirmation_cnpj_raiz": v["cnpj_raiz"], "confirmation_ambiente": "mock"}
    assert st.core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["ha"], json=d).status_code == 403
    r = st.core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["hs"],
                     json={**d, "confirmation_ambiente": "production"})
    assert r.status_code == 409
    lista = st.core.get(f"{P}/admin/apuracao/vinculos", headers=ap["hs"]).json()
    assert [x["id"] for x in lista] == [v["id"]]
    r = st.core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["hs"], json=d)
    assert r.status_code == 200 and r.json()["status"] == "ATIVO"
    # revogar exige motivo; depois a filial pode pedir
    r = st.core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["hs"],
                     json={**d, "decisao": "REVOGAR"})
    assert r.status_code == 422
    r = st.core.post(f"{P}/admin/apuracao/vinculos/{v['id']}/decisao", headers=ap["hs"],
                     json={**d, "decisao": "REVOGAR", "motivo": "troca para a filial (teste)"})
    assert r.json()["status"] == "REVOGADO"
    assert _vinculo(ap, company=ap["f"], h=ap["hf"], aprovar=False).status_code == 201


def test_vinculo_exige_admin_e_confirmacao(ap):
    st = ap["stack"]
    u = st.add_user("cfg-sem-admin@ex.com")
    st.grant(u, ap["a"], perms=("apuracao_config",))
    h = AuthHeaders(st, "cfg-sem-admin@ex.com")
    cfg = _cfg(ap)
    conf = {"company_id": ap["a"], "cnpj": cfg["cnpj"], "cnpj_raiz": cfg["cnpj_raiz"]}
    r = st.core.post(f"{P}/companies/{ap['a']}/apuracao/vinculos", headers=h, json={"ambiente": "mock",
                                                                                   "confirmation": conf})
    assert r.status_code == 403
    r = st.core.post(f"{P}/companies/{ap['a']}/apuracao/vinculos", headers=ap["ha"], json={
        "ambiente": "mock", "confirmation": {**conf, "cnpj_raiz": "99999999"}})
    assert r.status_code == 409 and r.json()["code"] == "VINCULO_CONFIRMATION_MISMATCH"


def test_alvos_internos_so_com_tudo_pronto(ap):
    st = ap["stack"]
    from conftest import KEYS
    from ctrl_common.service_auth import service_headers

    hw = service_headers("fiscal-worker", KEYS["worker_core"])
    hf = service_headers("fiscal-api", KEYS["fiscal_api_core"])
    assert st.core.get("/internal/v1/apuracao/alvos", headers=hf).status_code == 403  # fiscal-api não lê envelope
    _habilitar(ap)
    _credencial(ap)
    assert st.core.get("/internal/v1/apuracao/alvos", headers=hw).json()["alvos"] == []  # falta o vínculo
    _vinculo(ap)
    alvos = st.core.get("/internal/v1/apuracao/alvos", headers=hw).json()["alvos"]
    assert len(alvos) == 1 and alvos[0]["ambiente"] == "mock" and alvos[0]["credencial_envelope"]
    cfg = st.core.get(f"/internal/v1/companies/{ap['a']}/apuracao", headers=hf).json()
    assert "credencial_envelope" not in json.dumps(cfg)


# ===================================================================================== CBS ponta a ponta (simulado)
def test_consulta_cbs_simulada_ponta_a_ponta(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    raiz = ap["raiz"]
    gov.incluir(raiz, "debitos", "12/2026", _deb("K-A", "2027-01-08T10:00:00Z", 70, 40, excedente=10, extinto=30))
    gov.incluir(raiz, "debitos", "12/2026", _deb("K-B", "2027-01-09T10:00:00Z", 5, 5, origem=0, documento=55))
    r = _consultar(ap)
    assert r.status_code == 202, r.text
    assert _consultar(ap).json()["code"] == "CONSULTA_EM_ANDAMENTO"
    _rodar(ap)
    e = _estado(ap)
    sol = e["ultimas_solicitacoes"][0]
    assert sol["status"] == "CONCLUIDA" and sol["simulado"] is True and sol["tiquete"]
    assert e["cota"]["usadas"]["debitos"] == 1
    reg = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/cbs/registros",
                        params={"api": "debitos", "ambiente": "mock", "pa": "2026-12"}, headers=ap["ha"]).json()
    assert reg["total"] == 2
    a = next(x for x in reg["items"] if x["chave"] == "K-A")
    assert a["valores"]["apurado"] == "70.00" and a["valores"]["suspenso"] == "0.00"
    assert "cbs.suspenso" in a["zeros_por_regra"] and "cbs.excedente" not in a["zeros_por_regra"]
    assert reg["totais"]["valores"]["apurado"] == "75.00" and reg["totais"]["valores"]["saldo"] == "45.00"
    # créditos não consultados: sem linha e sem zero inventado
    cr = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/cbs/registros",
                       params={"api": "creditos", "ambiente": "mock"}, headers=ap["ha"]).json()
    assert cr["total"] == 0 and cr["totais"]["valores"]["apurado"] is None
    assert e["cobertura"]["apis"]["creditos"]["estado"] == "NAO_CONSULTADA"
    assert e["cobertura"]["apis"]["debitos"]["estado"] == "COM_REGISTROS"
    arqs = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/arquivos", params={"ambiente": "mock"},
                         headers=ap["ha"]).json()["items"]
    assert len(arqs) == 1 and len(arqs[0]["sha256"]) == 64 and arqs[0]["simulado"]
    # leitor (apuracao_view) vê; não pede consulta
    assert _estado(ap, h=ap["hl"])["pode_consultar"] is False
    r = st.fiscal.post(f"{F}/companies/{ap['a']}/apuracao/cbs/consultas",
                       headers={**ap["hl"], "Idempotency-Key": "x1"}, json={"api": "creditos", "ambiente": "mock"})
    assert r.status_code == 403
    # isolamento: outra raiz/workspace não vê nada
    assert st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/estado", headers=ap["hb"]).status_code == 403
    r = st.fiscal.get(f"{F}/companies/{ap['b']}/apuracao/cbs/registros", params={"api": "debitos", "ambiente": "mock"},
                      headers=ap["hb"])
    assert r.status_code == 200 and r.json()["total"] == 0


def test_identidade_ambigua_conflito_versoes_e_reprocessamento(ap):
    from ctrl_fiscal.domain.apuracao import cbs
    from ctrl_fiscal.models import ApuracaoCbsRegistro

    st = ap["stack"]
    now = st.clock.now()
    raiz = ap["raiz"]

    def arquivo(*regs, tiq="t1"):  # noqa: ANN002, ANN202
        return json.dumps({"tiqueteSolicitacao": tiq, "ni": raiz, "niConsumidor": "90909090000120",
                           "geradoEm": "2027-01-12T10:00:00Z",
                           "apuracao": [{"pa": "12/2026", "debitos": list(regs)}]}).encode()

    with st.fiscal_sessions() as s:
        a1 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now, dados=arquivo(
            _deb("X", "2027-01-08T10:00:00Z", 10, 10), _deb("D", "2027-01-08T10:00:00Z", 1, 1),
            _deb("D", "2027-01-08T11:00:00Z", 2, 2)))
        assert a1.resumo["novo"] == 1 and a1.resumo["ambiguo"] == 2
        # o mesmo conteúdo de novo: o mesmo arquivo, nada duplica
        assert cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                            dados=arquivo(_deb("X", "2027-01-08T10:00:00Z", 10, 10), _deb("D", "2027-01-08T10:00:00Z",
                                                                                         1, 1),
                                          _deb("D", "2027-01-08T11:00:00Z", 2, 2))).id == a1.id
        # mesma atualizacao, valor igual escrito diferente (10 x 10.00): IGUAL
        a2 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                          dados=arquivo(json.loads('{"origem":0,"documento":91,"chave":"X","emissao":'
                                                   '"2027-01-05T10:00:00Z","registro":"2027-01-06T10:00:00Z",'
                                                   '"atualizacao":"2027-01-08T10:00:00Z","cbs":{"apurado":10.00,'
                                                   '"saldoDevedor":10.0,"extinto":0}}'), tiq="t2"))
        assert a2.resumo["igual"] == 0 and a2.resumo["conflito"] == 1  # "extinto":0 explícito ≠ omitido (marca)
        a3 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                          dados=arquivo(_deb("X", "2027-01-08T10:00:00Z", 10, 10), tiq="t3"))
        assert a3.resumo["igual"] == 1
        x = s.query(ApuracaoCbsRegistro).filter_by(chave="X").one()
        assert x.situacao == "CONFLITO"
        t = cbs.totais(s, ap["a"], "mock", "debitos", "2026-12")
        assert t["registros_somados"] == 0 and t["fora_dos_totais"] == {"CONFLITO": 1, "AMBIGUO": 1}
        # versão mais nova resolve; mais antiga só vai para o histórico
        a4 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now, dados=arquivo(
            _deb("X", "2027-01-09T10:00:00Z", 12, 12), _deb("D", "2027-01-09T10:00:00Z", 3, 3), tiq="t4"))
        assert a4.resumo["atualizou"] == 2
        a5 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                          dados=arquivo(_deb("X", "2027-01-07T10:00:00Z", 99, 99), tiq="t5"))
        assert a5.resumo["historico"] == 1
        t = cbs.totais(s, ap["a"], "mock", "debitos", "2026-12")
        assert t["valores"]["apurado"] == "15.00" and t["fora_dos_totais"] == {}
        # arquivo de outra raiz: guardado e rejeitado, nada tratado
        outro = json.dumps({"tiqueteSolicitacao": "t6", "ni": "99999999", "niConsumidor": "1", "geradoEm": "x",
                            "apuracao": [{"pa": "12/2026", "debitos": [_deb("Z", "2027-01-09T10:00:00Z", 1, 1)]}]})
        a6 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                          dados=outro.encode())
        assert a6.status == "REJEITADO" and a6.erros[0]["code"] == "NI_DIVERGENTE"
        # registro sem campo obrigatório: observação INVALIDO, fora de tudo
        a7 = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now, dados=arquivo(
            {"origem": 0, "documento": 91, "chave": "Y", "emissao": "2027-01-05T10:00:00Z",
             "registro": "2027-01-06T10:00:00Z", "atualizacao": "2027-01-09T10:00:00Z", "cbs": {"apurado": 1}},
            tiq="t7"))
        assert a7.resumo["invalidos"] == 1 and "saldoDevedor" in a7.erros[0]["message"]
        s.commit()


def test_creditos_zero_por_regra_e_grupo_obrigatorio(ap):
    from ctrl_fiscal.domain.apuracao import cbs

    st = ap["stack"]
    reg = {"origem": 0, "documento": 91, "chave": "C1", "emissao": "2027-01-05T10:00:00Z",
           "registro": "2027-01-06T10:00:00Z", "atualizacao": "2027-01-08T10:00:00Z",
           "cbs": {"apurado": 9, "apropriacao": {"apropriado": 9, "utilizacao": {"naoUtilizado": {"saldoCredor": 9}}}}}
    dados = json.dumps({"tiqueteSolicitacao": "c", "ni": ap["raiz"], "niConsumidor": "1", "geradoEm": "x",
                        "apuracao": [{"pa": "12/2026", "creditos": [reg]}]}).encode()
    with st.fiscal_sessions() as s:
        arq = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=ap["raiz"], api="creditos", dados=dados,
                           now=st.clock.now())
        t = cbs.totais(s, ap["a"], "mock", "creditos")
        assert arq.resumo["novo"] == 1 and t["valores"]["saldo"] == "9.00" and t["valores"]["utilizado"] == "0.00"
        assert t["registros_com_zero_por_regra"] == 1
        s.commit()


def test_cota_quatro_por_dia_e_slot_unico(ap):
    st = ap["stack"]
    _pronto(ap)
    for _ in range(4):
        assert _consultar(ap).status_code == 202
        _rodar(ap, vezes=3)
    r = _consultar(ap)
    assert r.status_code == 409 and r.json()["code"] == "COTA_ESGOTADA"
    assert ap["gov"].chamadas["solicitar"] == 4
    # créditos têm a sua própria cota
    assert _consultar(ap, "creditos").status_code == 202
    # no dia seguinte (Brasília) volta a cota
    st.clock.advance(days=1)
    assert _consultar(ap).status_code == 202


def test_cota_concorrente_nunca_passa_de_quatro(ap):
    """Reserva de slot com dois workers e cota já quase cheia: o índice único decide (nada passa do limite)."""
    from ctrl_fiscal.domain.apuracao import consultas
    from ctrl_fiscal.models import ApuracaoCota

    st = ap["stack"]
    _pronto(ap)
    with st.fiscal_sessions() as s:
        dia = consultas.dia_sp(st.clock.now())
        for slot in (1, 2, 3):
            s.add(ApuracaoCota(cnpj_raiz=ap["raiz"], ambiente="mock", api="debitos", dia=dia, slot=slot,
                               solicitacao_id=str(uuid.uuid4()), created_at=st.clock.now()))
        s.commit()
    assert _consultar(ap).status_code == 202
    _rodar(ap, ap["worker"]("w1"), vezes=1)
    with st.fiscal_sessions() as s:
        assert s.query(ApuracaoCota).count() == 4
    assert ap["gov"].chamadas["solicitar"] == 1
    # a 5ª passa pela API (o pré-cheque vê 4/4 e recusa) e, mesmo se a solicitação já existisse, o worker não acharia
    # slot: NAO_ENVIADA sem chamar o órgão
    assert _consultar(ap).json()["code"] == "COTA_ESGOTADA"
    with st.fiscal_sessions() as s:
        for velha in s.query(consultas.ApuracaoSolicitacao):
            velha.status, velha.chave_ativa = "CONCLUIDA", None  # a 1ª já encerrada; a cota do dia continua gasta
        s.flush()
        sol = consultas.ApuracaoSolicitacao(company_id=ap["a"], ambiente="mock", cnpj_raiz=ap["raiz"], orgao="CBS",
                                            api="debitos", origem="MANUAL", status="AGENDADA",
                                            chave_ativa=consultas.chave_ativa(ap["a"], "mock", "debitos"),
                                            proxima_em=st.clock.now(), verificacoes=0, fencing_token=0, attempts=0,
                                            created_at=st.clock.now())
        s.add(sol)
        s.commit()
    _rodar(ap, ap["worker"]("w2"), vezes=1)
    assert _estado(ap)["ultimas_solicitacoes"][0]["codigo"] == "COTA_ESGOTADA"
    assert ap["gov"].chamadas["solicitar"] == 1


def test_ambiente_real_bloqueado_nada_enviado_cota_devolvida(ap):
    st = ap["stack"]
    _habilitar(ap, amb="restricted")
    _vinculo(ap, "restricted")
    _credencial(ap, "restricted")
    cfg = _mod(_cfg(ap), "CBS", "restricted")
    assert {b["code"] for b in cfg["bloqueios"]} == {"CONEXAO_REAL_DESATIVADA", "CONTRATO_NAO_CONFIRMADO"}
    r = _consultar(ap, amb="restricted")  # workspace sem conexão real: nem agenda
    assert r.status_code == 409 and "CONEXAO_REAL_DESATIVADA" in r.text
    assert _ativar_real(ap, "restricted").status_code == 200
    cfg = _mod(_cfg(ap), "CBS", "restricted")
    assert not cfg["pronto_para_consultar"]
    assert {b["code"] for b in cfg["bloqueios"]} == {"CONTRATO_NAO_CONFIRMADO"}
    # a fiscal-api só confere o workspace; o conector bloqueia na hora do envio (produção restrita sem endereço)
    assert _consultar(ap, amb="restricted").status_code == 202
    _rodar(ap, vezes=1)
    e = _estado(ap, "restricted")
    sol = e["ultimas_solicitacoes"][0]
    assert sol["status"] == "NAO_ENVIADA" and sol["codigo"] == "CONECTOR_BLOQUEADO"
    assert "produção restrita" in sol["mensagem"].lower()
    assert e["cota"]["usadas"]["debitos"] == 0 and ap["gov"].chamadas["solicitar"] == 0


def test_post_incerto_vira_lacuna_e_nao_repete(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    gov.timeout_no_proximo_post()
    _consultar(ap)
    _rodar(ap, vezes=3)
    e = _estado(ap)
    assert e["ultimas_solicitacoes"][0]["status"] == "INCERTA"
    assert gov.chamadas["solicitar"] == 1
    assert e["cobertura"]["apis"]["debitos"]["estado"] == "COM_LACUNA"
    assert e["cobertura"]["apis"]["debitos"]["lacunas"][0]["motivo"] == "PEDIDO_INCERTO"
    assert e["cota"]["usadas"]["debitos"] == 1  # a cota foi consumida


def test_erros_do_orgao_401_429_500(ap):
    gov = ap["gov"]
    _pronto(ap)
    for status, codigo in ((401, "NAO_AUTORIZADO"), (429, "LIMITE_EXCEDIDO"), (500, "ERRO_INTERNO")):
        gov.falhar("solicitar", status, codigo)
        _consultar(ap)
        _rodar(ap, vezes=1)
        sol = _estado(ap)["ultimas_solicitacoes"][0]
        assert sol["status"] == "ERRO" and sol["codigo"] == codigo, sol


def test_arquivo_expira_em_48h_vira_lacuna(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K", "2027-01-11T10:00:00Z", 1, 1))
    _consultar(ap)
    w = ap["worker"]()
    w.run_apuracao()  # envia
    st.clock.advance(seconds=61)
    for _ in range(4):
        gov.falhar("arquivo", 503, "INDISPONIVEL")
    w.run_apuracao()  # situação CONCLUIDA -> download falha
    st.clock.advance(hours=49)
    w.run_apuracao()
    sol = _estado(ap)["ultimas_solicitacoes"][0]
    assert sol["status"] == "EXPIRADA" and sol["codigo"] == "ARQUIVO_EXPIRADO"
    assert _estado(ap)["cobertura"]["apis"]["debitos"]["lacunas"][0]["motivo"] == "ARQUIVO_NAO_OBTIDO"


def test_janela_de_8_dias_gera_lacuna(ap):
    st = ap["stack"]
    _pronto(ap)
    _consultar(ap)
    _rodar(ap, vezes=3)
    st.clock.advance(days=10)
    _consultar(ap)
    _rodar(ap, vezes=3)
    cob = _estado(ap)["cobertura"]["apis"]["debitos"]
    assert [l["motivo"] for l in cob["lacunas"]] == ["JANELA_8_DIAS"]
    assert cob["estado"] == "COM_LACUNA" and cob["carga_parcial"]


def test_lease_perdido_entre_download_e_gravacao_nao_grava(ap):
    from ctrl_fiscal.models import ApuracaoArquivo, ApuracaoSolicitacao

    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K", "2027-01-11T10:00:00Z", 1, 1))
    _consultar(ap)
    w1, w2 = ap["worker"]("w1"), ap["worker"]("w2")
    w1.run_apuracao()
    st.clock.advance(seconds=61)

    def perde(sid):  # noqa: ANN001, ANN202 - lease expira e outro worker assume antes da gravação
        st.clock.advance(seconds=st.worker_settings.lease_seconds + 1)
        w2.apos_download_apuracao = None
        assert w2.run_apuracao() == 1

    w1.apos_download_apuracao = perde
    w1.run_apuracao()
    with st.fiscal_sessions() as s:
        assert s.query(ApuracaoArquivo).count() == 1  # só o do w2
        sol = s.query(ApuracaoSolicitacao).one()
        assert sol.status == "CONCLUIDA" and sol.lease_owner is None


def test_desabilitar_modulo_vale_na_hora(ap):
    st = ap["stack"]
    _pronto(ap)
    _consultar(ap)
    v = _mod(_cfg(ap), "CBS", "mock")["version"]
    st.core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock", headers=ap["ha"],
                json={"habilitado": False, "terceiros_consomem": "NAO_CONSOMEM", "version": v})
    _rodar(ap, vezes=1)
    sol = _estado(ap)["ultimas_solicitacoes"][0]
    assert sol["status"] == "NAO_ENVIADA" and sol["codigo"] == "CONFIGURACAO_BLOQUEIA"
    assert "MODULO_DESABILITADO" in sol["mensagem"] and ap["gov"].chamadas["solicitar"] == 0


def test_consulta_automatica_uma_por_dia(ap):
    st = ap["stack"]
    _habilitar(ap, auto=True)
    _vinculo(ap)
    _credencial(ap)
    _rodar(ap, vezes=4)
    e = _estado(ap)
    assert {x["api"] for x in e["ultimas_solicitacoes"] if x["origem"] == "AUTOMATICA"} == {"debitos", "creditos"}
    antes = len(e["ultimas_solicitacoes"])
    _rodar(ap, vezes=3)
    assert len(_estado(ap)["ultimas_solicitacoes"]) == antes


# ===================================================================================== IBS por arquivo
def _ibs(raiz: str, linhas: list[dict], op_id: int = 36588366, forn: str | None = None, adq: str = "445556660001") -> bytes:
    return json.dumps({"header": {
        "nomearquivo": "ficticio_part1.json", "tiposolicitacao": "diferencial(delta)",
        "datageracao": "2027-01-17 12:30:00",
        "parametrosgeracao": {"datainicial": "2027-01-17 00:00:00", "datafinal": "2027-01-17 23:59:59",
                              "qtdoperacoes": 1},
        "operacoes": [{"ID": op_id, "CHAVE_ACESSO": "3527013344455500010000000000000000000000000001",
                       "DTH_EMISSAO": "2027-01-17 11:17:49.000 +00:00",
                       "DTH_AUTORIZACAO": "2027-01-17 12:24:25.000 +00:00",
                       "CNPJ_FORNECEDOR": forn or raiz, "CNPJ_ADQUIRENTE": adq[:8],
                       "extrato_cc": {"hash": "0" * 40, "lista": linhas}}]}}).encode()


def _lin(lid: int, **vals) -> dict:  # noqa: ANN003
    return {"ID": lid, "DTH_LANCTO": "2027-01-17 12:24:25.000 +00:00", "MOV": "LANÇAMENTO FICTÍCIO", **vals}


def _importar(ap, dados: bytes, nome="ibs.json", amb="mock", h=None):  # noqa: ANN001, ANN202
    return ap["stack"].fiscal.post(f"{F}/companies/{ap['a']}/apuracao/ibs/arquivos", headers=h or ap["ha"],
                                   data={"ambiente": amb}, files={"arquivo": (nome, dados, "application/json")})


def test_ibs_importacao_exige_modulo_e_vinculo(ap):
    r = _importar(ap, _ibs(ap["raiz"], [_lin(1, DEBITO_EM_ABERTO=5)]))
    assert r.status_code == 409 and r.json()["code"] == "APURACAO_BLOQUEADA"
    _habilitar(ap, "IBS")
    assert _importar(ap, _ibs(ap["raiz"], [_lin(1)])).status_code == 409  # vínculo ainda ausente


def test_ibs_importacao_conflito_zero_por_regra_e_isolamento(ap):
    st = ap["stack"]
    _habilitar(ap, "IBS")
    _vinculo(ap)
    raiz = ap["raiz"]
    r = _importar(ap, _ibs(raiz, [_lin(1, DEBITO_EM_ABERTO=5.5, CREDITO_UTILIZADO=0), _lin(2, DEBITO_EXTINTO=1)]))
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["novo"] and out["status"] == "PROCESSADO" and out["resumo"]["novo"] == 2
    assert any("hash" in p.lower() for p in out["pendencias_contrato"])
    again = _importar(ap, _ibs(raiz, [_lin(1, DEBITO_EM_ABERTO=5.5, CREDITO_UTILIZADO=0), _lin(2, DEBITO_EXTINTO=1)]))
    assert again.json()["novo"] is False and again.json()["id"] == out["id"]
    # fatia seguinte: linha 2 igual (ignorada), linha 3 nova; linha 1 com valor diferente = CONFLITO
    r = _importar(ap, _ibs(raiz, [_lin(1, DEBITO_EM_ABERTO=9), _lin(2, DEBITO_EXTINTO=1), _lin(3, DEBITO_EXTINTO=2)]),
                  nome="part2.json")
    assert r.json()["resumo"] == {**r.json()["resumo"], "novo": 1, "igual": 1, "conflito": 1}
    lan = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/ibs/lancamentos", params={"ambiente": "mock"},
                        headers=ap["ha"]).json()
    assert lan["total"] == 3
    t = lan["totais"]
    assert t["fora_dos_totais"] == {"CONFLITO": 1} and t["valores"]["debito_extinto"] == "3.00"
    assert t["valores"]["debito_em_aberto"] == "0.00"  # a linha em conflito saiu da soma
    l2 = next(x for x in lan["items"] if x["lancamento_id"] == 2)
    assert "DEBITO_EM_ABERTO" in l2["zeros_por_regra"] and l2["papel"] == "FORNECEDOR"
    # arquivo de outra raiz: guardado e rejeitado
    r = _importar(ap, _ibs("99999999", [_lin(7)], forn="99999999", adq="88888888"), nome="outra.json")
    assert r.status_code == 201 and r.json()["status"] == "REJEITADO"
    assert r.json()["erros"][0]["code"] == "NENHUMA_OPERACAO_DA_RAIZ"
    # qtdoperacoes divergente: rejeitado
    bad = json.loads(_ibs(raiz, [_lin(8)]))
    bad["header"]["parametrosgeracao"]["qtdoperacoes"] = 2
    r = _importar(ap, json.dumps(bad).encode(), nome="bad.json")
    assert r.json()["status"] == "REJEITADO" and r.json()["erros"][0]["code"] == "QTD_OPERACOES_DIVERGENTE"
    assert _importar(ap, b"<xml/>").status_code == 422
    # a filial (mesma raiz, outro workspace) não vê os lançamentos da matriz
    r = st.fiscal.get(f"{F}/companies/{ap['f']}/apuracao/ibs/lancamentos", params={"ambiente": "mock"},
                      headers=ap["hf"])
    assert r.status_code == 200 and r.json()["total"] == 0


# ===================================================================================== conciliação e exportação
def _nota(st, company: str, chave: str, vcbs: str | None, competencia="2026-12", direcao="ISSUED") -> None:  # noqa: ANN001
    from ctrl_fiscal.models import Document

    now = st.clock.now()
    with st.fiscal_sessions() as s:
        s.add(Document(company_id=company, environment="mock", direction=direcao,
                       company_role="PRESTADOR" if direcao == "ISSUED" else "TOMADOR", access_key=chave,
                       status="AUTHORIZED", source="IMPORT", competence=competencia,
                       issued_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
                       ibs_cbs_official={"valores": {"totCIBS/gCBS/vCBS": vcbs}} if vcbs else None,
                       created_at=now, updated_at=now))
        s.commit()


def test_conciliacao_pela_chave(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    raiz = ap["raiz"]
    for chave, ap_ in (("CASA", 9), ("DIVERGE", 10), ("SO-OFICIAL", 3)):
        gov.incluir(raiz, "debitos", "12/2026", _deb(chave, "2027-01-11T10:00:00Z", ap_, ap_))
    gov.incluir(raiz, "debitos", "12/2026", _deb("NFE", "2027-01-11T10:00:00Z", 1, 1, documento=55))
    _nota(st, ap["a"], "CASA", "9.00")
    _nota(st, ap["a"], "DIVERGE", "9.50")
    _nota(st, ap["a"], "SO-CTRL", "1.00")
    _nota(st, ap["a"], "SEM-CBS", None)
    _consultar(ap)
    _rodar(ap, vezes=3)
    r = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/conciliacao", params={"pa": "2026-12", "ambiente": "mock"},
                      headers=ap["ha"])
    assert r.status_code == 200, r.text
    c = r.json()
    sit = {i["chave"]: i["situacao"] for i in c["itens"]}
    assert sit == {"CASA": "CASADO", "DIVERGE": "DIVERGENTE", "SO-OFICIAL": "SO_NO_OFICIAL", "NFE": "SO_NO_OFICIAL",
                   "SO-CTRL": "SO_NO_CTRL", "SEM-CBS": "SO_NO_CTRL"}
    assert all(i["rtc"]["situacao"] == "SEM_CONFERENCIA_SALVA" for i in c["itens"])
    d = next(i for i in c["itens"] if i["chave"] == "DIVERGE")
    assert d["diferenca"] == "0.50"
    nfe = next(i for i in c["itens"] if i["chave"] == "NFE")
    assert "NF-e" in nfe["motivo"]


def test_conciliacao_aguardando_carga_sem_consulta(ap):
    st = ap["stack"]
    _pronto(ap)
    _nota(st, ap["a"], "NOVA", "1.00")
    c = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/conciliacao", params={"pa": "2026-12", "ambiente": "mock"},
                      headers=ap["ha"]).json()
    assert c["itens"][0]["situacao"] == "AGUARDANDO_CARGA"


def test_exportacao_xlsx_pdf_com_cobertura_e_permissao(ap):
    from openpyxl import load_workbook

    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K", "2027-01-11T10:00:00Z", 2, 2))
    _consultar(ap)
    _rodar(ap, vezes=3)
    # leitor (sem apuracao_export) não exporta
    r = st.fiscal.post(f"{F}/companies/{ap['a']}/apuracao/exportacoes", headers=ap["hl"],
                       json={"ambiente": "mock", "formato": "xlsx"})
    assert r.status_code == 403
    w = ap["worker"]()
    for fmt in ("xlsx", "pdf"):
        r = st.fiscal.post(f"{F}/companies/{ap['a']}/apuracao/exportacoes", headers=ap["ha"],
                           json={"ambiente": "mock", "formato": fmt, "pa": "2026-12"})
        assert r.status_code == 202, r.text
        job = r.json()["job_id"]
        w.run_jobs()
        j = st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/exportacoes/{job}", headers=ap["ha"]).json()
        assert j["status"] == "SUCCEEDED" and j["download_available"], j
        assert j["result"]["simulado"] is True and j["result"]["carga_parcial"] is True  # créditos não consultados
        # o leitor não baixa pela rota genérica de jobs
        assert st.fiscal.get(f"{F}/companies/{ap['a']}/jobs/{job}/download", headers=ap["hl"]).status_code == 403
        t = st.fiscal.post(f"{F}/companies/{ap['a']}/apuracao/exportacoes/{job}/download-ticket",
                           headers=ap["ha"]).json()
        d = st.fiscal.post(t["action"], data={"ticket": t["ticket"]})
        assert d.status_code == 200
        if fmt == "pdf":
            assert d.content[:4] == b"%PDF"
        else:
            import io

            wb = load_workbook(io.BytesIO(d.content))
            resumo = [c for row in wb["Resumo"].iter_rows(values_only=True) for c in row if c]
            assert "CARGA PARCIAL" in resumo and any("SIMULAÇÃO" in str(c) for c in resumo)
            assert {"Débitos", "Créditos", "Conciliação", "IBS lançamentos", "Sincronizações", "Arquivos"} <= set(
                wb.sheetnames)


def test_worker_sem_conector_nao_envia(ap):
    st = ap["stack"]
    _pronto(ap)
    _consultar(ap)
    w = st.worker("sem-conector")
    w.run_apuracao()
    sol = _estado(ap)["ultimas_solicitacoes"][0]
    assert sol["status"] == "NAO_ENVIADA" and sol["codigo"] == "CONECTOR_NAO_CONFIGURADO"
    assert _estado(ap)["cota"]["usadas"]["debitos"] == 0


@pytest.mark.skipif(not MYSQL, reason="Exige MySQL (locks reais); defina CTRL_TEST_MYSQL_URL")
def test_dois_workers_em_paralelo_mysql_cota_nunca_passa_de_quatro(ap):
    """8 consultas da mesma raiz/API e dois workers em threads: cada solicitação é tomada por um só worker
    (SKIP LOCKED + fencing) e o índice único da cota deixa passar exatamente 4 envios ao órgão."""
    import threading

    from ctrl_fiscal.domain.apuracao import consultas
    from ctrl_fiscal.models import ApuracaoCota

    st = ap["stack"]
    _pronto(ap)
    with st.fiscal_sessions() as s:
        for _ in range(8):  # sem chave_ativa: simula pedidos já aceitos antes do pré-cheque de cota
            s.add(consultas.ApuracaoSolicitacao(company_id=ap["a"], ambiente="mock", cnpj_raiz=ap["raiz"], orgao="CBS",
                                                api="debitos", origem="MANUAL", status="AGENDADA", chave_ativa=None,
                                                proxima_em=st.clock.now(), verificacoes=0, fencing_token=0,
                                                attempts=0, created_at=st.clock.now()))
        s.commit()
    workers, erros = [ap["worker"]("par-1"), ap["worker"]("par-2")], []

    def laco(w):  # noqa: ANN001
        try:
            for _ in range(12):
                w.run_apuracao()
        except Exception as exc:  # pragma: no cover - diagnóstico
            erros.append(exc)

    threads = [threading.Thread(target=laco, args=(w,)) for w in workers]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert not erros
    with st.fiscal_sessions() as s:
        assert s.query(ApuracaoCota).count() == 4
        sols = s.query(consultas.ApuracaoSolicitacao).all()
        assert sum(1 for x in sols if x.cota_slot is not None) == 4
        assert sorted(x.cota_slot for x in sols if x.cota_slot is not None) == [1, 2, 3, 4]
        recusadas = [x for x in sols if x.codigo == "COTA_ESGOTADA"]
        assert len(recusadas) == 4 and all(x.status == "NAO_ENVIADA" and x.tiquete is None for x in recusadas)
    assert ap["gov"].chamadas["solicitar"] == 4


def test_migracoes_0008_0014_aditivas_sem_conceder_permissoes(tmp_path):
    """Banco existente em core 0007 / fiscal 0012 -> head: só tabelas novas (core 0009 só acrescenta colunas
    NULÁVEIS na tabela nova); vínculos e permissões intactos (ninguém ganha permissão da apuração); downgrade volta a
    0007/0012 removendo só o que a etapa criou."""
    from alembic import command
    from sqlalchemy import create_engine, inspect, text

    from conftest import ROOT, SERVICES, Config

    def cfg(svc: str, url: str) -> Config:
        c = Config(str(ROOT / SERVICES[svc] / "alembic.ini"))
        c.set_main_option("script_location", str(ROOT / SERVICES[svc] / "migrations"))
        c.set_main_option("sqlalchemy.url", url)
        return c

    core, fiscal = f"sqlite:///{tmp_path}/core.db", f"sqlite:///{tmp_path}/fiscal.db"
    command.upgrade(cfg("core", core), "0007")
    command.upgrade(cfg("fiscal", fiscal), "0012")
    e, f = create_engine(core), create_engine(fiscal)
    antes_core, antes_fiscal = set(inspect(e).get_table_names()), set(inspect(f).get_table_names())
    now = "2026-12-01 12:00:00.000000"
    cid, uid = str(uuid.uuid4()), str(uuid.uuid4())
    with e.begin() as c:
        c.execute(text("INSERT INTO companies (id, name, cnpj, timezone, nfse_environment, is_active, created_at, "
                       "updated_at) VALUES (:i, 'Empresa Existente', :d, 'America/Sao_Paulo', 'production', 1, :n, :n)"),
                  {"i": cid, "d": cnpj("556667770001"), "n": now})
        c.execute(text("INSERT INTO users (id, email, name, password_hash, is_active, is_super_admin, created_at, "
                       "updated_at) VALUES (:u, 'x@ex.com', 'X', 'h', 1, 0, :n, :n)"), {"u": uid, "n": now})
        c.execute(text("INSERT INTO memberships (id, user_id, company_id, permissions, created_at, updated_at) VALUES "
                       "(:m, :u, :c, :p, :n, :n)"), {"m": str(uuid.uuid4()), "u": uid, "c": cid, "n": now,
                                                     "p": json.dumps(["view", "import", "admin"])})
    command.upgrade(cfg("core", core), "head")
    command.upgrade(cfg("fiscal", fiscal), "head")
    assert set(inspect(e).get_table_names()) - antes_core == {"apuracao_modulos", "apuracao_vinculos_raiz"}
    assert set(inspect(f).get_table_names()) - antes_fiscal == {
        "apuracao_solicitacoes", "apuracao_cotas", "apuracao_arquivos", "apuracao_observacoes",
        "apuracao_cbs_registros", "apuracao_ibs_lancamentos", "apuracao_cbs_pagamentos"}
    cols = {c["name"]: c for c in inspect(e).get_columns("apuracao_modulos")}
    novas = {"credencial_nome", "credencial_validade", "credencial_validacao_em", "credencial_validacao_resultado",
             "credencial_validacao_codigo", "credencial_validacao_mensagem", "credencial_validacao_impressao"}
    assert novas <= set(cols) and all(cols[n]["nullable"] for n in novas)
    command.downgrade(cfg("core", core), "0008")
    assert not novas & {c["name"] for c in inspect(create_engine(core)).get_columns("apuracao_modulos")}
    command.upgrade(cfg("core", core), "head")
    with e.connect() as c:
        assert json.loads(c.execute(text("SELECT permissions FROM memberships")).scalar()) == ["view", "import", "admin"]
        assert c.execute(text("SELECT count(*) FROM apuracao_modulos")).scalar() == 0
    command.downgrade(cfg("fiscal", fiscal), "0012")
    command.downgrade(cfg("core", core), "0007")
    assert set(inspect(create_engine(core)).get_table_names()) == antes_core
    assert set(inspect(create_engine(fiscal)).get_table_names()) == antes_fiscal
