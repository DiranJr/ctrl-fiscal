"""XML e eventos importados pelo usuário não têm a assinatura verificada pela plataforma.

Regras:
- evento importado não muda a situação de nota recebida por fonte oficial (ADN, emissão, evento da própria
  plataforma); só de nota também importada (histórico trazido de outro sistema);
- nota ou evento importado nunca bloqueia a versão oficial posterior com a mesma chave/Id: a oficial substitui o
  registro importado.
Tudo local (ingestão ADN chamada no domínio, sem rede); nenhum dado real.
"""
from __future__ import annotations

from datetime import datetime, timezone

from conftest import SP

F = "/api/fiscal/v1/companies"
EVT = "e101101"


def _nota(world, v_serv: str = "300.00", number: int = 777):  # noqa: ANN001, ANN202
    from nfse_api.providers.mock_data import cnpj_dv, mock_access_key, nfse_xml

    prest = (cnpj_dv("700000000001"), "Fornecedor Oficial")
    key = mock_access_key(prest[0], number, datetime(2026, 10, 1, tzinfo=timezone.utc), str(number))
    xml = nfse_xml(key=key, number=number, prest=prest, toma=(world["a_cnpj"], "Empresa A"), interm=None,
                   description="Serviço", v_serv=v_serv, issued_at=datetime(2026, 10, 1, 10, tzinfo=SP),
                   competence_day="2026-10-01")
    return key, xml


def _nota_com_chave(world, key: str, v_serv: str) -> bytes:  # noqa: ANN001
    """XML 'forjado': mesma chave da oficial, conteúdo diferente."""
    from nfse_api.providers.mock_data import cnpj_dv, nfse_xml

    return nfse_xml(key=key, number=777, prest=(cnpj_dv("700000000001"), "Fornecedor Oficial"),
                    toma=(world["a_cnpj"], "Empresa A"), interm=None, description="Serviço alterado", v_serv=v_serv,
                    issued_at=datetime(2026, 10, 1, 10, tzinfo=SP), competence_day="2026-10-01")


def _cancelamento(key: str) -> bytes:
    from nfse_api.providers.mock_data import cancel_event_xml

    return cancel_event_xml(key, "70000000000191", datetime(2026, 10, 2, 9, tzinfo=SP))


def _importar(stack, world, files) -> dict:  # noqa: ANN001
    r = stack.fiscal.post(f"{F}/{world['a']}/documents/import", headers=world["ha"],
                          files=[("files", (n, d, "application/octet-stream")) for n, d in files])
    assert r.status_code == 202, r.text
    stack.worker().run_jobs()
    return stack.fiscal.get(f"{F}/{world['a']}/jobs/{r.json()['job_id']}", headers=world["ha"]).json()


def _oficial(stack, world, raw: bytes):  # noqa: ANN001, ANN202
    """Ingestão pela fonte oficial (ADN), como a sincronização faz."""
    from ctrl_fiscal.clients import CompanyInfo
    from ctrl_fiscal.domain.ingest import ingest_xml
    from ctrl_fiscal.nfse_xml import Limits

    company = CompanyInfo(id=world["a"], name="Empresa A", cnpj=world["a_cnpj"], timezone="America/Sao_Paulo",
                          environment="mock", municipality_code=None)
    with stack.fiscal_sessions() as s, s.begin():
        return ingest_xml(s, company=company, environment="mock", raw=raw, source="ADN", simulated=False,
                          now=stack.clock.now(), limits=Limits())


def _doc(stack, world, key: str) -> dict:  # noqa: ANN001
    items = stack.fiscal.get(f"{F}/{world['a']}/documents", headers=world["ha"], params={"query": key}).json()["items"]
    assert len(items) == 1, items
    return stack.fiscal.get(f"{F}/{world['a']}/documents/{items[0]['id']}", headers=world["ha"]).json()


def _eventos(stack, key: str) -> list:  # noqa: ANN001
    from sqlalchemy import select

    from ctrl_fiscal.models import DocumentEvent

    with stack.fiscal_sessions() as s:
        return [(e.source, e.cancels_document, e.document_id is not None)
                for e in s.scalars(select(DocumentEvent).where(DocumentEvent.access_key == key)).all()]


def test_evento_importado_nao_cancela_nota_oficial_nem_bloqueia_o_evento_oficial(stack, world):
    key, xml = _nota(world)
    assert _oficial(stack, world, xml).outcome == "CREATED"
    job = _importar(stack, world, [("cancelamento.xml", _cancelamento(key))])
    doc = _doc(stack, world, key)
    assert doc["status"] == "AUTHORIZED", doc
    assert any(e["code"] == "EVENT_NOT_APPLIED_UNVERIFIED" for e in job["errors"]), job
    res = _oficial(stack, world, _cancelamento(key))  # o evento oficial com o mesmo Id chega depois
    assert res.outcome == "EVENT_CREATED", res
    assert _doc(stack, world, key)["status"] == "CANCELLED"
    assert _eventos(stack, key) == [("ADN", True, True)]  # o registro importado foi substituído pelo oficial


def test_nota_importada_nao_bloqueia_a_nota_oficial_com_a_mesma_chave(stack, world):
    key, oficial = _nota(world, v_serv="300.00")
    job = _importar(stack, world, [("forjada.xml", _nota_com_chave(world, key, "9999.00"))])
    assert job["result"]["created"] == 1
    assert _doc(stack, world, key)["amount"] == "9999.00"
    res = _oficial(stack, world, oficial)
    assert res.outcome == "CREATED" and res.document_id, res
    doc = _doc(stack, world, key)
    assert doc["amount"] == "300.00" and doc["source"] == "ADN", doc
    xml = stack.fiscal.get(f"{F}/{world['a']}/documents/{doc['id']}/xml", headers=world["ha"])
    assert xml.status_code == 200 and xml.content == oficial
    again = _importar(stack, world, [("forjada-de-novo.xml", _nota_com_chave(world, key, "1.00"))])
    assert again["result"]["duplicates"] == 1  # importação nunca sobrescreve a oficial
    assert _doc(stack, world, key)["amount"] == "300.00"


def test_evento_importado_antes_da_nota_oficial_nao_a_cancela(stack, world):
    key, xml = _nota(world)
    _importar(stack, world, [("cancelamento.xml", _cancelamento(key))])
    assert _oficial(stack, world, xml).outcome == "CREATED"
    assert _doc(stack, world, key)["status"] == "AUTHORIZED"


def test_historico_importado_continua_com_cancelamento_importado(stack, world):
    key, xml = _nota(world)
    job = _importar(stack, world, [("nota.xml", xml), ("cancelamento.xml", _cancelamento(key))])
    assert job["result"]["created"] == 1 and job["result"]["events"] == 1, job
    assert _doc(stack, world, key)["status"] == "CANCELLED"


def test_nota_oficial_substitui_importada_cancelada_por_evento_importado(stack, world):
    key, xml = _nota(world)
    _importar(stack, world, [("nota.xml", _nota_com_chave(world, key, "300.00")), ("cancel.xml", _cancelamento(key))])
    assert _doc(stack, world, key)["status"] == "CANCELLED"
    _oficial(stack, world, xml)
    doc = _doc(stack, world, key)
    assert doc["status"] == "AUTHORIZED" and doc["source"] == "ADN", doc  # só eventos oficiais valem para a oficial
    _oficial(stack, world, _cancelamento(key))
    assert _doc(stack, world, key)["status"] == "CANCELLED"
