"""Download individual e das NFS-e selecionadas com o conteúdo tratado: PDF único (resumo do CTRL Fiscal + DANFSe de
cada nota), planilha consolidada com totais e pacote completo (PDFs, XMLs originais e planilha). Valores dos campos
estruturados do XML oficial, sem rateio de retenção agregada e sem transformar campo ausente em zero.
Dados FICTÍCIOS (mesma estrutura de uma nota real com retenção agregada, valores diferentes)."""
from __future__ import annotations

import io
import zipfile
from decimal import Decimal

import pytest
from openpyxl import load_workbook
from pypdf import PdfReader

from conftest import cnpj
from test_danfse_lote import _bundle, _docs, _nota, _run
from test_substitution import _event, _ingest

F = "/api/fiscal/v1/companies"
D = Decimal
# Estrutura da nota analisada (modalidade 3: IRRF + contribuições consolidadas em vRetCSLL; ISS apurado e não retido;
# PIS/COFINS apurados em vPis/vCofins; grupo IBS/CBS), com valores fictícios.
AGREGADA = dict(tp_ret_iss="1", v_issqn="20.00", v_total_ret="61.50", v_liq="938.50", ibs=True,
                fed={"tpRetPisCofins": "3", "vPis": "16.50", "vCofins": "76.00", "vRetIRRF": "15.00", "vRetCSLL": "46.50"})


def _com_desconto(xml: bytes) -> bytes:
    """Acrescenta desconto incondicionado e base/alíquota do ISS (campos estruturados opcionais)."""
    xml = xml.replace(b"</vServPrest>", b"</vServPrest><vDescCondIncond><vDescIncond>50.00</vDescIncond></vDescCondIncond>", 1)
    return xml.replace(b"<vISSQN>", b"<vBC>950.00</vBC><pAliqAplic>2.00</pAliqAplic><vISSQN>", 1)


# ---------------------------------------------------------------- extração (sem a pilha)
def test_campos_estruturados_sem_rateio_sem_zero_e_sem_descricao_livre():
    from ctrl_fiscal.domain.resumo_nfse import XmlIlegivel, valores_do_xml

    p, t = cnpj("112223330001"), cnpj("445556660001")
    _, x = _nota(p, t, 1, desc="Servico. IRRF R$ 999,99; INSS R$ 888,88 (texto livre)", **AGREGADA)
    v = valores_do_xml(_com_desconto(x))
    assert v["bruto"] == D("1000.00") and v["desc_incond"] == D("50.00") and v["desc_cond"] is None
    assert v["base_iss"] == D("950.00") and v["aliq_iss"] == D("2.00")
    # composição oficial: total = vTotalRet (IRRF 15,00 + contribuições 46,50), sem somar de novo vPis/vCofins apurados
    assert v["total_retencoes"] == D("61.50") and v["liquido"] == D("938.50")
    assert v["iss_apurado"] == D("20.00") and v["iss_retido"] == D("0.00") and v["iss_retencao"] == "Não Retido"
    assert v["irrf"] == D("15.00") and v["inss"] is None  # nada vem da descrição livre
    assert v["contrib"] == D("46.50") and v["contrib_modalidade"].startswith("3 - PIS/COFINS/CSLL")
    assert (v["pis_retido"], v["cofins_retido"], v["csll_retido"]) == (None, None, None)  # agregada: sem rateio
    assert v["pis_apurado"] == D("16.50") and v["cofins_apurado"] == D("76.00")
    assert v["ibs"] == D("0.90") and v["cbs"] == D("8.10") and v["total_ibscbs"] == D("812.40")
    assert v["prestador_doc"] and v["tomador"] == "Tomador Teste" and v["competencia"].isoformat() == "2026-10-01"
    assert v["emissao"].isoformat() == "2026-10-01T09:01:00"  # hora registrada no XML, sem conversão de fuso

    # modalidade 5: o valor consolidado cobre só o PIS → separável; COFINS/CSLL declarados não retidos
    _, x = _nota(p, t, 2, fed={"tpRetPisCofins": "5", "vRetCSLL": "6.50"}, v_total_ret="6.50", v_liq="993.50")
    v = valores_do_xml(x)
    assert (v["pis_retido"], v["cofins_retido"], v["csll_retido"]) == (D("6.50"), D("0.00"), D("0.00"))
    # modalidade 1 (NT 008 v1.02): vRetCSLL + vPis + vCofins, sem separar e sem PIS/COFINS "apurados"
    _, x = _nota(p, t, 3, fed={"tpRetPisCofins": "1", "vPis": "6.50", "vCofins": "30.00", "vRetCSLL": "10.00"},
                 v_total_ret="10.00", v_liq="990.00")
    v = valores_do_xml(x)
    assert v["contrib"] == D("46.50") and v["pis_apurado"] is None and v["pis_retido"] is None
    assert v["total_retencoes"] == D("10.00")  # vTotalRet como está no XML, não recalculado
    # ISS retido pelo tomador: retido = vISSQN
    _, x = _nota(p, t, 4, tp_ret_iss="2", v_issqn="50.00", fed={"vRetCP": "110.00"}, v_total_ret="160.00")
    v = valores_do_xml(x)
    assert v["iss_retido"] == D("50.00") and v["inss"] == D("110.00")
    # campos ausentes continuam ausentes
    _, x = _nota(p, t, 5)
    v = valores_do_xml(x)
    assert v["total_retencoes"] is None and v["contrib"] is None and v["ibs"] is None and v["desc_incond"] is None
    assert v["iss_apurado"] is None and v["iss_retido"] == D("0.00")  # tpRetISSQN 1 = "não retido" declarado
    with pytest.raises(XmlIlegivel):
        valores_do_xml(b"<nao-e-nfse/>")


def test_limites_e_formato_invalido(stack, world):
    from ctrl_fiscal.domain.bundles import limit_for

    assert limit_for("PDF_MERGED", 1000, 5000) == 500 and limit_for("XLSX", 1000, 5000) == 5000
    assert limit_for("FULL", 1000, 5000) == 1000 and limit_for("XML", 1000, 5000) == 5000
    r = _bundle(stack, world, {"format": "DOCX", "filters": {}})
    assert r.status_code == 422


# ---------------------------------------------------------------- com a pilha (API + worker)
@pytest.fixture
def lote(stack, world):  # noqa: ANN001, ANN201
    p, t = world["a_cnpj"], cnpj("445556660001")
    spec = {
        "agregada": AGREGADA,
        "iss_inss": dict(tp_ret_iss="2", v_issqn="50.00", fed={"vRetCP": "110.00"}, v_total_ret="160.00", v_liq="840.00"),
        "sem": dict(),
        "cancelada": dict(fed={"vRetIRRF": "15.00"}, v_total_ret="15.00", v_liq="985.00"),
        "pis_so": dict(fed={"tpRetPisCofins": "5", "vRetCSLL": "6.50"}, v_total_ret="6.50", v_liq="993.50"),
    }
    keys = {}
    for n, (nome, kw) in enumerate(spec.items(), 80):
        k, x = _nota(p, t, n, **kw)
        _ingest(stack, world["a"], p, _com_desconto(x) if nome == "agregada" else x)
        keys[nome] = k
    _ingest(stack, world["a"], p, _event(keys["cancelada"], "101101", "<xDesc>Cancelamento de NFS-e</xDesc>"
                                         "<cMotivo>1</cMotivo><xMotivo>Erro</xMotivo>", p))
    stack.clock.advance(minutes=1)  # cancelamento ANTES do pedido (relógio de teste é fixo)
    docs = _docs(stack, world)
    return {nome: docs[k] for nome, k in keys.items()}


def _arquivo(stack, world, job_id: str, tipo: str) -> bytes:  # noqa: ANN001
    t = stack.fiscal.post(f"{F}/{world['a']}/jobs/{job_id}/download-ticket", headers=world["ha"]).json()
    assert "ticket" in t, t
    r = stack.fiscal.post(f"{F}/{world['a']}/jobs/{job_id}/download-file", data={"ticket": t["ticket"]})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith(tipo)
    return r.content


def _gerar(stack, world, fmt: str, ids: list[str]) -> dict:  # noqa: ANN001
    r = _bundle(stack, world, {"format": fmt, "document_ids": ids})
    assert r.status_code == 202, r.text
    return _run(stack, world, r.json()["job_id"])


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _glifos(page) -> bytes:  # noqa: ANN001
    """Operações de desenho da página com os nomes de recurso de fonte trocados pela fonte real (sem o prefixo do
    subconjunto) e os códigos de glifo acentuado neutralizados: o reportlab numera ambos na ordem de uso em cada
    arquivo, então só eles mudam entre o PDF individual e o reunido."""
    import re

    data = page.get_contents().get_data()
    fontes = page["/Resources"]["/Font"]
    for nome in sorted(fontes.keys(), key=len, reverse=True):  # ex.: /F1+0 → /Danfse-conteudo-...
        base = str(fontes[nome].get_object()["/BaseFont"]).split("+")[-1]
        data = data.replace(nome.encode() + b" ", ("/" + base).encode() + b" ")
    return re.sub(bytes([92, 92]) + rb"[0-7]{3}", b"?", data)  # barra invertida + código octal do glifo


def _planilha(conteudo: bytes) -> tuple[list[str], list[dict], dict, dict]:
    ws = load_workbook(io.BytesIO(conteudo))["Notas"]
    linhas = [list(r) for r in ws.iter_rows(values_only=True)]
    assert linhas[0][0] == "Resumo do CTRL Fiscal" and "Não é documento fiscal" in linhas[2][0]
    cab = linhas[4]
    i_tot = next(i for i, r in enumerate(linhas) if r[0] and str(r[0]).startswith("Totais das notas autorizadas"))
    notas = [dict(zip(cab, r)) for r in linhas[5:i_tot - 1]]
    return cab, notas, dict(zip(cab, linhas[i_tot])), dict(zip(cab, linhas[i_tot + 1]))


def test_planilha_individual_e_multipla_com_totais_canceladas_e_ausentes(stack, world, lote):
    # individual: uma nota
    job = _gerar(stack, world, "XLSX", [lote["agregada"]["id"]])
    assert job["status"] == "SUCCEEDED" and job["result"]["xlsx_files"] == 1
    cab, notas, tot, _ = _planilha(_arquivo(stack, world, job["id"], XLSX))
    n = notas[0]
    assert n["Número da NFS-e"] == lote["agregada"]["number"] and n["Chave de acesso"] == lote["agregada"]["access_key"]
    assert n["Valor bruto do serviço (vServ)"] == 1000 and n["Desconto incondicionado"] == 50
    assert n["Desconto condicionado"] is None and n["Deduções/reduções"] is None  # ausente ≠ zero
    assert n["Total das retenções (vTotalRet)"] == 61.5 and n["Valor líquido (vLiq)"] == 938.5
    assert n["ISS apurado (vISSQN)"] == 20 and n["ISS retido"] == 0 and n["Retenção do ISS (tpRetISSQN)"] == "Não Retido"
    assert n["Contribuições sociais retidas (valor consolidado)"] == 46.5 and n["PIS retido"] is None
    assert n["PIS apurado (não retido)"] == 16.5 and n["COFINS apurado (não retido)"] == 76
    assert n["IBS total"] == 0.9 and n["CBS"] == 8.1 and n["Situação"] == "Autorizada"
    assert n["Emissão da NFS-e"] is not None and n["Competência"] is not None and n["Origem dos valores"] == "XML oficial"
    assert tot["Valor bruto do serviço (vServ)"] == 1000

    # várias notas, incluindo a cancelada
    ids = [lote[k]["id"] for k in ("agregada", "iss_inss", "sem", "cancelada", "pis_so")]
    job = _gerar(stack, world, "XLSX", ids)
    assert job["status"] == "SUCCEEDED"
    _, notas, tot, faltam = _planilha(_arquivo(stack, world, job["id"], XLSX))
    assert [r["Seq."] for r in notas] == [1, 2, 3, 4, 5]
    sit = {r["Chave de acesso"]: r["Situação"] for r in notas}
    assert sit[lote["cancelada"]["access_key"]] == "Cancelada"
    # totais só das autorizadas (4 de 5): a cancelada (bruto 1.000, IRRF 15) fica fora
    assert tot["Valor bruto do serviço (vServ)"] == 4000
    assert tot["Total das retenções (vTotalRet)"] == 61.5 + 160 + 6.5
    assert tot["IRRF retido"] == 15  # só o da agregada
    assert tot["ISS retido"] == 50 and tot["INSS/CP retido"] == 110 and tot["PIS retido"] == 6.5
    # quantas notas incluídas não têm o campo (não somadas como zero)
    assert faltam["Total das retenções (vTotalRet)"] == 1  # "sem" não tem vTotalRet
    assert faltam["IBS total"] == 3


def test_pdf_unico_resumo_identificado_e_paginas_dos_danfse(stack, world, lote):
    ordem = ["agregada", "cancelada", "sem"]
    job = _gerar(stack, world, "PDF_MERGED", [lote[k]["id"] for k in ordem])
    assert job["status"] == "SUCCEEDED" and job["result"]["merged_pdf"] is True and job["result"]["pdf_files"] == 3
    r = PdfReader(io.BytesIO(_arquivo(stack, world, job["id"], "application/pdf")))
    assert len(r.pages) == 1 + 3
    capa = r.pages[0].extract_text()
    assert "RESUMO DO CTRL FISCAL" in capa and "NÃO É DOCUMENTO FISCAL" in capa
    assert "Totais das notas autorizadas com XML (2 de 3)" in capa and "Cancelada" in capa
    # cada página seguinte é o DANFSe da nota (o mesmo do PDF individual), na ordem pedida
    for i, k in enumerate(ordem, 1):
        individual = PdfReader(io.BytesIO(stack.fiscal.get(f"{F}/{world['a']}/documents/{lote[k]['id']}/danfse",
                                                           headers=world["ha"]).content)).pages[0]
        assert r.pages[i].extract_text() == individual.extract_text()
        # mesmas operações de desenho; só o código dos glifos acentuados no subconjunto da fonte muda (o reportlab
        # numera os glifos na ordem do primeiro uso em cada arquivo, e o resumo usa acentos antes)
        assert _glifos(r.pages[i]) == _glifos(individual)
    assert "CANCELADA" in r.pages[2].extract_text() and "CANCELADA" not in r.pages[1].extract_text()
    # nota cancelada DEPOIS da geração: o PDF reunido fica desatualizado e o download é bloqueado
    _ingest(stack, world["a"], world["a_cnpj"], _event(lote["agregada"]["access_key"], "101101",
                                                       "<xDesc>Cancelamento de NFS-e</xDesc><cMotivo>1</cMotivo>"
                                                       "<xMotivo>Erro</xMotivo>", world["a_cnpj"]))
    d = stack.fiscal.get(f"{F}/{world['a']}/jobs/{job['id']}/download", headers=world["ha"])
    assert d.status_code == 409 and d.json()["code"] == "BUNDLE_STALE"


def test_pacote_completo_e_pdfs_individuais(stack, world, lote):
    ids = [lote["agregada"]["id"], lote["sem"]["id"]]
    job = _gerar(stack, world, "FULL", ids)
    assert job["status"] == "SUCCEEDED" and job["result"]["xlsx_files"] == 1
    z = zipfile.ZipFile(io.BytesIO(_arquivo(stack, world, job["id"], "application/zip")))
    nomes = z.namelist()
    assert sum(n.endswith(".pdf") for n in nomes) == 2 and sum(n.endswith(".xml") for n in nomes) == 2
    assert {"manifesto.json", "manifesto.csv", "resumo-ctrl-fiscal-nfse.xlsx"} <= set(nomes)
    _, notas, _, _ = _planilha(z.read("resumo-ctrl-fiscal-nfse.xlsx"))
    assert len(notas) == 2
    csv = z.read("manifesto.csv").decode("utf-8-sig").splitlines()
    assert csv[0].split(";")[7:10] == ["valor_bruto", "total_retencoes", "valor_liquido"]
    agregada = next(c for c in csv if lote["agregada"]["access_key"] in c).split(";")
    assert agregada[7:10] == ["1000,00", "61,50", "938,50"]
    sem = next(c for c in csv if lote["sem"]["access_key"] in c).split(";")
    assert sem[8] == ""  # vTotalRet ausente: vazio, não zero
    xml = next(n for n in nomes if n.endswith(".xml") and lote["agregada"]["access_key"] in n)
    assert z.read(xml) == stack.fiscal.get(f"{F}/{world['a']}/documents/{lote['agregada']['id']}/xml",
                                           headers=world["ha"]).content
    # PDFs individuais (ZIP) e só XML continuam disponíveis
    for fmt, pdfs, xmls in (("PDF", 2, 0), ("XML", 0, 2)):
        job = _gerar(stack, world, fmt, ids)
        z = zipfile.ZipFile(io.BytesIO(_arquivo(stack, world, job["id"], "application/zip")))
        assert sum(n.endswith(".pdf") for n in z.namelist()) == pdfs
        assert sum(n.endswith(".xml") for n in z.namelist()) == xmls
        assert "resumo-ctrl-fiscal-nfse.xlsx" not in z.namelist()


def test_isolamento_entre_workspaces_e_ambientes_nos_novos_formatos(stack, world, lote):
    from ctrl_fiscal.clients import CompanyInfo
    from ctrl_fiscal.domain.ingest import ingest_xml
    from ctrl_fiscal.nfse_xml import Limits

    ids = [lote["agregada"]["id"]]
    for fmt in ("PDF_MERGED", "XLSX", "FULL"):
        r = _bundle(stack, world, {"format": fmt, "document_ids": ids}, h="hb", company="b")
        assert r.status_code == 422 and r.json()["code"] == "BUNDLE_DOCUMENTS_NOT_FOUND"
    job_id = _bundle(stack, world, {"format": "XLSX", "document_ids": ids}).json()["job_id"]
    _run(stack, world, job_id)
    assert stack.fiscal.get(f"{F}/{world['b']}/jobs/{job_id}", headers=world["hb"]).status_code in (403, 404)
    t = stack.fiscal.post(f"{F}/{world['a']}/jobs/{job_id}/download-ticket", headers=world["ha"]).json()["ticket"]
    assert stack.fiscal.post(f"{F}/{world['b']}/jobs/{job_id}/download-file", data={"ticket": t}).status_code == 403
    # mesma empresa, outro ambiente: documento não entra no lote do ambiente atual
    k, x = _nota(world["a_cnpj"], cnpj("445556660001"), 99, **AGREGADA)
    comp = CompanyInfo(id=world["a"], name="E", cnpj=world["a_cnpj"], timezone="America/Sao_Paulo",
                       environment="restricted", municipality_code=None)
    with stack.fiscal_sessions() as s, s.begin():
        outro = ingest_xml(s, company=comp, environment="restricted", raw=x, source="IMPORT", simulated=False,
                           now=stack.clock.now(), limits=Limits())
        outro_id = outro.document_id
    for fmt in ("PDF_MERGED", "XLSX", "FULL"):
        r = _bundle(stack, world, {"format": fmt, "document_ids": [outro_id]})
        assert r.status_code == 422 and r.json()["code"] == "BUNDLE_DOCUMENTS_NOT_FOUND"


def test_nota_sem_xml_entra_sem_valores_e_fica_fora_dos_totais(stack, world, lote):
    from ctrl_fiscal.models import Document

    with stack.fiscal_sessions() as s, s.begin():
        s.get(Document, lote["sem"]["id"]).xml_blob_id = None
    job = _gerar(stack, world, "XLSX", [lote["sem"]["id"], lote["iss_inss"]["id"]])
    assert job["status"] == "PARTIAL" and {e["code"] for e in job["errors"]} == {"XML_UNAVAILABLE"}
    _, notas, tot, _ = _planilha(_arquivo(stack, world, job["id"], XLSX))
    sem = next(n for n in notas if n["Chave de acesso"] == lote["sem"]["access_key"])
    assert sem["Origem dos valores"].startswith("XML oficial indisponível") and sem["Valor bruto do serviço (vServ)"] is None
    assert tot["Valor bruto do serviço (vServ)"] == 1000  # só a nota com XML
    job = _gerar(stack, world, "PDF_MERGED", [lote["sem"]["id"], lote["iss_inss"]["id"]])
    assert job["status"] == "PARTIAL" and job["result"]["pdf_files"] == 1
    r = PdfReader(io.BytesIO(_arquivo(stack, world, job["id"], "application/pdf")))
    assert len(r.pages) == 2 and "As 1 página(s) seguintes" in r.pages[0].extract_text()
