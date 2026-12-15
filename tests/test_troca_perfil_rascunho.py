"""Troca do perfil de serviço de um rascunho (PATCH service_profile_id).

Cobre: troca logo após criar e depois de reabrir; rascunho reaproveitado de nota anterior (perfil da operação
vinculado automaticamente); perfil inativo, de outro workspace, sem permissão e com versão antiga recusados sem alterar
nada; salvar sem trocar preserva a versão vinculada e reaplicar o mesmo perfil registra a vigente; perfil incompatível
aceito, mas apontado na nova validação; validação anterior invalidada; tomador e demais dados preservados; auditoria
da troca; restrições de fila (agendado só depois de retirar da fila; em processamento ou com envio incerto, nunca).
Dados fictícios; governo simulado, sem rede."""
from __future__ import annotations

from sqlalchemy import select

from test_official_integration import (  # noqa: F401  (fixtures)
    C as C_OFF, F as F_OFF, gov, official_draft, ostack, real, schedule_now,
)
from test_referencia_operacao import C, F, aprovar, importar, nota, patch, referencia, validar

IBS = {"operation_indicator": "100301", "cst": "000", "class_code": "000001"}
P1 = {"name": "P1 Supressão vegetal (fictício)", "national_code": "071601", "nbs_code": "101032000",
      "issqn_taxation": "TAXABLE", "description": "Supressão vegetal fictícia", "ibs_cbs": IBS}
P2 = {"name": "P2 Desenvolvimento (fictício)", "national_code": "010101", "nbs_code": "115021000",
      "issqn_taxation": "TAXABLE", "description": "Desenvolvimento fictício", "ibs_cbs": IBS}
P3 = {"name": "P3 Obra (fictício)", "national_code": "070201", "nbs_code": "114052200", "issqn_taxation": "TAXABLE",
      "description": "Obra fictícia", "ibs_cbs": IBS}


def perfil(core, cid: str, h, corpo: dict, *, aprovado: bool = True, base: str = C) -> dict:  # noqa: ANN001
    r = core.post(f"{base}/{cid}/service-profiles", headers=h, json=corpo)
    assert r.status_code == 201, r.text
    p = r.json()
    if aprovado:
        r = core.post(f"{base}/{cid}/service-profiles/{p['id']}/approve", headers=h,
                      json={"expected_version": p["version"], "valid_from": "2026-01-01"})
        assert r.status_code == 200, r.text
        p = r.json()
    return p


def servico(p: dict, **extra) -> dict:  # noqa: ANN003
    return {"national_code": p["national_code"], "nbs_code": p["nbs_code"], "description": p["description"], **extra}


def rascunho(stack, world, p: dict | None = None) -> dict:  # noqa: ANN001
    body = {"customer_id": world["customer"], "competence": "2026-10", "service_date": "2026-10-01",
            "amount": "1500.00", "service": servico(P1) if p is None else servico(p),
            "tax_settings": {"issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED", "ibs_cbs": IBS}}
    if p is not None:
        body["service_profile_id"] = p["id"]
    r = stack.fiscal.post(f"{F}/{world['a']}/drafts", headers=world["ha"], json=body)
    assert r.status_code == 201, r.text
    return r.json()


def get(stack, world, d: dict) -> dict:  # noqa: ANN001
    return stack.fiscal.get(f"{F}/{world['a']}/drafts/{d['id']}", headers=world["ha"]).json()


def eventos(stack, did: str) -> list[dict]:  # noqa: ANN001
    from ctrl_fiscal.models import AuditEvent

    with stack.fiscal_sessions() as s:
        return sorted((e.details for e in s.scalars(select(AuditEvent).where(
            AuditEvent.target_id == did, AuditEvent.action == "draft.service_profile_changed")).all()),
                      key=lambda e: e["draft_version"])


def test_troca_logo_apos_criar_e_depois_de_reabrir(stack, world):
    p1 = perfil(stack.core, world["a"], world["ha"], P1)
    p2 = perfil(stack.core, world["a"], world["ha"], P2)
    d = rascunho(stack, world, p1)
    assert (d["service_profile_id"], d["service_profile_version"]) == (p1["id"], p1["version"])
    validar(stack, world["a"], world["ha"], d["id"])
    d = get(stack, world, d)
    assert d["validation"]["validated_version"] == d["version"]
    # troca logo após criar: perfil e códigos do novo serviço; tomador e valores intactos
    d2 = patch(stack, world["a"], world["ha"], d, service_profile_id=p2["id"], service=servico(p2))
    assert (d2["service_profile_id"], d2["service_profile_version"]) == (p2["id"], p2["version"])
    assert (d2["service"]["national_code"], d2["service"]["nbs_code"]) == ("010101", "115021000")
    assert d2["customer_id"] == d["customer_id"] and d2["amount"] == "1500.00" and d2["service_date"] == "2026-10-01"
    assert d2["validation"]["status"] == "NOT_VALIDATED" and d2["issues"] == []  # validação anterior descartada
    assert d2["version"] == d["version"] + 1
    # reabrir: o servidor devolve o perfil novo; trocar de novo depois de reabrir
    reaberto = get(stack, world, d2)
    assert reaberto["service_profile_id"] == p2["id"]
    d3 = patch(stack, world["a"], world["ha"], reaberto, service_profile_id=p1["id"], service=servico(p1))
    assert get(stack, world, d3)["service_profile_id"] == p1["id"]
    # desvincular (null) mantém os dados do serviço
    d4 = patch(stack, world["a"], world["ha"], d3, service_profile_id=None)
    assert d4["service_profile_id"] is None and d4["service_profile_version"] is None
    assert d4["service"]["national_code"] == "071601"
    ev = eventos(stack, d["id"])
    assert [(e["from"]["id"], e["to"]["id"]) for e in ev] == [(p1["id"], p2["id"]), (p2["id"], p1["id"]),
                                                              (p1["id"], None)]
    assert ev[0]["to"]["version"] == p2["version"] and ev[0]["draft_version"] == d2["version"]


def test_rascunho_reaproveitado_de_nota_troca_o_perfil_da_operacao(stack, world):
    p2 = perfil(stack.core, world["a"], world["ha"], P2)
    importar(stack, world["a"], world["ha"], nota(world["a_cnpj"], 811), "n811.xml")
    r = referencia(stack, world, 811)
    assert r.status_code == 201, r.text
    d = r.json()
    op = d["origin"]["operation"]
    assert d["service_profile_id"] == op["profile_id"] and op["profile_status"] == "PENDING_REVIEW"
    antes = validar(stack, world["a"], world["ha"], d["id"])
    assert "SERVICE_PROFILE_NOT_APPROVED" in antes  # perfil da operação ainda pendente de revisão
    d = get(stack, world, d)
    d2 = patch(stack, world["a"], world["ha"], d, service_profile_id=p2["id"], service=servico(p2))
    assert d2["service_profile_id"] == p2["id"]
    reaberto = get(stack, world, d2)
    assert reaberto["service_profile_id"] == p2["id"] and reaberto["service"]["national_code"] == "010101"
    # tomador, valores, retenções e a origem (nota de referência e operação resolvida) preservados
    assert reaberto["customer_id"] == d["customer_id"] and reaberto["amount"] == d["amount"]
    assert reaberto["tax_settings"]["iss_retention"] == d["tax_settings"]["iss_retention"]
    assert reaberto["origin"]["document"]["number"] == "811" and reaberto["origin"]["operation"] == op
    depois = validar(stack, world["a"], world["ha"], d["id"])
    assert "SERVICE_PROFILE_NOT_APPROVED" not in depois and "OPERATION_VARIANT" not in depois
    # o CST PIS/COFINS da nota ficou e o P2 não o define: a nova validação aponta (nada é limpo pelo servidor)
    assert "CST do PIS/COFINS" in depois["SERVICE_PROFILE_DIVERGENT"]["message"]
    # o painel limpa o que vinha do perfil anterior e o novo não define (trocaPerfil): sem divergência
    patch(stack, world["a"], world["ha"], get(stack, world, d2), tax_settings={"pis_cofins_cst": None})
    assert "SERVICE_PROFILE_DIVERGENT" not in validar(stack, world["a"], world["ha"], d["id"])


def test_salvar_sem_trocar_preserva_a_versao_e_reaplicar_registra_a_vigente(stack, world):
    p1 = perfil(stack.core, world["a"], world["ha"], P1)
    d = rascunho(stack, world, p1)
    r = stack.core.patch(f"{C}/{world['a']}/service-profiles/{p1['id']}", headers=world["ha"],
                         json={"expected_version": p1["version"], "description": "Supressão vegetal (revisada)"})
    assert r.status_code == 200, r.text
    vigente = r.json()["version"]
    assert vigente > p1["version"]
    # salvar outros campos (o painel não envia o perfil quando ele não muda): versão vinculada e aviso preservados
    d2 = patch(stack, world["a"], world["ha"], d, amount="1600.00")
    assert d2["service_profile_version"] == p1["version"]
    assert "SERVICE_PROFILE_CHANGED" in validar(stack, world["a"], world["ha"], d["id"])
    # reaplicar o mesmo perfil (pedido explícito) registra a versão vigente; não é troca
    d3 = patch(stack, world["a"], world["ha"], get(stack, world, d2), service_profile_id=p1["id"])
    assert d3["service_profile_version"] == vigente
    assert "SERVICE_PROFILE_CHANGED" not in validar(stack, world["a"], world["ha"], d["id"])
    assert eventos(stack, d["id"]) == []


def test_perfil_incompativel_aceito_e_apontado_na_validacao(ostack, real):
    """Regras da DPS (grupo obra obrigatório, E0370) valem nos ambientes oficiais: Produção Restrita simulada."""
    p1 = perfil(ostack.core, real["id"], real["h"], {**P1, "municipal_code": "001"}, base=C_OFF)
    p3 = perfil(ostack.core, real["id"], real["h"], P3, base=C_OFF)
    url = f"{F_OFF}/{real['id']}/drafts"

    def validar_off(did: str) -> dict:
        v = ostack.fiscal.post(f"{url}/{did}/validate", headers=real["h"])
        assert v.status_code == 200, v.text
        return {i["code"]: i for i in v.json()["issues"]}

    def patch_off(d: dict, **campos) -> dict:  # noqa: ANN003
        r = ostack.fiscal.patch(f"{url}/{d['id']}", headers=real["h"],
                                json={"expected_version": d["version"], **campos})
        assert r.status_code == 200, r.text
        return r.json()

    d = official_draft(ostack, real, service_profile_id=p1["id"])
    assert "OBRA_REQUIRED" not in validar_off(d["id"])
    # só o vínculo (códigos não trocados): a validação aponta a divergência entre rascunho e perfil
    d = patch_off(ostack.fiscal.get(f"{url}/{d['id']}", headers=real["h"]).json(), service_profile_id=p3["id"])
    assert "SERVICE_PROFILE_DIVERGENT" in validar_off(d["id"])
    # códigos do perfil de obra sem o grupo obra: a nova validação exige a obra (E0370)
    d = patch_off(ostack.fiscal.get(f"{url}/{d['id']}", headers=real["h"]).json(),
                  service=servico(P3, municipal_code=None), tax_settings={"ibs_cbs": IBS})
    issues = validar_off(d["id"])
    assert "OBRA_REQUIRED" in issues and "SERVICE_PROFILE_DIVERGENT" not in issues


def test_troca_recusada_sem_alterar_nada(stack, world):
    p1 = perfil(stack.core, world["a"], world["ha"], P1)
    p2 = perfil(stack.core, world["a"], world["ha"], P2)
    inativo = perfil(stack.core, world["a"], world["ha"], {**P2, "name": "P2 inativo (fictício)"})
    r = stack.core.post(f"{C}/{world['a']}/service-profiles/{inativo['id']}/inactivate", headers=world["ha"],
                        json={"expected_version": inativo["version"]})
    assert r.status_code == 200, r.text
    outro = perfil(stack.core, world["b"], world["hb"], P2)
    d = rascunho(stack, world, p1)
    url = f"{F}/{world['a']}/drafts/{d['id']}"
    v = d["version"]
    casos = [  # (cabeçalhos, versão esperada, perfil, situação HTTP, código)
        (world["ha"], v, inativo["id"], 422, "SERVICE_PROFILE_INACTIVE"),
        (world["ha"], v, outro["id"], 422, "SERVICE_PROFILE_NOT_FOUND"),  # perfil de outro workspace
        (world["ha"], v + 5, p2["id"], 409, "VERSION_CONFLICT"),
        (world["hr"], v, p2["id"], 403, None),  # só leitura
        (world["hb"], v, p2["id"], 403, None),  # usuário de outro workspace
    ]
    for h, versao, pid, status, code in casos:
        body = {"expected_version": versao, "service_profile_id": pid}
        r = stack.fiscal.patch(url, headers=h, json={**body, "service": servico(P2), "amount": "9.99"})
        assert r.status_code == status, (body, r.text)
        if code:
            assert r.json()["code"] == code, r.text
    atual = get(stack, world, d)
    assert atual["version"] == d["version"] and atual["service_profile_id"] == p1["id"]
    assert atual["service"]["national_code"] == "071601" and atual["amount"] == "1500.00"
    assert eventos(stack, d["id"]) == []
    # criar já com perfil inativo também é recusado
    r = stack.fiscal.post(f"{F}/{world['a']}/drafts", headers=world["ha"], json={
        "customer_id": world["customer"], "competence": "2026-10", "amount": "10.00",
        "service_profile_id": inativo["id"],
        "service": servico(P2), "tax_settings": {"issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED"}})
    assert r.status_code == 422 and r.json()["code"] == "SERVICE_PROFILE_INACTIVE"


def test_restricoes_de_fila(ostack, real, gov):
    from ctrl_fiscal.domain import emission

    corpo = {**P1, "municipal_code": "001"}
    p1 = perfil(ostack.core, real["id"], real["h"], corpo, base=C_OFF)
    p2 = perfil(ostack.core, real["id"], real["h"], {**P2, "name": "P2 (fila)"}, base=C_OFF)
    url = f"{F_OFF}/{real['id']}/drafts"

    def troca(d: dict):  # noqa: ANN202
        return ostack.fiscal.patch(f"{url}/{d['id']}", headers=real["h"],
                                   json={"expected_version": d["version"], "service_profile_id": p2["id"]})

    def atual(d: dict) -> dict:
        return ostack.fiscal.get(f"{url}/{d['id']}", headers=real["h"]).json()

    # agendado: recusado até retirar da fila pelo fluxo existente; depois da retirada a troca é aceita
    d = official_draft(ostack, real, service_profile_id=p1["id"])
    schedule_now(ostack, real, [d], minutes=60)
    cur = atual(d)
    assert cur["status"] == "SCHEDULED"
    r = troca(cur)
    assert r.status_code == 409 and r.json()["code"] == "DRAFT_LOCKED" and "Retire-o da fila" in r.json()["detail"]
    w = ostack.fiscal.post(f"{url}/{d['id']}/withdraw", headers=real["h"], json={"expected_version": cur["version"]})
    assert w.status_code == 200, w.text
    r = troca(w.json())
    assert r.status_code == 200 and r.json()["service_profile_id"] == p2["id"]

    # em processamento e com envio incerto: nunca (nem retirada)
    d = official_draft(ostack, real, service_profile_id=p1["id"])
    schedule_now(ostack, real, [d])
    wk = ostack.worker()
    leased = emission.acquire_items(wk.sessions, ostack.clock, "w1", limit=5, lease_seconds=60, max_in_flight=10,
                                    series="1")
    cur = atual(d)
    assert cur["status"] == "PROCESSING"
    assert troca(cur).status_code == 409
    gov.sefin_plan = ["500_after_accept"]
    emission.process_item(wk.sessions, wk.nfse, ostack.clock, "w1", leased[0])
    cur = atual(d)
    assert cur["status"] == "AWAITING_CONFIRMATION"
    r = troca(cur)
    assert r.status_code == 409 and r.json()["code"] == "DRAFT_LOCKED"
    assert atual(d)["service_profile_id"] == p1["id"]


EXTRAS = {"obra_cib": "AB12345X", "obra_property_registration": "IPTU-FICT-77",
          "additional_info": {"technical_doc": "ART FICT 1234", "document_reference": "Contrato fictício 15/2026",
                              "order_number": "PED-FICT-77", "order_items": ["1", "2"], "notes": "Observação fictícia"}}


def test_reedicao_preserva_cib_inscricao_e_infocompl(stack, world):
    """Campos que o painel descartava: gravados na criação e mantidos em cada reedição (editor reenviando o que
    carregou, edição de outro campo, serviço sem esses campos, troca de perfil); só null os remove."""
    p1 = perfil(stack.core, world["a"], world["ha"], P1)
    p3 = perfil(stack.core, world["a"], world["ha"], P3)
    r = stack.fiscal.post(f"{F}/{world['a']}/drafts", headers=world["ha"], json={
        "customer_id": world["customer"], "competence": "2026-10", "service_date": "2026-10-01", "amount": "1500.00",
        "service_profile_id": p3["id"], "service": servico(p3, **EXTRAS),
        "tax_settings": {"issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED", "ibs_cbs": IBS}})
    assert r.status_code == 201, r.text
    d = r.json()

    def extras(x: dict) -> dict:
        return {k: x["service"][k] for k in EXTRAS}

    assert extras(get(stack, world, d)) == EXTRAS
    # 1ª reedição: o editor reenvia o que carregou (e muda a descrição)
    d = patch(stack, world["a"], world["ha"], d, service=servico(p3, description="Obra fictícia revisada", **extras(d)))
    assert extras(get(stack, world, d)) == EXTRAS
    # 2ª reedição: só outro campo (valor), sem o grupo serviço
    d = patch(stack, world["a"], world["ha"], d, amount="1800.00")
    assert extras(get(stack, world, d)) == EXTRAS
    # serviço enviado sem esses campos: ausente = mantém
    d = patch(stack, world["a"], world["ha"], d, service=servico(p3))
    assert extras(get(stack, world, d)) == EXTRAS
    # troca de perfil (P3 → P1, ainda obra 07.xx) com o editor reenviando os campos carregados
    d = patch(stack, world["a"], world["ha"], d, service_profile_id=p1["id"], service=servico(p1, **extras(d)))
    reaberto = get(stack, world, d)
    assert reaberto["service_profile_id"] == p1["id"] and extras(reaberto) == EXTRAS
    assert reaberto["amount"] == "1800.00" and reaberto["customer_id"] == world["customer"]
    # null remove só o que foi pedido
    d = patch(stack, world["a"], world["ha"], reaberto, service={**servico(p1), "additional_info": None})
    final = get(stack, world, d)
    assert final["service"]["additional_info"] is None
    assert (final["service"]["obra_cib"], final["service"]["obra_property_registration"]) == ("AB12345X", "IPTU-FICT-77")
