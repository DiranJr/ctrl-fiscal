"""Origem da conferência IBS/CBS: nota (XML oficial) e rascunho (versão salva), com origem de cada campo, ausências
explícitas, conferência de empresa/permissão/ambiente e a base pela calculadora. Somente dados fictícios; a
calculadora é simulada (MockTransport); nada é gravado nem transmitido."""
from __future__ import annotations

import json

import httpx
import pytest

from conftest import cnpj
from fixtures_nfse import MUN, nota_como_187
from test_ibscbs import INTEGRAL, perfil, rascunho

F = "/api/fiscal/v1/companies"


def _importar(stack, world, xml: bytes, nome: str) -> dict:  # noqa: ANN001
    from test_rascunho_referencia import doc_por_numero, importar

    importar(stack, world, xml, nome)
    return doc_por_numero(stack, world, nome.split(".")[0].lstrip("n"))


def _campos(out: dict) -> dict:
    return {c["key"]: c for c in out["fields"]}


def _fonte_doc(stack, world, doc_id: str, env: str = "mock", h: str = "ha", company: str = "a"):  # noqa: ANN001, ANN202
    return stack.fiscal.get(f"{F}/{world[company]}/rtc/sources/documents/{doc_id}", headers=world[h],
                            params={"environment": env})


def test_nota_com_xml_oficial_preenche_com_origem_e_ausencias(stack, world):
    doc = _importar(stack, world, nota_como_187(world["a_cnpj"], cnpj("556677880001"), 301, ibscbs=True,
                                                retencoes=True), "n301.xml")
    r = _fonte_doc(stack, world, doc["id"])
    assert r.status_code == 200, r.text
    out = r.json()
    c = _campos(out)
    assert out["source"]["origin"] == "OFFICIAL_XML" and out["source"]["read_only"] is True
    assert c["data_fato_gerador"]["value"] == "2026-10-08" and "dCompet" in c["data_fato_gerador"]["origin"]["detail"]
    assert c["hora_fato_gerador"]["value"] is None and "hora_fato_gerador" in out["missing"]  # nunca inventada
    assert (c["nbs"]["value"], c["ctribnac"]["value"]) == ("101010100", "072101")
    assert (c["cindop"]["value"], c["cst"]["value"], c["cclasstrib"]["value"]) == ("100301", "000", "000001")
    assert c["municipio"]["value"] == MUN and "cLocalidadeIncid" in c["municipio"]["origin"]["detail"]
    assert c["uf"]["value"] == "PA" and c["uf"]["origin"]["kind"] == "DERIVED"
    assert (c["vserv"]["value"], c["vissqn"]["value"], c["vpis"]["value"], c["vcofins"]["value"]) == \
        ("15000.00", "300.00", "97.50", "450.00")
    assert c["vdescincond"]["value"] is None and "vdescincond" in out["missing"]  # ausente ≠ zero
    assert c["ajustes"]["value"] == [] and c["opsimpnac"]["value"] == "1"
    assert c["regapibscbssn"]["origin"]["kind"] == "DERIVED" and c["situacao"]["value"] == "comum"
    rotulos = {i["label"]: i["value"] for i in out["not_in_base"]}
    assert rotulos["IRRF retido (vRetIRRF)"] == "225.00" and rotulos["Valor líquido (vLiq)"] == "13777.50"
    assert rotulos["Município do prestador (emit/enderNac/cMun)"] == MUN  # só informação, fora dos campos
    assert out["official"]["vbc"] == "14700.00" and out["official"]["v_cbs"] == "132.30"
    texto = json.dumps(out["fields"])
    assert doc["access_key"] not in texto and world["a_cnpj"] not in texto  # nenhuma identidade fiscal nos campos


def test_nota_sem_grupo_ibscbs_nao_inventa_local_nem_codigos(stack, world):
    doc = _importar(stack, world, nota_como_187(world["a_cnpj"], cnpj("556677880001"), 302), "n302.xml")
    out = _fonte_doc(stack, world, doc["id"]).json()
    assert {"municipio", "uf", "cindop", "cst", "cclasstrib"} <= set(out["missing"])
    assert out["official"] is None


def test_fonte_confere_autorizacao_empresa_e_ambiente(stack, world):
    doc = _importar(stack, world, nota_como_187(world["a_cnpj"], cnpj("556677880001"), 303, ibscbs=True), "n303.xml")
    url = f"{F}/{world['a']}/rtc/sources/documents/{doc['id']}"
    assert stack.fiscal.get(url, params={"environment": "mock"}).status_code == 401
    assert stack.fiscal.get(url, headers=world["hb"], params={"environment": "mock"}).status_code == 403
    assert _fonte_doc(stack, world, doc["id"], h="hb", company="b").status_code == 404  # nota de outra empresa
    r = _fonte_doc(stack, world, doc["id"], env="restricted")
    assert r.status_code == 409 and r.json()["code"] == "SOURCE_OTHER_ENVIRONMENT"
    assert _fonte_doc(stack, world, doc["id"], h="hr").status_code == 200  # leitura basta: nada é gravado


def test_rascunho_usa_a_versao_salva_e_recusa_versao_desatualizada(stack, world):
    perfil(stack, world)
    d = rascunho(stack, world, ibs=INTEGRAL)
    url = f"{F}/{world['a']}/rtc/sources/drafts/{d['id']}"
    r = stack.fiscal.get(url, headers=world["ha"], params={"version": d["version"], "environment": "mock"})
    assert r.status_code == 200, r.text
    out = r.json()
    c = _campos(out)
    assert out["source"]["kind"] == "DRAFT" and out["source"]["version"] == d["version"]
    assert out["source"]["origin"] == "SAVED_VERSION"
    assert c["vserv"]["value"] == "1000.00" and f"versão salva {d['version']}" in c["vserv"]["origin"]["detail"]
    assert (c["cindop"]["value"], c["cst"]["value"], c["cclasstrib"]["value"]) == ("100301", "000", "000001")
    assert (c["vpis"]["value"], c["vcofins"]["value"]) == ("6.50", "30.00")
    assert c["vissqn"]["origin"]["kind"] == "DRAFT_ESTIMATE"  # pAliq informado no rascunho
    assert c["municipio"]["value"] is None and "municipio" in out["missing"]  # local da prestação não é usado
    assert any(i["value"] == MUN for i in out["not_in_base"])
    assert c["opsimpnac"]["value"] == "1" and c["opsimpnac"]["origin"]["kind"] == "PROFILE"
    p = stack.fiscal.patch(f"{F}/{world['a']}/drafts/{d['id']}", headers=world["ha"],
                           json={"amount": "2000.00", "expected_version": d["version"]})
    assert p.status_code == 200, p.text
    r = stack.fiscal.get(url, headers=world["ha"], params={"version": d["version"], "environment": "mock"})
    assert r.status_code == 409 and r.json()["code"] == "DRAFT_VERSION_CHANGED"
    r = stack.fiscal.get(url, headers=world["ha"], params={"version": p.json()["version"], "environment": "restricted"})
    assert r.status_code == 409 and r.json()["code"] == "SOURCE_OTHER_ENVIRONMENT"
    assert stack.fiscal.get(url, headers=world["hb"], params={"version": 1, "environment": "mock"}).status_code == 403


def test_fonte_nao_altera_a_origem(stack, world):
    perfil(stack, world)
    d = rascunho(stack, world, ibs=INTEGRAL)
    antes = stack.fiscal.get(f"{F}/{world['a']}/drafts/{d['id']}", headers=world["ha"]).json()
    stack.fiscal.get(f"{F}/{world['a']}/rtc/sources/drafts/{d['id']}", headers=world["ha"],
                     params={"version": d["version"], "environment": "mock"})
    depois = stack.fiscal.get(f"{F}/{world['a']}/drafts/{d['id']}", headers=world["ha"]).json()
    assert antes == depois


# ------------------------------------------------------------------------------------------------ base
def _base(**over) -> dict:
    return {"year": 2026, "opSimpNac": "1", "situacao": "comum", "vServ": "1000.00", "vDescIncond": "50.00",
            "vISSQN": "30.00", "vPIS": "6.50", "vCOFINS": "30.00", "ajustes": [], **over}


def _client(handler):  # noqa: ANN001, ANN202
    from ctrl_fiscal.rtc import RtcClient

    return RtcClient("http://rtc/api/calculadora", transport=httpx.MockTransport(handler))


def test_base_exige_componentes_e_nao_transforma_ausencia_em_zero():
    from ctrl_common.problems import ProblemError
    from ctrl_fiscal.rtc import RtcBaseNfse

    chamadas = []
    cli = _client(lambda r: chamadas.append(r) or httpx.Response(200, json={}))
    with pytest.raises(ProblemError) as exc:
        cli.base_nfse(RtcBaseNfse.model_validate(_base(vDescIncond=None, vPIS=None, ajustes=None)))
    assert exc.value.code == "RTC_BASE_COMPONENTS_MISSING"
    assert {e["field"] for e in exc.value.errors} == {"vDescIncond", "vPIS", "ajustes"}
    assert chamadas == []  # a calculadora não é chamada com componente faltando
    with pytest.raises(ProblemError) as exc:
        cli.base_nfse(RtcBaseNfse.model_validate(_base(opSimpNac="3")))
    assert [e["field"] for e in exc.value.errors] == ["regApIBSCBSSN"]
    # 2027: PIS/COFINS extintos não são exigidos; ISSQN segue exigido até 2032.
    assert RtcBaseNfse.model_validate(_base(year=2027, vPIS=None, vCOFINS=None)).faltantes() == []
    assert RtcBaseNfse.model_validate(_base(year=2027, vISSQN=None, vPIS=None, vCOFINS=None)).faltantes() == ["vISSQN"]


def test_base_envia_componentes_informados_e_devolve_memoria():
    from ctrl_fiscal.rtc import RtcBaseNfse, envelope

    enviados = []

    def handler(request):  # noqa: ANN001, ANN202
        enviados.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, content=b'{"baseRG":883.5,"baseSN":null,"avisos":[],"erros":[]}',
                              headers={"X-CALC-APP-VERSION": "1.7.3", "X-CALC-DB-VERSION": "V0074"})

    out = envelope(_client(handler).base_nfse(RtcBaseNfse.model_validate(_base(
        vDescIncond="0.00", ajustes=[{"tipo": "101", "valor": "20.00"}]))))
    path, payload = enviados[0]
    assert path == "/api/calculadora/base-calculo/base-calculo-unificada-nfse"
    assert payload["vDescIncond"] == "0.00" and payload["opSimpNac"] == 1  # zero informado é enviado como zero
    assert payload["documentos"] == [{"tpAjusteBC": "101", "vAjusteAplic": "20.00"}]
    assert "regApIBSCBSSN" not in payload and not {"cnpj", "chave", "numero"} & payload.keys()
    res = out["result"]
    assert res["data"]["baseRG"] == "883.5" and res["db_version"] == "V0074"
    memo = {m["label"]: m for m in res["memory"]}
    assert memo["Ajustes 101–105 e 199"]["value"] == "20.00" and memo["ISSQN"]["op"] == "-"


def test_ajuste_outros_exige_descricao_e_rota_exige_login(stack, world):
    from pydantic import ValidationError

    from ctrl_fiscal.rtc import RtcBaseNfse

    with pytest.raises(ValidationError):
        RtcBaseNfse.model_validate(_base(ajustes=[{"tipo": "199", "valor": "1.00"}]))
    url = f"{F}/{world['a']}/rtc/base"
    assert stack.fiscal.post(url, json=_base()).status_code == 401
    assert stack.fiscal.post(url, headers=world["hb"], json=_base()).status_code == 403
    r = stack.fiscal.post(url, headers=world["ha"], json=_base())
    assert r.status_code == 503 and r.json()["code"] == "RTC_DISABLED"
