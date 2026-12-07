"""Cenários do manual "Apuração Assistida — Primeiros Passos 1" (RFB, 07/07/2025), confrontados com os contratos ATUAIS
(apuracao-cbs docs v1.3 de 13/11/2026). O manual é só referência conceitual: os valores abaixo o ilustram, mas nada
do piloto vira regra (processamento a cada 10 min, valor mínimo de DARF, botões do portal). Dados FICTÍCIOS e governo
SIMULADO; pagamentos e recolhimentos só existem no simulado (APIs documentadas, liberação não confirmada).

Princípios verificados em todos os cenários:
- crédito só aparece apropriado quando o REGISTRO OFICIAL diz apropriado (nota de compra não gera crédito);
- débito só aparece extinto pelo campo `extinto` do registro oficial (guia gerada ou pagamento recebido não extingue);
- resultado da apuração, saldo devedor e pagamentos ficam em blocos separados (o resultado não vem no contrato).
"""
from __future__ import annotations

import json
from datetime import timezone

import pytest

from conftest import AuthHeaders, cnpj
from test_apuracao import (  # noqa: F401  (fixtures)
    F,
    _consultar,
    _deb,
    _estado,
    _nota,
    _pronto,
    _rodar,
    ap,
    clock,
)

FORNECEDOR = cnpj("112223330001")  # fictício


def _agora(ap, minutos: int = 1) -> str:  # noqa: ANN001
    """Avança o relógio e devolve o instante (UTC, ISO) para uma atualização que a próxima consulta enxerga."""
    st = ap["stack"]
    st.clock.advance(minutes=minutos)
    return st.clock.now().astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _cre(chave: str, atualizacao: str, apurado, *, a_apropriar=None, apropriado=None, utilizado=None,  # noqa: ANN001
         saldo=0) -> dict:
    ap_ = {"utilizacao": {"naoUtilizado": {"saldoCredor": saldo}}}
    if a_apropriar is not None:
        ap_["aApropriar"] = a_apropriar
    if apropriado is not None:
        ap_["apropriado"] = apropriado
    if utilizado is not None:
        ap_["utilizacao"]["utilizado"] = utilizado
    return {"origem": 0, "documento": 91, "chave": chave, "emissao": "2027-01-05T10:00:00Z",
            "registro": "2027-01-06T10:00:00Z", "atualizacao": atualizacao, "cbs": {"apurado": apurado,
                                                                                   "apropriacao": ap_}}


def _pcont(ap, darf: str, total, pa="01/2027") -> dict:  # noqa: ANN001
    return {"numeroDARF": darf, "tipo": 2, "niContribuinte": ap["cnpj"], "composicao": [
        {"sequencial": 1, "pa": pa, "vencimento": "2027-02-20", "principal": total, "multa": 0, "juros": 0,
         "total": total}]}


def _rad_recolhido(darf: str, chave: str, total, pa="01/2027") -> dict:
    return {"numeroDARF": darf, "tipo": 1, "composicao": [
        {"sequencial": 1, "pa": pa, "vencimento": "2027-02-20", "niFornecedor": FORNECEDOR, "chaveDFE": chave,
         "principal": total, "multa": 0, "juros": 0, "total": total}]}


def _incluir_pag(ap, api: str, pag: dict) -> None:  # noqa: ANN001
    st = ap["stack"]
    st.clock.advance(minutes=1)
    ap["gov"].incluir(ap["raiz"], api, st.clock.now().astimezone(timezone.utc).date().isoformat(), pag,
                      registrado_em=st.clock.now())


def _sync(ap, api: str) -> None:  # noqa: ANN001
    # 1 min depois da última atualização incluída: a janela do simulador inclui o limite, e duas versões da mesma
    # identidade no MESMO arquivo virariam AMBIGUO (proteção do tratamento, coberta em outro teste)
    ap["stack"].clock.advance(minutes=1)
    r = _consultar(ap, api)
    assert r.status_code == 202, r.text
    _rodar(ap, vezes=4)
    sol = _estado(ap)["ultimas_solicitacoes"][0]
    assert sol["api"] == api and sol["status"] == "CONCLUIDA", sol


def _get(ap, path: str, **params) -> dict:  # noqa: ANN001, ANN003
    r = ap["stack"].fiscal.get(f"{F}/companies/{ap['a']}/apuracao/{path}", params={"ambiente": "mock", **params},
                               headers=ap["ha"])
    assert r.status_code == 200, r.text
    return r.json()


def _registro(ap, api: str, chave: str) -> dict:  # noqa: ANN001
    reg = _get(ap, "cbs/registros", api=api, chave=chave)["items"]
    assert len(reg) == 1, reg
    return _get(ap, f"cbs/registros/{reg[0]['id']}")


def _resumo(ap, pa="2027-01") -> dict:  # noqa: ANN001
    return _get(ap, "cbs/resumo", pa=pa)


def test_cenario1_venda_com_debito_ainda_nao_processado(ap):
    st = ap["stack"]
    _pronto(ap)
    _nota(st, ap["a"], "VENDA-1", "101.00", competencia="2027-01")
    _sync(ap, "debitos")  # o órgão ainda não processou: a API só devolve débitos com registro
    res = _resumo(ap)
    assert res["debitos"]["registros_somados"] == 0 and res["debitos"]["valores"]["apurado"] is None  # não é zero
    assert res["resultado_apuracao"]["valor"] is None
    c = _get(ap, "conciliacao", pa="2027-01")
    linha = next(i for i in c["itens"] if i["chave"] == "VENDA-1")
    assert linha["oficial"] is None and linha["situacao"] in ("SO_NO_CTRL", "AGUARDANDO_CARGA")
    # processado pelo órgão: aparece com o saldo devedor oficial, ligado ao documento de origem
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027", _deb("VENDA-1", _agora(ap), 101, 101))
    _sync(ap, "debitos")
    d = _registro(ap, "debitos", "VENDA-1")
    assert d["registro"]["valores"]["apurado"] == "101.00" and d["registro"]["valores"]["saldo"] == "101.00"
    assert d["registro"]["valores"]["extinto"] == "0.00" and "cbs.extinto" in d["registro"]["zeros_por_regra"]
    assert d["documento_ctrl"]["vcbs"] == "101.00" and d["rad_vinculados"] == []
    assert any("aguardando processamento" in t for t in d["nao_informado"])
    assert next(i for i in _get(ap, "conciliacao", pa="2027-01")["itens"]
                if i["chave"] == "VENDA-1")["situacao"] == "CASADO"


def test_cenario2_compra_com_credito_a_apropriar(ap):
    st = ap["stack"]
    _pronto(ap)
    _nota(st, ap["a"], "COMPRA-1", "203.00", competencia="2027-01", direcao="RECEIVED")
    _nota(st, ap["a"], "COMPRA-SEM-OFICIAL", "50.00", competencia="2027-01", direcao="RECEIVED")
    ap["gov"].incluir(ap["raiz"], "creditos", "01/2027", _cre("COMPRA-1", _agora(ap), 203, a_apropriar=203))
    _sync(ap, "creditos")
    res = _resumo(ap)["creditos"]
    assert res["registros_somados"] == 1  # a nota sem registro oficial não entra
    assert res["valores"]["a_apropriar"] == "203.00" and res["valores"]["apropriado"] == "0.00"
    assert res["valores"]["saldo"] == "0.00" and res["valores"]["utilizado"] == "0.00"
    d = _registro(ap, "creditos", "COMPRA-1")
    assert d["registro"]["valores"]["a_apropriar"] == "203.00" and d["registro"]["valores"]["apropriado"] == "0.00"
    c = _get(ap, "conciliacao", pa="2027-01", api="creditos")
    sem = next(i for i in c["itens"] if i["chave"] == "COMPRA-SEM-OFICIAL")
    assert sem["oficial"] is None and sem["situacao"] in ("SO_NO_CTRL", "AGUARDANDO_CARGA")


def test_cenario3_guia_gerada_sem_pagamento(ap):
    st = ap["stack"]
    _pronto(ap)
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027", _deb("GUIA-1", _agora(ap), 1400.50, 1400.50))
    _sync(ap, "debitos")
    _sync(ap, "pagamentos")  # a guia foi gerada no portal, mas nada foi arrecadado
    res = _resumo(ap)
    assert res["pagamentos"]["valores"] == {"pcont": None, "rad_recebido": None, "rad_recolhido": None}
    assert res["debitos"]["valores"]["saldo"] == "1400.50" and res["debitos"]["valores"]["extinto"] == "0.00"
    assert any("Guia gerada não é pagamento" in a for a in res["avisos"])
    # o CTRL não gera guia: não há rota, a função aparece desabilitada e a permissão reservada não abre nada
    assert st.fiscal.post(f"{F}/companies/{ap['a']}/apuracao/cbs/guias", headers=ap["ha"], json={}).status_code \
        in (404, 405)
    cfg = st.core.get(f"/api/core/v1/companies/{ap['a']}/apuracao/config", headers=ap["ha"]).json()
    assert "GUIAS" in {f["funcao"] for f in cfg["funcoes_desabilitadas"]}
    u = st.add_user("so-guia@ex.com")
    st.grant(u, ap["a"], perms=("view", "apuracao_guia"))
    assert st.fiscal.get(f"{F}/companies/{ap['a']}/apuracao/estado", headers=AuthHeaders(st, "so-guia@ex.com")) \
        .status_code == 403


def test_cenario4_pagamento_parcial_e_integral_por_pcont(ap):
    _pronto(ap)
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027", _deb("D-PCONT", _agora(ap), 1400.50, 1400.50))
    _sync(ap, "debitos")
    # pagamento parcial arrecadado; o débito ainda não foi atualizado pelo órgão: o saldo NÃO cai por conta própria
    _incluir_pag(ap, "pagamentos", _pcont(ap, "07212518800026971", 600))
    _sync(ap, "pagamentos")
    res = _resumo(ap)
    assert res["pagamentos"]["valores"]["pcont"] == "600.00"
    assert res["debitos"]["valores"]["saldo"] == "1400.50" and res["debitos"]["valores"]["extinto"] == "0.00"
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027",
                      _deb("D-PCONT", _agora(ap), 1400.50, 800.50, extinto=600))
    _sync(ap, "debitos")
    assert _resumo(ap)["debitos"]["valores"]["saldo"] == "800.50"
    # pagamento integral do restante
    _incluir_pag(ap, "pagamentos", _pcont(ap, "07212518800026972", 800.50))
    _sync(ap, "pagamentos")
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027",
                      _deb("D-PCONT", _agora(ap), 1400.50, 0, extinto=1400.50))
    _sync(ap, "debitos")
    res = _resumo(ap)
    assert res["pagamentos"]["valores"]["pcont"] == "1400.50" and res["pagamentos"]["itens"]["pcont"] == 2
    assert res["debitos"]["valores"]["extinto"] == "1400.50" and res["debitos"]["valores"]["saldo"] == "0.00"
    assert res["resultado_apuracao"]["valor"] is None  # nunca "saldo = resultado" nem "pago = resultado"
    lista = _get(ap, "cbs/pagamentos", api="pagamentos")
    assert lista["total"] == 2 and all(p["alocado"] is None and p["saldo_nao_utilizado"] is None
                                       for p in lista["items"])
    assert lista["somente_simulacao"] and lista["nao_informado"]
    # o histórico de consultas filtra pelas APIs novas (tela Sincronizações)
    sols = _get(ap, "cbs/solicitacoes", api="pagamentos")
    assert sols["total"] >= 2 and {x["api"] for x in sols["items"]} == {"pagamentos"}
    # PCONT não tem vínculo com a operação: o detalhe do débito não lista pagamentos do contribuinte
    assert _registro(ap, "debitos", "D-PCONT")["rad_vinculados"] == []


def test_cenario5_rad_parcial_e_integral_vinculado_a_operacao(ap):
    _pronto(ap)
    # visão do ADQUIRENTE: crédito a apropriar; RAD parcial e depois integral, ligados pela chave do documento
    ap["gov"].incluir(ap["raiz"], "creditos", "01/2027", _cre("COMPRA-RAD", _agora(ap), 101, a_apropriar=101))
    _sync(ap, "creditos")
    _incluir_pag(ap, "recolhimentos", _rad_recolhido("07212518200026211", "COMPRA-RAD", 50))
    _incluir_pag(ap, "recolhimentos", _rad_recolhido("07212518200026212", "OUTRA-OPERACAO", 10))
    _sync(ap, "recolhimentos")
    d = _registro(ap, "creditos", "COMPRA-RAD")
    assert d["registro"]["valores"]["apropriado"] == "0.00"  # o RAD arrecadado sozinho não apropria crédito
    assert [r["total"] for r in d["rad_vinculados"]] == ["50.00"]
    assert d["rad_vinculados"][0]["ni_fornecedor"] == FORNECEDOR
    ap["gov"].incluir(ap["raiz"], "creditos", "01/2027",
                      _cre("COMPRA-RAD", _agora(ap), 101, a_apropriar=51, apropriado=50, saldo=50))
    _sync(ap, "creditos")
    _incluir_pag(ap, "recolhimentos", _rad_recolhido("07212518200026213", "COMPRA-RAD", 51))
    _sync(ap, "recolhimentos")
    ap["gov"].incluir(ap["raiz"], "creditos", "01/2027",
                      _cre("COMPRA-RAD", _agora(ap), 101, apropriado=101, saldo=101))
    _sync(ap, "creditos")
    d = _registro(ap, "creditos", "COMPRA-RAD")
    v = d["registro"]["valores"]
    assert v["apropriado"] == "101.00" and v["a_apropriar"] == "0.00" and v["saldo"] == "101.00"
    assert sorted(r["total"] for r in d["rad_vinculados"]) == ["50.00", "51.00"]  # OUTRA-OPERACAO não entra
    assert _resumo(ap)["pagamentos"]["valores"]["rad_recolhido"] == "111.00"  # arrecadado, não "apropriado"
    # visão do FORNECEDOR: RAD recebido (API pagamentos, tipo 1) ligado ao débito pela chave
    ap["gov"].incluir(ap["raiz"], "debitos", "01/2027", _deb("VENDA-RAD", _agora(ap), 203, 102, extinto=101))
    _sync(ap, "debitos")
    _incluir_pag(ap, "pagamentos", {"numeroDARF": "07212518200026214", "tipo": 1, "niAdquirente": FORNECEDOR,
                                    "composicao": [{"sequencial": 1, "pa": "01/2027", "vencimento": "2027-02-20",
                                                    "niContribuinte": ap["cnpj"], "chaveDFE": "VENDA-RAD",
                                                    "principal": 101, "multa": 0, "juros": 0, "total": 101}]})
    _sync(ap, "pagamentos")
    dv = _registro(ap, "debitos", "VENDA-RAD")
    assert [r["total"] for r in dv["rad_vinculados"]] == ["101.00"] and dv["rad_vinculados"][0]["tipo"] == 1
    assert dv["registro"]["valores"]["saldo"] == "102.00"  # parcial: o saldo é o oficial, não 203 - 101 calculado


def test_cenario6_reprocessamento_nao_duplica_valores_nem_vinculos(ap):
    from ctrl_fiscal.domain.apuracao import cbs, pagamentos

    st = ap["stack"]
    raiz = ap["raiz"]
    now = st.clock.now()

    def arquivo(*pags, tiq="p1", api="pagamentos"):  # noqa: ANN002, ANN202
        return api, json.dumps({"tiqueteSolicitacao": tiq, "ni": raiz, "niConsumidor": "90909090000120",
                                "geradoEm": "2027-01-12T10:00:00Z",
                                "apuracao": [{"dataArrecadacao": "2027-01-12", "pagamentos": list(pags)}]}).encode()

    def integrar(api_dados):  # noqa: ANN001, ANN202
        api, dados = api_dados
        return cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api=api, dados=dados, now=now)

    with st.fiscal_sessions() as s:
        a1 = integrar(arquivo(_pcont(ap, "D1", 600), _pcont(ap, "D2", 800.50)))
        assert a1.resumo["novo"] == 2
        assert integrar(arquivo(_pcont(ap, "D1", 600), _pcont(ap, "D2", 800.50))).id == a1.id  # mesmo arquivo
        a2 = integrar(arquivo(_pcont(ap, "D1", 600), _pcont(ap, "D2", 800.50), tiq="p2"))  # outra consulta
        assert a2.id != a1.id and a2.resumo["igual"] == 2 and a2.resumo["novo"] == 0
        t = pagamentos.totais(s, ap["a"], "mock", "2027-01")
        assert t["valores"]["pcont"] == "1400.50" and t["itens"]["pcont"] == 2
        # RAD vinculado reprocessado: o vínculo não duplica
        integrar(arquivo(_rad_recolhido("R1", "OP-1", 50), tiq="r1", api="recolhimentos"))
        integrar(arquivo(_rad_recolhido("R1", "OP-1", 50), tiq="r2", api="recolhimentos"))
        assert len(pagamentos.vinculados(s, ap["a"], "mock", "OP-1", "creditos")) == 1
        # mesmo DARF/sequencial com outro valor: CONFLITO, fora dos totais (sem "a mais nova vence")
        a3 = integrar(arquivo(_pcont(ap, "D2", 900), tiq="p3"))
        assert a3.resumo["conflito"] == 1
        t = pagamentos.totais(s, ap["a"], "mock", "2027-01")
        assert t["valores"]["pcont"] == "600.00" and t["fora_dos_totais"] == {"CONFLITO": 1}
        # mesmo DARF repetido no MESMO arquivo: AMBIGUO, nada somado
        a4 = integrar(arquivo(_pcont(ap, "D3", 5), _pcont(ap, "D3", 6), tiq="p4"))
        assert a4.resumo["ambiguo"] == 2
        # débito reprocessado com a mesma atualização: IGUAL, total inalterado
        deb = json.dumps({"tiqueteSolicitacao": "d1", "ni": raiz, "niConsumidor": "90909090000120", "geradoEm": "x",
                          "apuracao": [{"pa": "01/2027", "debitos": [_deb("K", "2027-01-08T10:00:00Z", 10, 10)]}]})
        cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", dados=deb.encode(), now=now)
        b = cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos", now=now,
                         dados=deb.replace('"d1"', '"d2"').encode())
        assert b.resumo["igual"] == 1 and cbs.totais(s, ap["a"], "mock", "debitos", "2027-01")["valores"]["apurado"] \
            == "10.00"
        s.commit()


def test_pagamentos_e_recolhimentos_so_no_simulado(ap):
    from ctrl_fiscal.domain.apuracao import consultas
    from ctrl_fiscal.domain.common import DomainError

    st = ap["stack"]
    with st.fiscal_sessions() as s:
        for amb in ("restricted", "production"):
            with pytest.raises(DomainError) as e:
                consultas.criar(s, company_id=ap["a"], ambiente=amb, raiz=ap["raiz"], api="pagamentos",
                                origem="MANUAL", user_id=None, now=st.clock.now())
            assert e.value.code == "API_NAO_LIBERADA"
        s.rollback()
    # o conector real recusa antes de abrir a credencial (motivo: operação só documentada)
    from apuracao_conector.modulos.base import ModuloBloqueado
    from apuracao_conector.modulos.cbs.real import ProvedorCbsReal

    # mesmo com a instalação liberada e a saída configurada, pagamentos/recolhimentos não saem
    prov = ProvedorCbsReal("production", st.clock, habilitados=frozenset({"production"}),
                           saida_url="http://apuracao-saida:3128")
    for api in ("recolhimentos", "pagamentos"):
        with pytest.raises(ModuloBloqueado) as b:
            prov.solicitar(None, api, ap["raiz"])
        assert b.value.codigo == "API_NAO_LIBERADA" and any(api in m for m in b.value.motivos)
