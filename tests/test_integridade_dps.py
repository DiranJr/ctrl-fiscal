"""Integridade da emissão quando a consulta encontra uma NFS-e para o Id DPS deste envio.

O mesmo Id DPS (município, CNPJ, série, número) pode já ter sido usado por outro emissor do CNPJ (outro sistema,
numeração reiniciada, banco restaurado). A nota encontrada só pode virar o resultado deste rascunho se a DPS embutida
nela corresponder à operação enviada. Sefin simulada (FakeGov); nenhuma transmissão real.
"""
from __future__ import annotations

import httpx

from conftest import cnpj
from test_official_integration import (  # noqa: F401 - fixtures
    F, MUN, batch_items, gov, official_draft, ostack, real, schedule_now,
)


def _nota_de_outra_operacao(prest: str, numero: int) -> tuple[str, bytes]:
    """NFS-e de OUTRO emissor do mesmo CNPJ: mesmo Id DPS, tomador e valor diferentes."""
    from datetime import datetime

    from nfse_api.providers.mock_data import mock_access_key, nfse_xml

    from conftest import SP

    quando = datetime(2026, 9, 2, 9, 0, tzinfo=SP)
    chave = mock_access_key(prest, numero, quando, "outro-emissor")
    return chave, nfse_xml(key=chave, number=numero, prest=(prest, "EMPRESA OFICIAL TESTE"),
                           toma=(cnpj("998877660001"), "OUTRO TOMADOR"), interm=None,
                           description="Serviço emitido por outro sistema", v_serv="87.00", issued_at=quando,
                           competence_day="2026-09-02")


def _dps_id(real) -> str:  # noqa: ANN001
    from ctrl_fiscal.domain.emission import build_dps_id

    return build_dps_id(MUN, real["cnpj"], "1", 1)  # primeira DPS da série 1


def _documentos(ostack, real) -> list[dict]:  # noqa: ANN001
    return ostack.fiscal.get(f"{F}/{real['id']}/documents", headers=real["h"],
                             params={"direction": "ISSUED", "environment": "restricted"}).json()["items"]


def test_recusa_por_dps_existente_de_outra_operacao_nao_vincula_a_nota(ostack, real, gov):
    chave, xml = _nota_de_outra_operacao(real["cnpj"], 1)
    gov.accepted[_dps_id(real)] = (chave, xml)
    gov.sefin_plan = ["400"]  # a Sefin recusa: o Id DPS já existe
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    ostack.worker().run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "REJECTED", item
    codes = [e["code"] for e in item["result"]["errors"]]
    assert codes[0] == "DPS_ID_IN_USE_OTHER_OPERATION" and "E0312" in codes  # diagnóstico + recusa oficial
    assert "tomador" in item["result"]["errors"][0]["message"] and chave in item["result"]["errors"][0]["message"]
    assert item.get("document_id") is None
    assert all(doc["access_key"] != chave for doc in _documentos(ostack, real))
    rascunho = ostack.fiscal.get(f"{F}/{real['id']}/drafts/{d['id']}", headers=real["h"]).json()
    assert rascunho["status"] == "REJECTED"
    assert len(gov.posts()) == 1  # nenhum reenvio


def test_reconciliacao_apos_timeout_nao_vincula_nota_de_outra_operacao(ostack, real, gov, monkeypatch):
    chave, xml = _nota_de_outra_operacao(real["cnpj"], 1)
    gov.accepted[_dps_id(real)] = (chave, xml)
    monkeypatch.setattr(gov, "_post_nfse", lambda req: httpx.Response(500, json={}))  # retorno perdido
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    assert batch_items(ostack, real, b["batch_id"])[0]["status"] == "AWAITING_CONFIRMATION"
    ostack.clock.advance(minutes=2)
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "REJECTED" and item["result"]["errors"][0]["code"] == "DPS_ID_IN_USE_OTHER_OPERATION", item
    assert item.get("document_id") is None
    assert all(doc["access_key"] != chave for doc in _documentos(ostack, real))
    assert len(gov.posts()) == 1  # a reconciliação nunca reenvia


def test_nota_encontrada_sem_xml_nao_e_vinculada_ate_conferir(ostack, real, gov, monkeypatch):
    gov.sefin_plan = ["500_after_accept"]  # a NOSSA nota foi autorizada, mas a resposta se perdeu
    original = gov._handle
    xml_fora = {"ativo": True}

    def sem_xml(service, req):  # noqa: ANN001, ANN202
        if service == "sefin" and req.method == "GET" and req.url.path.startswith("/SefinNacional/nfse/") \
                and xml_fora["ativo"]:
            gov.calls.append((service, req.method, req.url.host, req.url.path, ""))
            return httpx.Response(503, json={})
        return original(service, req)

    monkeypatch.setattr(gov, "_handle", sem_xml)
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    ostack.clock.advance(minutes=2)
    w.run_emissions()  # DPS encontrada, XML indisponível: não vincula
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AWAITING_CONFIRMATION" and item.get("document_id") is None, item
    assert item["last_error"]["code"] == "CORRESPONDENCE_NO_XML", item
    assert _documentos(ostack, real) == []
    xml_fora["ativo"] = False
    ostack.clock.advance(minutes=10)
    w.run_emissions()  # XML disponível e correspondente: autoriza
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AUTHORIZED" and item["document_id"], item
    assert len(gov.posts()) == 1


def test_conector_sem_o_pedido_nao_vincula_nota_oficial_encontrada():
    """GET de reconciliação sem o pedido (worker antigo): não há como conferir, então não vincula."""
    import uuid
    from datetime import datetime, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from nfse_api.models import Base, Submission
    from nfse_api.providers.base import QueryOutcome
    from nfse_api.service import Connector

    agora = datetime(2026, 10, 20, tzinfo=timezone.utc)

    class Clock:
        def now(self):  # noqa: ANN202
            return agora

    class Prov:
        simulated = False

        def query_dps(self, *a):  # noqa: ANN002, ANN202
            return QueryOutcome(found=True, access_key="1" * 50, number="7", nfse_xml=b"<NFSe/>")

    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    sm = sessionmaker(eng, expire_on_commit=False)
    sid = str(uuid.uuid4())
    with sm() as s:
        s.add(Submission(id=sid, company_id="c" * 36, environment="restricted", company_cnpj="1" * 14,
                         dps_id="DPS" + "1" * 42, payload_hash="0" * 64, state="UNCERTAIN", transmissions=1,
                         simulated=False, created_at=agora, updated_at=agora))
        s.commit()
    out = Connector(sm, Clock(), {"restricted": Prov()}).get(sid, reconcile=True)
    assert out["state"] == "UNCERTAIN" and out["error"]["code"] == "CORRESPONDENCE_PENDING", out
    assert out["result"] is None and out["nfse_xml_gzip_b64"] is None
