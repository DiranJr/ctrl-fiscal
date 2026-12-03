"""Dados de origem da conferência IBS/CBS (calculadora RTC) a partir de nota ou rascunho. Somente leitura.

Regras:
- nota autorizada: os campos vêm do XML oficial guardado (DPS embutida e grupo infNFSe/IBSCBS da Sefin); sem XML,
  vêm do registro da nota, com a origem dita assim;
- rascunho: os campos vêm da versão SALVA pedida; se o rascunho mudou, nada é devolvido (409), para não misturar
  versões;
- campo ausente fica ausente (nunca zero nem padrão); a origem de cada campo vai junto;
- local da operação é o local de incidência IBS/CBS (cLocalidadeIncid). Município do prestador e local da prestação
  são mostrados só como informação, nunca usados no lugar dele;
- data é a competência (dCompet), nunca a data de emissão; a hora do fato gerador não existe na NFS-e e é pedida;
- valor retido não é dedutível: retenções aparecem à parte, fora da base;
- nenhuma identidade fiscal (chave, número, Id DPS, CNPJ) entra nos campos do cálculo.
"""
from __future__ import annotations

import gzip
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from ..clients import CompanyInfo
from ..models import Document, Draft, StoredBlob
from . import retencoes
from .common import DomainError
from .documents import get_document
from .drafts import get_draft

NS = "{http://www.sped.fazenda.gov.br/nfse}"
UF_IBGE = {"11": "RO", "12": "AC", "13": "AM", "14": "RR", "15": "PA", "16": "AP", "17": "TO", "21": "MA",
           "22": "PI", "23": "CE", "24": "RN", "25": "PB", "26": "PE", "27": "AL", "28": "SE", "29": "BA",
           "31": "MG", "32": "ES", "33": "RJ", "35": "SP", "41": "PR", "42": "SC", "43": "RS", "50": "MS",
           "51": "MT", "52": "GO", "53": "DF"}
ROTULOS = {
    "data_fato_gerador": "Data do fato gerador (competência)",
    "hora_fato_gerador": "Hora do fato gerador",
    "nbs": "NBS",
    "ctribnac": "Código de tributação nacional (cTribNac)",
    "cindop": "Indicador da operação (cIndOp)",
    "cst": "CST IBS/CBS",
    "cclasstrib": "Classificação tributária (cClassTrib)",
    "municipio": "Município do local da operação (IBGE)",
    "uf": "UF do local da operação",
    "vserv": "Valor do serviço",
    "vdescincond": "Desconto incondicional",
    "vissqn": "ISSQN da operação",
    "vpis": "PIS (débito próprio)",
    "vcofins": "COFINS (débito próprio)",
    "ajustes": "Documentos de ajuste da base (reembolso, repasse, ressarcimento)",
    "opsimpnac": "Opção pelo Simples Nacional",
    "regapibscbssn": "Regime de apuração IBS/CBS no Simples Nacional",
    "situacao": "Situação da operação",
}
# Valores oficiais da Sefin para comparação (caminhos relativos a infNFSe/IBSCBS, como no DANFSe).
OFICIAIS = {
    "vbc": "valores/vBC",
    "p_ibs_uf": "valores/uf/pIBSUF", "p_red_ibs_uf": "valores/uf/pRedAliqUF", "p_efet_ibs_uf": "valores/uf/pAliqEfetUF",
    "p_ibs_mun": "valores/mun/pIBSMun", "p_red_ibs_mun": "valores/mun/pRedAliqMun",
    "p_efet_ibs_mun": "valores/mun/pAliqEfetMun",
    "p_cbs": "valores/fed/pCBS", "p_red_cbs": "valores/fed/pRedAliqCBS", "p_efet_cbs": "valores/fed/pAliqEfetCBS",
    "v_ibs_uf": "totCIBS/gIBS/gIBSUFTot/vIBSUF", "v_ibs_mun": "totCIBS/gIBS/gIBSMunTot/vIBSMun",
    "v_ibs": "totCIBS/gIBS/vIBSTot", "v_cbs": "totCIBS/gCBS/vCBS",
}


def _campo(valor, tipo: str, detalhe: str) -> dict:  # noqa: ANN001
    return {"value": valor, "origin": {"kind": tipo, "detail": detalhe}}


def _ausente(detalhe: str) -> dict:
    return {"value": None, "origin": {"kind": "MISSING", "detail": detalhe}}


def _money(v) -> str | None:  # noqa: ANN001
    if v is None or v == "":
        return None
    try:
        return f"{Decimal(str(v)).quantize(Decimal('0.01'))}"
    except (InvalidOperation, ValueError):
        return None


def _uf_de(municipio: str | None) -> str | None:
    return UF_IBGE.get((municipio or "")[:2]) if municipio and len(municipio) == 7 else None


def _situacao(ctribnac: str | None, ajustes_desconhecidos: bool) -> dict:
    if not ctribnac:
        return _ausente("Sem cTribNac não há como saber se é locação (99.03) ou salão parceiro: escolha.")
    if ctribnac.startswith("9903"):
        return _campo("locacao9903", "DERIVED", f"cTribNac {ctribnac} (subitem 99.03 — locação de imóveis).")
    if ctribnac.startswith("0601") or ajustes_desconhecidos:
        return _ausente("Pode ser operação comum ou de salão parceiro (LC 155/2016): escolha.")
    return _campo("comum", "DERIVED", f"cTribNac {ctribnac} não é locação (99.03) nem serviço de salão (06.01).")


def _resposta(fonte: dict, campos: dict, info: list[dict], oficiais: dict | None) -> dict:
    out = []
    for chave, rotulo in ROTULOS.items():
        c = campos.get(chave) or _ausente("Não informado na origem.")
        out.append({"key": chave, "label": rotulo, **c})
    return {
        "source": fonte,
        "fields": out,
        "missing": [c["key"] for c in out if c["origin"]["kind"] == "MISSING"],
        "not_in_base": info,
        "official": oficiais,
        "notice": "Dados copiados para conferência; nada é gravado e a origem não é alterada.",
    }


# --------------------------------------------------------------------------------------------- nota
def _xml(s: Session, doc: Document):  # noqa: ANN202
    if not doc.xml_blob_id:
        return None
    blob = s.get(StoredBlob, doc.xml_blob_id)
    if blob is None or blob.company_id != doc.company_id:
        return None
    from defusedxml import ElementTree as SafeET  # noqa: PLC0415

    try:
        return SafeET.fromstring(gzip.decompress(blob.content_gz), forbid_dtd=True, forbid_entities=True,
                                 forbid_external=True)
    except Exception:  # noqa: BLE001 - XML ilegível: segue pelo registro, com a origem dita
        return None


def _t(el, path: str) -> str | None:  # noqa: ANN001
    if el is None:
        return None
    node = el.find("/".join(NS + p for p in path.split("/")))
    return node.text.strip() if node is not None and node.text and node.text.strip() else None


def _f(el, path: str):  # noqa: ANN001, ANN202
    return None if el is None else el.find("/".join(NS + p for p in path.split("/")))


def documento(s: Session, company: CompanyInfo, document_id: str, environment: str) -> dict:
    doc = get_document(s, company.id, document_id)
    if environment not in company.readable_environments() or doc.environment != environment:
        raise DomainError(409, "SOURCE_OTHER_ENVIRONMENT", "A nota não é do ambiente em exibição. Recarregue a "
                                                            "tela no ambiente da nota.")
    fonte = {"kind": "DOCUMENT", "id": doc.id, "direction": doc.direction, "number": doc.number,
             "status": doc.status, "environment": doc.environment, "simulated": doc.simulated,
             "read_only": True}
    root = _xml(s, doc)
    inf = _f(root, "infNFSe")
    dps = _f(inf, "DPS/infDPS")
    if dps is None:
        fonte["origin"] = "RECORD"
        return _resposta(fonte, _do_registro(doc), _info_registro(doc), None)
    fonte["origin"] = "OFFICIAL_XML"
    X = "XML oficial · "
    campos: dict[str, dict] = {}
    d_compet = _t(dps, "dCompet")
    campos["data_fato_gerador"] = _campo(d_compet, "XML", X + "infDPS/dCompet (competência; a data de emissão "
                                                       "não é usada)") if d_compet else _ausente("A nota não traz "
                                                                                                  "dCompet.")
    campos["hora_fato_gerador"] = _ausente("A NFS-e não informa a hora do fato gerador: informe-a (o fuso é o do "
                                           "workspace).")
    # CST/cClassTrib: IBSCBS/valores/trib (NT 009) ou IBSCBS/valores/trib/gIBSCBS (antes). Registra o caminho lido.
    for chave, caminhos in (("nbs", ("serv/cServ/cNBS",)), ("ctribnac", ("serv/cServ/cTribNac",)),
                            ("cindop", ("IBSCBS/cIndOp",)),
                            ("cst", ("IBSCBS/valores/trib/CST", "IBSCBS/valores/trib/gIBSCBS/CST")),
                            ("cclasstrib", ("IBSCBS/valores/trib/cClassTrib", "IBSCBS/valores/trib/gIBSCBS/cClassTrib"))):
        caminho = next((c for c in caminhos if _t(dps, c)), caminhos[-1])
        v = _t(dps, caminho)
        campos[chave] = _campo(v, "XML", X + "infDPS/" + caminho) if v else _ausente(f"A nota não traz {caminho}.")
    ib = _f(inf, "IBSCBS")
    mun = _t(ib, "cLocalidadeIncid")
    campos["municipio"] = (_campo(mun, "XML", X + "infNFSe/IBSCBS/cLocalidadeIncid (local de incidência IBS/CBS)")
                           if mun else _ausente("A nota não traz o local de incidência IBS/CBS (cLocalidadeIncid)."))
    uf = _uf_de(mun)
    campos["uf"] = _campo(uf, "DERIVED", f"Dois primeiros dígitos do código IBGE {mun}.") if uf else _ausente(
        "Sem município do local da operação.")
    for chave, caminho, base in (("vserv", "valores/vServPrest/vServ", dps),
                                 ("vdescincond", "valores/vDescCondIncond/vDescIncond", dps),
                                 ("vissqn", "valores/vISSQN", inf),
                                 ("vpis", "valores/trib/tribFed/piscofins/vPis", dps),
                                 ("vcofins", "valores/trib/tribFed/piscofins/vCofins", dps)):
        v = _money(_t(base, caminho))
        onde = ("infNFSe/" if base is inf else "infDPS/") + caminho
        campos[chave] = _campo(v, "XML", X + onde) if v is not None else _ausente(
            f"A nota não traz {onde}: informe o valor (zero só se for de fato zero).")
    # Ajustes da BC do IBS/CBS por documentos: gReeRepRes (antes) ou, na NT 009, vAjusteBC/documentos (docAjusteBC
    # com tpAjusteBC) e imovel/gUnidImob/gAjusteBCLocImoveis (99.03). Os valores não são deduzidos aqui: pede-se ao
    # usuário (os tipos decidem o tratamento na calculadora).
    ree = next((g for g in (_f(dps, "IBSCBS/valores/gReeRepRes"), _f(dps, "valores/vAjusteBC/documentos"),
                            _f(dps, "IBSCBS/imovel/gUnidImob/gAjusteBCLocImoveis")) if g is not None), None)
    campos["ajustes"] = (_ausente("A nota tem documentos de ajuste da base (reembolso/repasse/ressarcimento: "
                                  "gReeRepRes; ou NT 009: vAjusteBC/documentos, gAjusteBCLocImoveis): informe os "
                                  "ajustes e seus tipos.") if ree is not None
                         else _campo([], "XML", X + "sem documentos de ajuste da base na DPS (nenhum ajuste)."))
    op = _t(dps, "prest/regTrib/opSimpNac")
    campos["opsimpnac"] = _campo(op, "XML", X + "infDPS/prest/regTrib/opSimpNac") if op else _ausente(
        "A nota não traz opSimpNac.")
    campos["regapibscbssn"] = _regime(op)
    campos["situacao"] = _situacao(campos["ctribnac"]["value"], ree is not None)
    info = _info_xml(inf, dps)
    oficiais = None
    if ib is not None:
        oficiais = {"source": "infNFSe/IBSCBS (calculado e autorizado pela Sefin)",
                    **{k: _t(ib, p) for k, p in OFICIAIS.items()}}
    return _resposta(fonte, campos, info, oficiais)


def _regime(op: str | None) -> dict:
    if op in ("1", "2"):
        return _campo(None, "DERIVED", "Não se aplica a não optante nem a MEI.")
    if op in ("3", "4"):
        return _ausente("Optante do Simples Nacional: informe o regime de apuração IBS/CBS (o regime de apuração "
                        "do ISS, regApTribSN, é outra informação e não é usado no lugar dele).")
    return _ausente("Depende da opção pelo Simples Nacional.")


def _info_xml(inf, dps) -> list[dict]:  # noqa: ANN001
    """Valores que NÃO entram na base IBS/CBS, mostrados para que ninguém os use no lugar dos componentes."""
    itens = [
        ("Desconto condicional (vDescCond)", _money(_t(dps, "valores/vDescCondIncond/vDescCond"))),
        ("Dedução/redução do ISSQN (vDR / vAjusteBCISSQN)",
         _money(_t(dps, "valores/vDedRed/vDR") or _t(dps, "valores/vAjusteBC/vAjusteBCISSQN"))),
        ("ISSQN retido? (tpRetISSQN)", _t(dps, "valores/trib/tribMun/tpRetISSQN")),
        ("IRRF retido (vRetIRRF)", _money(_t(dps, "valores/trib/tribFed/vRetIRRF"))),
        ("CSLL retida (vRetCSLL)", _money(_t(dps, "valores/trib/tribFed/vRetCSLL"))),
        ("Contribuição previdenciária retida (vRetCP)", _money(_t(dps, "valores/trib/tribFed/vRetCP"))),
        ("Total retido (vTotalRet)", _money(_t(inf, "valores/vTotalRet"))),
        ("Valor líquido (vLiq)", _money(_t(inf, "valores/vLiq"))),
        ("Local da prestação (cLocPrestacao)", _t(dps, "serv/locPrest/cLocPrestacao")),
        ("Município do prestador (emit/enderNac/cMun)", _t(inf, "emit/enderNac/cMun")),
    ]
    return [{"label": r, "value": v} for r, v in itens if v is not None]


def _do_registro(doc: Document) -> dict:
    R = "Registro da nota (sem XML oficial) · "
    ib = (doc.tax_settings or {}).get("ibs_cbs") or {}
    campos = {
        "data_fato_gerador": _campo(doc.service_date, "RECORD", R + "data de competência") if doc.service_date
        else _ausente("Sem data de competência no registro."),
        "hora_fato_gerador": _ausente("A hora do fato gerador não é registrada: informe-a."),
        "nbs": _campo(doc.nbs_code, "RECORD", R + "NBS") if doc.nbs_code else _ausente("Sem NBS no registro."),
        "ctribnac": _campo(doc.service_national_code, "RECORD", R + "cTribNac") if doc.service_national_code
        else _ausente("Sem cTribNac no registro."),
        "cindop": _campo(ib.get("operation_indicator"), "RECORD", R + "cIndOp") if ib.get("operation_indicator")
        else _ausente("Sem cIndOp no registro."),
        "cst": _campo(ib.get("cst"), "RECORD", R + "CST") if ib.get("cst") else _ausente("Sem CST no registro."),
        "cclasstrib": _campo(ib.get("class_code"), "RECORD", R + "cClassTrib") if ib.get("class_code")
        else _ausente("Sem cClassTrib no registro."),
        "municipio": _ausente("Sem XML oficial não há local de incidência IBS/CBS: informe-o."),
        "uf": _ausente("Sem município do local da operação."),
        "vserv": _campo(_money(doc.amount), "RECORD", R + "valor do serviço") if doc.amount is not None
        else _ausente("Sem valor do serviço no registro."),
        "vdescincond": _ausente("O registro não guarda o desconto incondicional: informe-o."),
        "vissqn": _campo(_money(doc.iss_amount), "RECORD", R + "ISSQN") if doc.iss_amount is not None
        else _ausente("Sem ISSQN no registro."),
        "vpis": _ausente("O registro não guarda o PIS próprio: informe-o."),
        "vcofins": _ausente("O registro não guarda a COFINS própria: informe-a."),
        "ajustes": _ausente("Sem XML oficial não há como saber se houve ajustes: informe-os."),
        "opsimpnac": _ausente("Sem XML oficial: informe a opção pelo Simples Nacional."),
        "regapibscbssn": _regime(None),
    }
    campos["situacao"] = _situacao(doc.service_national_code, False)
    return campos


def _info_registro(doc: Document) -> list[dict]:
    itens = [("Dedução/redução do ISSQN", _money(doc.deductions)), ("Total retido", _money(doc.total_retained)),
             ("Valor líquido", _money(doc.net_amount)), ("Local da prestação", doc.service_location_code)]
    return [{"label": r, "value": v} for r, v in itens if v is not None]


# --------------------------------------------------------------------------------------------- rascunho
def rascunho(s: Session, company: CompanyInfo, draft_id: str, version: int, environment: str) -> dict:
    d = get_draft(s, company, draft_id)
    if environment != company.environment or d.environment != environment:
        raise DomainError(409, "SOURCE_OTHER_ENVIRONMENT", "O rascunho não é do ambiente em exibição. Recarregue.")
    if d.version != version:
        raise DomainError(409, "DRAFT_VERSION_CHANGED", f"O rascunho está na versão {d.version}, não na {version}. "
                                                        "Recarregue para conferir a versão salva atual.")
    R = f"Rascunho, versão salva {d.version} · "
    tax = d.tax_settings or {}
    ib = tax.get("ibs_cbs") or {}
    campos: dict[str, dict] = {
        "data_fato_gerador": _campo(d.service_date, "DRAFT", R + "data de competência (dCompet)") if d.service_date
        else _ausente("O rascunho não tem data de competência (dCompet)."),
        "hora_fato_gerador": _ausente("A NFS-e não informa a hora do fato gerador: informe-a (o fuso é o do "
                                      "workspace)."),
        "nbs": _campo(d.service_nbs_code, "DRAFT", R + "NBS") if d.service_nbs_code
        else _ausente("O rascunho não tem NBS."),
        "ctribnac": _campo(d.service_national_code, "DRAFT", R + "cTribNac") if d.service_national_code
        else _ausente("O rascunho não tem cTribNac."),
        "cindop": _campo(ib.get("operation_indicator"), "DRAFT", R + "IBSCBS/cIndOp")
        if ib.get("operation_indicator") else _ausente("O rascunho não tem cIndOp."),
        "cst": _campo(ib.get("cst"), "DRAFT", R + "IBSCBS/CST") if ib.get("cst")
        else _ausente("O rascunho não tem CST IBS/CBS."),
        "cclasstrib": _campo(ib.get("class_code"), "DRAFT", R + "IBSCBS/cClassTrib") if ib.get("class_code")
        else _ausente("O rascunho não tem cClassTrib."),
        "municipio": _ausente("O local de incidência IBS/CBS é definido pela Sefin na autorização: informe-o (o "
                              "local da prestação é mostrado à parte, só como referência)."),
        "uf": _ausente("Sem município do local da operação."),
        "vserv": _campo(_money(d.amount), "DRAFT", R + "valor do serviço"),
        "vdescincond": _campo(_money(d.discount_unconditional), "DRAFT", R + "desconto incondicional")
        if d.discount_unconditional is not None else _ausente("O rascunho não informa desconto incondicional: "
                                                              "informe-o (zero se não houver)."),
        "ajustes": _campo([], "DRAFT", R + "rascunhos da plataforma não emitem reembolso/repasse (gReeRepRes)."),
    }
    resumo = retencoes.resumo(d.amount, d.discount_unconditional, d.discount_conditional, d.deductions, tax)
    iss = resumo["iss"]
    if tax.get("issqn_taxation") == "TAXABLE" and iss.get("rate_source") == "DPS_PALIQ" and iss.get("estimated_amount"):
        campos["vissqn"] = _campo(iss["estimated_amount"], "DRAFT_ESTIMATE",
                                  R + f"estimativa pela alíquota do rascunho (pAliq {iss['rate']}%); o valor oficial "
                                      "vem da Sefin.")
    else:
        campos["vissqn"] = _ausente("O ISSQN do rascunho só é conhecido na autorização: informe o valor."
                                    + (f" Estimativa pela alíquota de referência: {iss['estimated_amount']}."
                                       if iss.get("estimated_amount") else ""))
    for chave, k, rotulo in (("vpis", "pis_amount", "PIS"), ("vcofins", "cofins_amount", "COFINS")):
        v = _money(tax.get(k))
        campos[chave] = _campo(v, "DRAFT", R + f"{rotulo} (piscofins)") if v is not None else _ausente(
            f"O rascunho não informa {rotulo}: informe o valor (zero só se for de fato zero).")
    op = (company.fiscal_profile or {}).get("simples_option")
    campos["opsimpnac"] = _campo(op, "PROFILE", "Perfil fiscal do workspace (opSimpNac)") if op else _ausente(
        "O perfil fiscal não informa a opção pelo Simples Nacional.")
    campos["regapibscbssn"] = _regime(op)
    campos["situacao"] = _situacao(d.service_national_code, False)
    info = [{"label": r, "value": v} for r, v in (
        ("Desconto condicional", _money(d.discount_conditional)), ("Dedução/redução do ISSQN", _money(d.deductions)),
        ("ISSQN retido?", tax.get("iss_retention")), ("IRRF retido", _money(tax.get("irrf_withheld"))),
        ("CSLL retida", _money(tax.get("csll_withheld"))), ("INSS retido", _money(tax.get("inss_withheld"))),
        ("Local da prestação (cLocPrestacao)", d.service_location_code),
        ("Município do prestador", company.municipality_code)) if v is not None]
    fonte = {"kind": "DRAFT", "id": d.id, "version": d.version, "status": d.status, "environment": d.environment,
             "origin": "SAVED_VERSION", "read_only": True,
             "editable": False}
    return _resposta(fonte, campos, info, None)


__all__ = ["documento", "rascunho", "Draft"]
