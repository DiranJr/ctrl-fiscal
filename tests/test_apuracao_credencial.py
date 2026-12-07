"""Credencial CBS da apuração assistida (Configurações -> Integrações fiscais -> Apuração Assistida CBS).

Credenciais FICTÍCIAS e governo SIMULADO: nada sai da máquina. Cobre cadastro, substituição, remoção, validade,
autenticação recusada, renovação de token, usuário sem permissão, isolamento e os cinco estados separados (módulo,
credencial, autenticação, consulta autorizada, sincronização)."""
from __future__ import annotations

import json
from datetime import date, timedelta

from conftest import AuthHeaders
from test_apuracao import (  # noqa: F401  (fixtures)
    CID,
    _ativar_real,
    SEGREDO,
    F,
    P,
    _cfg,
    _consultar,
    _credencial,
    _deb,
    _estado,
    _habilitar,
    _mod,
    _pronto,
    _rodar,
    _vinculo,
    ap,
    clock,
)

CID2, SEGREDO2 = "cliente-ficticio-02", "segredo-ficticio-nao-real-77b1"
URL = "{P}/companies/{c}/apuracao/modulos/CBS/{amb}/credencial"


def _url(ap, amb="mock", company=None) -> str:  # noqa: ANN001
    return URL.format(P=P, c=company or ap["a"], amb=amb)


def _put(ap, cid=CID, segredo=SEGREDO, amb="mock", h=None, **extra):  # noqa: ANN001, ANN003, ANN202
    return ap["stack"].core.put(_url(ap, amb), headers=h or ap["ha"],
                                json={"client_id": cid, "client_secret": segredo,
                                      "confirmation_cnpj_raiz": ap["raiz"], **extra})


def _testar(ap, amb="mock", h=None, company=None):  # noqa: ANN001, ANN202
    return ap["stack"].core.post(_url(ap, amb, company) + "/testar", headers=h or ap["ha"])


def _cred(ap, amb="mock") -> dict:  # noqa: ANN001
    return _mod(_cfg(ap), "CBS", amb)["credencial"]


def _conexao(ap, amb="mock", h=None) -> dict:  # noqa: ANN001
    r = ap["stack"].fiscal.get(f"{F}/companies/{ap['a']}/apuracao/cbs/conexao", params={"ambiente": amb},
                               headers=h or ap["ha"])
    assert r.status_code == 200, r.text
    return r.json()


def _auditoria(ap) -> str:  # noqa: ANN001
    from core_api.models import AuditEvent

    with ap["stack"].core_sessions() as s:
        return json.dumps([(e.action, e.details) for e in s.query(AuditEvent).all()], default=str)


def test_cadastro_so_metadados_nao_testa_nem_sincroniza(ap, caplog):
    gov = ap["gov"]
    hoje = ap["stack"].clock.now().date()
    r = _put(ap, nome="Integração CTRL Fiscal", validade=(hoje + timedelta(days=200)).isoformat())
    assert r.status_code == 200, r.text
    cred = _mod(r.json(), "CBS", "mock")["credencial"]
    assert cred["presente"] and cred["nome"] == "Integração CTRL Fiscal" and cred["raiz"] == ap["raiz"]
    assert cred["validade"]["situacao"] == "VIGENTE" and cred["validacao"] is None  # cadastrada, NÃO validada
    texto = r.text + json.dumps(_cfg(ap)) + json.dumps(_cfg(ap, ap["hl"]))
    assert CID not in texto and SEGREDO not in texto and "access_token" not in texto
    assert _cfg(ap)["portal_credencial"]["urls"]  # orientação e link do portal oficial
    # salvar não fala com o governo nem agenda consulta
    assert gov.chamadas["token"] == 0 and gov.chamadas["solicitar"] == 0
    assert _estado(ap)["ultimas_solicitacoes"] == []
    aud = _auditoria(ap)
    assert '"sincronizacao_iniciada": false' in aud and CID not in aud and SEGREDO not in aud
    assert SEGREDO not in caplog.text


def test_testar_conexao_valida_reaproveita_token_e_nao_consome_cota(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    r = _testar(ap)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["resultado"] == "VALIDADA" and not d["token_reaproveitado"]
    assert gov.chamadas["token"] == 1 and gov.chamadas["solicitar"] == 0
    val = _mod(d["config"], "CBS", "mock")["credencial"]["validacao"]
    assert val["resultado"] == "VALIDADA"
    # segundo teste: token do servidor reaproveitado (limite de 2 por hora), com a hora em que foi confirmado
    d2 = _testar(ap).json()
    assert d2["token_reaproveitado"] and d2["token_obtido_em"] and "revogação" in d2["mensagem"]
    assert gov.chamadas["token"] == 1
    assert _estado(ap)["cota"]["usadas"]["debitos"] == 0
    # nenhum token, client_id ou segredo em resposta ou auditoria
    tokens = list(gov._tokens)  # noqa: SLF001
    tudo = r.text + json.dumps(d2) + _auditoria(ap)
    assert tokens and not any(t in tudo for t in tokens) and CID not in tudo and SEGREDO not in tudo
    assert "apuracao.credencial_testada" in _auditoria(ap)
    assert st.core.get(f"{P}/companies/{ap['a']}/apuracao/config", headers=ap["ha"]).status_code == 200


def test_substituicao_descarta_validacao_e_nao_reaproveita_token_da_anterior(ap):
    gov = ap["gov"]
    gov.registrar_credencial(CID2, SEGREDO2, {ap["raiz"]})
    _pronto(ap)
    assert _testar(ap).json()["resultado"] == "VALIDADA"
    antes = _cred(ap)
    r = _put(ap, cid=CID2, segredo=SEGREDO2)
    assert r.status_code == 200
    depois = _mod(r.json(), "CBS", "mock")["credencial"]
    assert depois["validacao"] is None and depois["impressao"] != antes["impressao"]
    assert "trocada" in _auditoria(ap)
    d = _testar(ap).json()
    assert d["resultado"] == "VALIDADA" and not d["token_reaproveitado"] and gov.chamadas["token"] == 2
    # mesmo client_id com outro segredo também não reaproveita o token da credencial anterior
    gov.registrar_credencial(CID2, "segredo-ficticio-novo-0001", {ap["raiz"]})
    _put(ap, cid=CID2, segredo="segredo-ficticio-novo-0001")
    assert not _testar(ap).json()["token_reaproveitado"]


def test_remocao_local_nao_revoga_no_portal(ap):
    gov = ap["gov"]
    _pronto(ap)
    _testar(ap)
    r = ap["stack"].core.delete(_url(ap), headers=ap["ha"])
    assert r.status_code == 200
    cred = _mod(r.json(), "CBS", "mock")["credencial"]
    assert not cred["presente"] and cred["nome"] is None and cred["validacao"] is None
    assert CID in gov._credenciais  # noqa: SLF001  (a credencial continua no órgão: revogar é no portal)
    assert '"revogada_no_portal": false' in _auditoria(ap)
    assert "CREDENCIAL_AUSENTE" in {b["code"] for b in _mod(r.json(), "CBS", "mock")["bloqueios"]}
    assert _testar(ap).json()["code"] == "CREDENCIAL_AUSENTE"


def test_validade_informada_aviso_vencida_e_metadados(ap):
    st = ap["stack"]
    hoje = st.clock.now().date()
    _habilitar(ap)
    _vinculo(ap)
    r = _put(ap, validade=(hoje - timedelta(days=1)).isoformat())
    assert r.status_code == 422 and r.json()["code"] == "VALIDADE_VENCIDA"
    _put(ap)  # sem validade: "não informada" (nunca presumida vigente)
    m = _mod(_cfg(ap), "CBS", "mock")
    assert m["credencial"]["validade"]["situacao"] == "NAO_INFORMADA"
    r = st.core.patch(_url(ap), headers=ap["ha"],
                      json={"validade": (hoje + timedelta(days=10)).isoformat(), "version": m["version"]})
    assert r.status_code == 200, r.text
    m = _mod(r.json(), "CBS", "mock")
    assert m["credencial"]["validade"]["situacao"] == "VENCE_EM_BREVE" and m["credencial"]["validade"]["dias"] == 10
    r = st.core.patch(_url(ap), headers=ap["ha"], json={"nome": "Outra", "version": m["version"] - 1})
    assert r.status_code == 409 and r.json()["code"] == "VERSION_CONFLICT"
    # passou da validade: bloqueia a consulta e o worker não recebe o envelope
    st.clock.advance(days=11)
    m = _mod(_cfg(ap), "CBS", "mock")
    assert m["credencial"]["validade"]["situacao"] == "VENCIDA"
    assert "CREDENCIAL_VENCIDA" in {b["code"] for b in m["bloqueios"]} and not m["pronto_para_consultar"]
    from conftest import KEYS
    from ctrl_common.service_auth import service_headers

    alvos = st.core.get("/internal/v1/apuracao/alvos", headers=service_headers("fiscal-worker", KEYS["worker_core"]))
    assert alvos.json()["alvos"] == []
    assert _consultar(ap).status_code == 409


def test_autenticacao_recusada_bloqueia_sem_expor_segredo(ap):
    gov = ap["gov"]
    _habilitar(ap)
    _vinculo(ap)
    _put(ap, segredo="segredo-ficticio-ERRADO")
    r = _testar(ap)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["resultado"] == "RECUSADA" and "HTTP 401" in d["mensagem"] and d["codigo"] == "NAO_AUTORIZADO"
    m = _mod(d["config"], "CBS", "mock")
    assert "AUTENTICACAO_RECUSADA" in {b["code"] for b in m["bloqueios"]} and not m["pronto_para_consultar"]
    assert "ERRADO" not in r.text and "ERRADO" not in _auditoria(ap)
    assert gov.chamadas["solicitar"] == 0
    # trocar pela credencial certa limpa a recusa
    _put(ap)
    assert "AUTENTICACAO_RECUSADA" not in {b["code"] for b in _mod(_cfg(ap), "CBS", "mock")["bloqueios"]}


def test_renovacao_de_token_por_expiracao_e_por_401(ap):
    st, gov = ap["stack"], ap["gov"]
    _pronto(ap)
    assert not _testar(ap).json()["token_reaproveitado"]
    st.clock.advance(minutes=56)  # cache vale até 5 min antes dos 60 min do órgão
    d = _testar(ap).json()
    assert d["resultado"] == "VALIDADA" and not d["token_reaproveitado"] and gov.chamadas["token"] == 2
    # o órgão invalida o token (com 10 min) antes da hora: a consulta renova sozinha, uma vez, e segue
    st.clock.advance(minutes=10)  # o 1º token saiu da janela de 1 h: cabe mais um no limite de 2 por hora
    gov.invalidar_tokens()
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K-R", "2027-01-08T10:00:00Z", 10, 10))
    assert _consultar(ap).status_code == 202
    _rodar(ap)
    assert _estado(ap)["ultimas_solicitacoes"][0]["status"] == "CONCLUIDA"
    assert gov.chamadas["token"] == 3


def test_limite_de_tokens_por_hora(ap):
    gov = ap["gov"]
    _pronto(ap)
    for i in range(2):
        gov.registrar_credencial(CID, f"segredo-ficticio-{i}", {ap["raiz"]})
        _put(ap, segredo=f"segredo-ficticio-{i}")
        assert _testar(ap).json()["resultado"] == "VALIDADA"
    gov.registrar_credencial(CID, "segredo-ficticio-3", {ap["raiz"]})
    _put(ap, segredo="segredo-ficticio-3")
    r = _testar(ap)
    assert r.status_code == 429 and r.json()["code"] == "LIMITE_TOKEN"
    assert _cred(ap)["validacao"] is None  # nada é marcado como validado


def test_token_novo_recusado_nao_renova_a_toa(ap):
    """Raiz não autorizada para a credencial: 401 com token recém-obtido não gasta outro token."""
    gov = ap["gov"]
    gov.registrar_credencial(CID, SEGREDO, {"99999999"})  # credencial de outra raiz no órgão
    _pronto(ap)
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K-X", "2027-01-08T10:00:00Z", 10, 10))
    _consultar(ap)
    _rodar(ap, vezes=1)
    sol = _estado(ap)["ultimas_solicitacoes"][0]
    assert sol["status"] == "ERRO" and sol["mensagem"].startswith("[HTTP 401]")
    assert gov.chamadas["token"] == 1
    c = _conexao(ap)
    assert c["consulta"]["situacao"] == "RECUSADA"


def test_sem_permissao_e_isolamento(ap):
    st = ap["stack"]
    _pronto(ap)
    u = st.add_user("so-config@ex.com")
    st.grant(u, ap["a"], perms=("view", "apuracao_config"))  # sem admin
    hc = AuthHeaders(st, "so-config@ex.com")
    for h in (ap["hl"], hc):
        assert _put(ap, h=h).status_code == 403
        assert _testar(ap, h=h).status_code == 403
        assert st.core.delete(_url(ap), headers=h).status_code == 403
        assert st.core.patch(_url(ap), headers=h, json={"nome": "x", "version": 1}).status_code == 403
    assert _cfg(ap, hc)["modulos"]  # ver a configuração continua permitido
    assert _conexao(ap, h=hc)["consulta"]["situacao"] == "SEM_CONSULTA"  # apuracao_config sem apuracao_view vê
    # admin de outro workspace não testa nem troca a credencial deste
    assert _testar(ap, h=ap["hb"]).status_code == 403
    assert _put(ap, h=ap["hb"]).status_code == 403
    # envelope de um workspace não abre em outro (mesma raiz): o cofre amarra empresa, órgão, ambiente e raiz
    from core_api.models import ApuracaoModulo

    _habilitar(ap, company=ap["f"], h=ap["hf"])
    with st.core_sessions() as s:
        origem = s.query(ApuracaoModulo).filter_by(company_id=ap["a"], orgao="CBS", ambiente="mock").one()
        destino = s.query(ApuracaoModulo).filter_by(company_id=ap["f"], orgao="CBS", ambiente="mock").one()
        destino.credencial_envelope, destino.credencial_kid = origem.credencial_envelope, origem.credencial_kid
        destino.credencial_impressao, destino.credencial_raiz = origem.credencial_impressao, origem.credencial_raiz
        s.commit()
    antes = dict(ap["gov"].chamadas)
    r = _testar(ap, h=ap["hf"], company=ap["f"])  # a raiz está com a matriz: recusado antes de abrir o envelope
    assert r.status_code == 409 and r.json()["code"] == "VINCULO_RAIZ_DE_OUTRO_WORKSPACE", r.text
    # mesmo com a raiz passada para a filial pelo fluxo existente, o envelope copiado da matriz não abre
    from core_api.models import ApuracaoVinculoRaiz

    with st.core_sessions() as s:
        vid = s.query(ApuracaoVinculoRaiz).filter_by(company_id=ap["a"], ambiente="mock").one().id
    r = st.core.post(f"{P}/companies/{ap['a']}/apuracao/vinculos/{vid}/encerrar", headers=ap["ha"],
                     json={"motivo": "a filial passa a consultar a raiz"})
    assert r.status_code == 200, r.text
    _vinculo(ap, "mock", company=ap["f"], h=ap["hf"])
    r = _testar(ap, h=ap["hf"], company=ap["f"])
    assert r.status_code == 409 and r.json()["code"] == "CREDENCIAL_INVALIDA", r.text
    assert ap["gov"].chamadas == antes  # nada foi enviado ao órgão


def test_ambiente_real_teste_bloqueado_sem_chamar_o_orgao(ap):
    gov = ap["gov"]
    _habilitar(ap, amb="restricted")
    _credencial(ap, "restricted")
    r = _testar(ap, "restricted")  # workspace sem conexão real ativada: nem chama o conector
    assert r.status_code == 409 and r.json()["code"] == "CONEXAO_REAL_DESATIVADA"
    assert _ativar_real(ap, "restricted").status_code == 200
    r = _testar(ap, "restricted")  # ativada, mas a produção restrita não tem endereço publicado
    assert r.status_code == 409 and r.json()["code"] == "TESTE_BLOQUEADO"
    assert gov.chamadas["token"] == 0
    assert _cred(ap, "restricted")["validacao"] is None


def test_cinco_estados_separados(ap):
    st, gov = ap["stack"], ap["gov"]
    _habilitar(ap)
    _vinculo(ap)
    c = _conexao(ap)
    assert c["consulta"]["situacao"] == "SEM_CREDENCIAL"
    _credencial(ap)
    m = _mod(_cfg(ap), "CBS", "mock")
    assert m["habilitado"] and m["credencial"]["presente"] and m["credencial"]["validacao"] is None
    assert _conexao(ap)["consulta"]["situacao"] == "SEM_CONSULTA"
    _testar(ap)
    assert _conexao(ap)["sincronizacao"]["situacao"] == "SEM_SINCRONIZACAO"  # autenticar não é consultar
    gov.incluir(ap["raiz"], "debitos", "12/2026", _deb("K-5", "2027-01-08T10:00:00Z", 10, 10))
    _consultar(ap)
    _rodar(ap, vezes=1)
    c = _conexao(ap)
    assert c["consulta"]["situacao"] == "AUTORIZADA" and c["sincronizacao"]["situacao"] == "SEM_SINCRONIZACAO"
    _rodar(ap)
    c = _conexao(ap)
    assert c["sincronizacao"]["situacao"] == "CONCLUIDA" and c["sincronizacao"]["api"] == "debitos"
    # credencial trocada: consulta e sincronização voltam a "sem consulta" (eram da credencial anterior)
    st.clock.advance(seconds=5)
    _credencial(ap)
    c = _conexao(ap)
    assert c["consulta"]["situacao"] == "SEM_CONSULTA" and c["sincronizacao"]["situacao"] == "SEM_SINCRONIZACAO"
    assert date.fromisoformat(str(c["credencial_desde"])[:10])
