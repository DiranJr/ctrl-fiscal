"""NFS-e autorizada cujo XML oficial o parser da plataforma não consegue ler.

A autorização é um fato da Sefin: não pode ser perdida nem gerar reenvio ou laço de reconciliação porque o leitor de
XML da plataforma recusou o conteúdo (leiaute novo, campo fora do padrão). O item fica AUTHORIZED, o XML original é
guardado como veio e o diagnóstico fica registrado. Sefin simulada (FakeGov); nenhuma transmissão real.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import json

import httpx
from lxml import etree
from sqlalchemy import select

from test_official_integration import (  # noqa: F401 - fixtures
    F, NS, batch_items, gov, official_draft, ostack, real, schedule_now,
)


def _ilegivel(xml: bytes) -> bytes:
    """XML bem formado, mas com vLiq fora do padrão decimal: o parser da plataforma recusa (INVALID_DECIMAL)."""
    root = etree.fromstring(xml)
    root.find(f".//{NS}vLiq").text = "1.500,00"
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8")


def _sefin_devolve_xml_ilegivel(gov, monkeypatch):  # noqa: ANN001, ANN202
    original = gov._post_nfse
    guardados: list[bytes] = []

    def post(req):  # noqa: ANN001, ANN202
        r = original(req)
        for dps_id, (key, xml) in list(gov.accepted.items()):
            if xml not in guardados:
                ruim = _ilegivel(xml)
                guardados.append(ruim)
                gov.accepted[dps_id] = (key, ruim)
        if r.status_code != 201:
            return r
        body = json.loads(r.content)
        key = body["chaveAcesso"]
        ruim = next(x for k, x in gov.accepted.values() if k == key)
        body["nfseXmlGZipB64"] = base64.b64encode(gzip.compress(ruim)).decode()
        return httpx.Response(201, json=body)

    monkeypatch.setattr(gov, "_post_nfse", post)
    return guardados


def _documentos(ostack, real) -> list[dict]:  # noqa: ANN001
    return ostack.fiscal.get(f"{F}/{real['id']}/documents", headers=real["h"],
                             params={"direction": "ISSUED", "environment": "restricted"}).json()["items"]


def _blobs_com(ostack, conteudo: bytes) -> int:  # noqa: ANN001
    from ctrl_fiscal.models import StoredBlob

    sha = hashlib.sha256(conteudo).hexdigest()
    with ostack.fiscal_sessions() as s:
        return len(s.scalars(select(StoredBlob).where(StoredBlob.sha256 == sha)).all())


def _confere_autorizacao_preservada(ostack, real, gov, b, ruim: bytes) -> dict:  # noqa: ANN001
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AUTHORIZED" and item["document_id"], item
    assert item["result"]["access_key"]
    diag = item["result"]["official_xml"]
    assert diag["status"] == "UNPARSED" and diag["code"] == "INVALID_DECIMAL", diag
    assert diag["sha256"] == hashlib.sha256(ruim).hexdigest()
    assert _blobs_com(ostack, ruim) == 1  # XML original guardado como veio (uma vez só)
    docs = _documentos(ostack, real)
    assert [d["access_key"] for d in docs] == [item["result"]["access_key"]]
    doc = ostack.fiscal.get(f"{F}/{real['id']}/documents/{docs[0]['id']}", headers=real["h"]).json()
    assert doc["status"] == "AUTHORIZED"
    assert any(h["code"] == "OFFICIAL_XML_UNPARSED" for h in doc["review_hints"]), doc["review_hints"]
    assert doc["xml_available"] is False  # nada passa a ler o XML ilegível como se fosse válido
    assert len(gov.posts()) == 1  # nenhum reenvio
    return item


def test_autorizacao_com_xml_ilegivel_e_preservada_sem_reenvio(ostack, real, gov, monkeypatch):
    guardados = _sefin_devolve_xml_ilegivel(gov, monkeypatch)
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    _confere_autorizacao_preservada(ostack, real, gov, b, guardados[0])
    rascunho = ostack.fiscal.get(f"{F}/{real['id']}/drafts/{d['id']}", headers=real["h"]).json()
    assert rascunho["status"] == "AUTHORIZED"
    chamadas = len(gov.calls)
    ostack.clock.advance(minutes=30)
    w.run_emissions()
    w.run_emissions()
    assert len(gov.calls) == chamadas  # item final: nenhuma nova consulta (sem laço)


def test_reconciliacao_com_xml_ilegivel_nao_entra_em_laco(ostack, real, gov, monkeypatch):
    gov.sefin_plan = ["500_after_accept"]  # autorizada, mas a resposta se perdeu
    guardados = _sefin_devolve_xml_ilegivel(gov, monkeypatch)
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    ostack.clock.advance(minutes=2)
    w.run_emissions()  # reconcilia: encontra a nota, com o XML que a plataforma não lê
    _confere_autorizacao_preservada(ostack, real, gov, b, guardados[0])
    chamadas = len(gov.calls)
    for _ in range(3):
        ostack.clock.advance(minutes=30)
        w.run_emissions()
    assert len(gov.calls) == chamadas
