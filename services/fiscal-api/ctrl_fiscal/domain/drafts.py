"""Rascunhos de NFS-e: criação, cópia por referência, edição com versão e validação.

A cópia NUNCA leva número, chave, protocolo, assinatura, Id DPS, estado fiscal,
agendamento ou aprovação anterior. Cliente/serviço/valores são referência
editável e a competência é revisável.
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ctrl_common import aliquota_iss, dominios
from ctrl_common.fiscal_types import is_valid_cnpj, is_valid_cpf

from ..clients import CompanyInfo, CoreClient
from ..models import BatchItem, Document, Draft
from . import itens_lote, pendencias, retencoes
from .common import DomainError, audit, money
from .regras_dps import datas_issues, dominio_issues, negocio_issues

EDITABLE_STATUSES = ("DRAFT", "REJECTED")
TAX_KEYS = (
    "issqn_taxation", "iss_retention", "iss_rate", "iss_reference_rate", "pis_cofins_retention",
    "irrf_withheld", "inss_withheld", "csll_withheld", "pis_cofins_cst", "approx_tax", "ibs_cbs",
    "pis_cofins_base", "pis_rate", "cofins_rate", "pis_amount", "cofins_amount", "immunity_type",
)
OFFICIAL_ENVS = ("restricted", "production")
# Anexo I (E0928/E0932): cIndOp de operações com imóveis exige o grupo "imovel" quando cTribNac não é um destes
# subitens de construção civil. União das listas do Anexo I 20260209 e 20261124 (NT 009): os códigos que só a NT 009
# traz (020202, 020401) só existem na tabela da NT 009 — ctrl_common/dominios.
IMOVEL_CINDOP = dominios.CINDOP_IMOVEL
CONSTRUCAO_CTRIBNAC = ("070201", "070202", "070401", "070501", "070502", "070601", "070602", "070701", "070801",
                       "071701", "071901")


def customer_snapshot(c: dict) -> dict:
    return {
        "id": c["id"], "name": c["name"], "document_type": c["document_type"], "document": c["document"],
        "email": c.get("email"), "phone": c.get("phone"), "municipal_registration": c.get("municipal_registration"),
        "municipality_code": c.get("municipality_code"), "postal_code": c.get("postal_code"),
        "address": c.get("address"), "is_active": c.get("is_active", True),
    }


def require_customer(core: CoreClient, company_id: str, customer_id: str) -> dict:
    c = core.customer(company_id, customer_id)
    if c is None:
        raise DomainError(422, "CUSTOMER_NOT_FOUND", "Cliente não encontrado nesta empresa.",
                          [{"field": "customer_id", "code": "CUSTOMER_NOT_FOUND", "message": "Cliente inexistente."}])
    return c


def create_draft(
    s: Session, *, company: CompanyInfo, user_id: str, customer: dict, data: dict, now: datetime,
    source_document_id: str | None = None, trace_id: str | None = None, origin: dict | None = None,
) -> Draft:
    d = Draft(
        origin=origin or {"kind": "manual"},
        company_id=company.id,
        environment=company.environment,
        customer_id=customer["id"],
        customer_snapshot=customer_snapshot(customer),
        source_document_id=source_document_id,
        status="DRAFT",
        version=1,
        competence=data["competence"],
        service_date=str(data["service_date"]) if data.get("service_date") else None,
        service_national_code=data.get("service", {}).get("national_code"),
        service_municipal_code=data.get("service", {}).get("municipal_code"),
        service_nbs_code=data.get("service", {}).get("nbs_code"),
        service_location_code=data.get("service", {}).get("location_code"),
        service_obra_code=data.get("service", {}).get("obra_code"),
        service_obra_address=data.get("service", {}).get("obra_address"),
        service_extra=_extra(data.get("service") or {}),
        service_profile_id=(data.get("_service_profile") or {}).get("id"),
        service_profile_version=(data.get("_service_profile") or {}).get("version"),
        service_description=data.get("service", {}).get("description") or "",
        amount=Decimal(data["amount"]),
        deductions=Decimal(data.get("deductions") or "0.00"),
        discount_unconditional=_opt_dec(data.get("unconditional_discount")),
        discount_conditional=_opt_dec(data.get("conditional_discount")),
        tax_settings=_tax(data.get("tax_settings")),
        issues=[],
        created_by=user_id,
        created_at=now,
        updated_at=now,
    )
    s.add(d)
    s.flush()
    audit(s, now, "draft.created", company_id=company.id, actor_id=user_id, target_type="draft", target_id=d.id,
          details={"source_document_id": source_document_id}, trace_id=trace_id)
    return d


EXTRA_KEYS = ("obra_cib", "obra_property_registration", "additional_info")


def _extra(svc: dict, base: dict | None = None) -> dict | None:
    out = dict(base or {})
    for k in EXTRA_KEYS:
        if k in svc:
            out[k] = svc[k]
    out = {k: v for k, v in out.items() if v not in (None, "", {}, [])}
    return out or None


def _check_obra_choice(d: Draft) -> None:
    x = d.service_extra or {}
    if sum(bool(v) for v in (d.service_obra_code, x.get("obra_cib"), d.service_obra_address)) > 1:
        raise DomainError(422, "OBRA_CHOICE", "obra: informe cObra OU cCIB OU endereço, não mais de um.",
                          [{"field": "service.obra_address", "code": "OBRA_CHOICE", "message": "Escolha do XSD."}])


def _opt_dec(v) -> Decimal | None:  # noqa: ANN001
    return None if v in (None, "") else Decimal(str(v))


IBS_OPTIONAL_GROUPS = ("regular", "deferral", "presumed_credit", "real_estate", "recipient")


def _ibs(v: dict | None) -> dict | None:
    """Grupos condicionais ausentes não são guardados como null (o grupo só existe quando informado)."""
    if not v:
        return v
    return {k: x for k, x in v.items() if not (k in IBS_OPTIONAL_GROUPS and x in (None, {}, ""))}


def _tax(t: dict | None) -> dict:
    t = t or {}
    out = {k: t.get(k) for k in TAX_KEYS}
    out["ibs_cbs"] = _ibs(out["ibs_cbs"])
    return out


def default_competence(company: CompanyInfo, now: datetime) -> str:
    return now.astimezone(ZoneInfo(company.timezone)).strftime("%Y-%m")


def draft_from_document(
    s: Session, *, company: CompanyInfo, core: CoreClient, user_id: str, source_document_id: str, now: datetime,
    trace_id: str | None,
) -> Draft:
    """Rascunho NOVO a partir de NFS-e emitida pela empresa, com os dados lidos agora do XML oficial guardado (não de
    um resumo): particularidades da operação preservadas, identidade fiscal da nota de origem descartada, pendências
    específicas e a configuração tributária da operação resolvida (reutilizada se aprovada; senão, variante para
    revisão — nunca aprovada automaticamente)."""
    from .. import nfse_xml
    from ..models import StoredBlob
    from .common import read_blob
    from .referencia import ReferenciaInvalida, ler_referencia

    doc = s.scalar(select(Document).where(Document.id == source_document_id, Document.company_id == company.id))
    if doc is None:
        raise DomainError(404, "DOCUMENT_NOT_FOUND", "Documento de referência não encontrado.")
    if doc.direction != "ISSUED" or doc.company_role != "PRESTADOR":
        raise DomainError(422, "SOURCE_NOT_ISSUED", "Somente notas emitidas pela empresa (como prestadora) podem servir "
                                                    "de referência; notas recebidas não fornecem identidade nem "
                                                    "enquadramento do prestador.")
    # Mesmo ambiente; ou nota REAL de produção como referência para um TESTE em Produção Restrita (sem efeito fiscal).
    # O inverso (simulação/homologação → produção) nunca: o teste não pode virar referência de nota real.
    teste_com_referencia_real = doc.environment == "production" and company.environment == "restricted"
    if doc.environment != company.environment and not teste_com_referencia_real:
        raise DomainError(422, "SOURCE_OTHER_ENVIRONMENT", "Documento de outro ambiente não pode ser copiado.")
    blob = s.get(StoredBlob, doc.xml_blob_id) if doc.xml_blob_id else None
    competencia = default_competence(company, now)
    if blob is None or blob.company_id != company.id:
        if not (doc.simulated and company.environment == "mock"):
            raise DomainError(422, "SOURCE_XML_MISSING", "A nota de referência não tem o XML oficial guardado: não há "
                                                         "como reaproveitar os dados com segurança.")
        ref = _referencia_simulada(doc)  # simulação não tem XML oficial: registro da própria simulação, rotulado
    else:
        try:
            ref = ler_referencia(read_blob(blob), company.cnpj, competencia)
        except ReferenciaInvalida as exc:
            raise DomainError(422, exc.code, exc.message) from exc
        except nfse_xml.XmlRejected as exc:
            raise DomainError(422, "SOURCE_XML_INVALID", "XML oficial da nota de referência ilegível.") from exc
    customer = core.customer(company.id, doc.customer_id) if doc.customer_id else None
    if customer is None and doc.recipient_doc:
        customer = core.customer_by_document(company.id, doc.recipient_doc)
    if customer is None:
        # O rascunho exige um tomador CADASTRADO (o cadastro é a fonte dos dados do tomador na DPS). Nada é
        # inventado: a tela oferece cadastrá-lo com os dados lidos do XML oficial (GET /documents/{id}/recipient).
        raise DomainError(422, "CUSTOMER_NOT_LINKED",
                          "O tomador desta nota ainda não está cadastrado em Clientes. Cadastre-o (os dados podem ser "
                          "lidos do XML da nota) e tente novamente.",
                          [{"field": "customer", "code": "CUSTOMER_NOT_REGISTERED",
                            "message": "Tomador da nota sem cadastro nesta empresa."}])
    # Competência revisável: parte do mês corrente no fuso da empresa, não da nota antiga; dCompet não é copiado.
    data = {"competence": competencia, "service_date": None, **ref["dados"]}
    pend = list(ref["pendencias"])
    if teste_com_referencia_real:
        pend.append({"field": "source_document_id", "code": "REFERENCE_FROM_PRODUCTION", "severity": "info",
                     "while_empty": False, "tag": None,
                     "message": "Nota REAL de produção usada como referência para um teste na Produção Restrita (sem "
                                "validade fiscal); a nova DPS tem identidade e numeração próprias do ambiente de teste."})
    if doc.status != "AUTHORIZED":
        pend.append({"field": "source_document_id", "code": "REFERENCE_NOT_AUTHORIZED", "severity": "warning",
                     "while_empty": False, "tag": None,
                     "message": f"A nota de origem está na situação {doc.status} (por exemplo, cancelada ou "
                                "substituída): confira se a operação continua válida antes de emitir."})
    origin = {"kind": "document", "document": {"id": doc.id, "status": doc.status, **ref["documento"]},
              "fields": ref["campos"], "not_copied": ref["nao_copiados"], "pending": pend,
              "ibs_cbs_source": ref["ibs_cbs_origem"]}
    d = create_draft(s, company=company, user_id=user_id, customer=customer, data=data, now=now,
                     source_document_id=doc.id, trace_id=trace_id, origin=origin)
    d.origin = {**d.origin, "copied_operation": operacao_do_rascunho(d)}
    resolver_operacao(s, d, core=core, user_id=user_id, now=now, trace_id=trace_id)
    return d


def _referencia_simulada(doc: Document) -> dict:
    """Nota SIMULADA (ambiente de simulação, sem XML oficial): dados do registro da simulação, com a origem rotulada.
    Nunca usada em ambiente oficial."""
    from .referencia import NAO_COPIADOS

    tax = {k: v for k, v in (doc.tax_settings or {}).items() if k in TAX_KEYS and v not in (None, "", {})}
    service = {"national_code": doc.service_national_code, "municipal_code": doc.service_municipal_code,
               "description": doc.description or "", "nbs_code": doc.nbs_code,
               "location_code": doc.service_location_code, "obra_code": doc.obra_code,
               **{k: v for k, v in (doc.service_extra or {}).items()
                  if k in ("obra_cib", "obra_property_registration", "obra_address")}}
    campos = {f"service.{k}": {"origem": "simulacao"} for k, v in service.items() if v}
    campos.update({f"tax_settings.{k}": {"origem": "simulacao"} for k in tax})
    return {"documento": {"number": doc.number, "competence": doc.competence, "access_key": doc.access_key},
            "dados": {"service": service, "amount": money(doc.amount) or "0.00",
                      "deductions": money(doc.deductions) or "0.00", "tax_settings": tax},
            "campos": campos, "nao_copiados": [{"campo": c, "motivo": m} for c, m in NAO_COPIADOS],
            "ibs_cbs_origem": {},
            "pendencias": [{"field": "source_document_id", "code": "REFERENCE_SIMULATED", "severity": "info",
                            "while_empty": False, "tag": None,
                            "message": "Nota de origem SIMULADA (sem XML oficial): dados lidos do registro da simulação."},
                           {"field": "service_date", "code": "REFERENCE_NEW_DATE", "severity": "warning",
                            "while_empty": True, "tag": "dCompet",
                            "message": "Informe a data de início da nova prestação (dCompet)."}]}


# ---------------------------------------------------------------- configuração tributária da operação
PERFIL_DE_CAMPO = (("national_code", "service.national_code"), ("nbs_code", "service.nbs_code"),
                   ("issqn_taxation", "tax_settings.issqn_taxation"), ("pis_cofins_cst", "tax_settings.pis_cofins_cst"),
                   ("ibs_cbs", "tax_settings.ibs_cbs"))


def operacao_do_rascunho(d: Draft) -> dict:
    """Códigos de enquadramento da operação do rascunho (os mesmos que compõem a assinatura da configuração)."""
    tax = d.tax_settings or {}
    ibs = tax.get("ibs_cbs") or {}
    ibs_op = {k: ibs[k] for k in ("operation_indicator", "cst", "class_code", "regular") if ibs.get(k)}
    return {"national_code": d.service_national_code, "nbs_code": d.service_nbs_code,
            "issqn_taxation": tax.get("issqn_taxation"), "pis_cofins_cst": tax.get("pis_cofins_cst"),
            "ibs_cbs": ibs_op or None}


def _fontes_operacao(d: Draft, user_id: str, now: datetime) -> dict:
    """Origem de cada campo da configuração: XML da nota de referência (se ainda igual ao copiado) ou usuário."""
    origem = d.origin or {}
    copiado = origem.get("copied_operation") or {}
    atual = operacao_do_rascunho(d)
    docu = origem.get("document") or {}
    out: dict = {}
    for campo, _ in PERFIL_DE_CAMPO:
        if atual.get(campo) in (None, "", {}):
            continue
        if origem.get("kind") == "document" and copiado.get(campo) == atual.get(campo):
            out[campo] = {"origem": "xml_historico" if campo == "ibs_cbs" else "xml",
                          "documento": docu.get("number"), "chave": docu.get("access_key"),
                          "nota": f"Lido do XML da NFS-e nº {docu.get('number')} (competência "
                                  f"{docu.get('competence')})" + (": classificação da nota de origem — confirme para a "
                                                                  "nova operação." if campo == "ibs_cbs" else ".")}
        else:
            out[campo] = {"origem": "usuario", "informado_por": user_id, "em": now.isoformat()}
    return out


def resolver_operacao(s: Session, d: Draft, *, core: CoreClient, user_id: str, now: datetime,
                      trace_id: str | None) -> dict:
    """Vincula ao rascunho a configuração tributária da operação (core: reutiliza a APROVADA equivalente, vincula a
    pendente equivalente ou cria variante pendente). Perfis existentes nunca são alterados e os dados do rascunho
    nunca são sobrescritos pelo perfil."""
    from ..clients import UpstreamError

    origem = d.origin or {"kind": "manual"}
    docu = origem.get("document") or {}
    origin_payload = {"kind": origem.get("kind", "manual"), "draft_id": d.id,
                      **({"document": {k: docu.get(k) for k in ("id", "number", "access_key", "competence")}}
                         if origem.get("kind") == "document" else {})}
    try:
        res = core.resolve_operation(d.company_id, operacao_do_rascunho(d), origin_payload,
                                     _fontes_operacao(d, user_id, now), user_id)
    except UpstreamError as exc:
        if exc.status != 422:
            raise
        info = {"resolution": "NOT_REGISTERED", "errors": (exc.body or {}).get("errors") or [], "at": now.isoformat()}
        d.service_profile_id = d.service_profile_version = None
    else:
        p = res.get("profile") or {}
        info = {"resolution": res["resolution"], "profile_id": p.get("id"), "profile_name": p.get("name"),
                "profile_status": p.get("status"), "profile_version": p.get("version"),
                "divergent_from": res.get("divergent_from") or [], "at": now.isoformat()}
        if res["resolution"] == "INACTIVE_EQUIVALENT":
            d.service_profile_id = d.service_profile_version = None
        else:
            d.service_profile_id, d.service_profile_version = p.get("id"), p.get("version")
    d.origin = {**origem, "operation": info}
    audit(s, now, "draft.operation_resolved", company_id=d.company_id, actor_id=user_id, target_type="draft",
          target_id=d.id, details={k: info.get(k) for k in ("resolution", "profile_id", "profile_version")},
          trace_id=trace_id)
    return info


def registrar_operacao(s: Session, d: Draft, *, expected_version: int, core: CoreClient, user_id: str, now: datetime,
                       trace_id: str | None) -> dict:
    """Ação explícita (rascunho do zero ou referência editada): registra/reutiliza a configuração da operação ATUAL.
    Muda a versão do rascunho: a revisão e a confirmação anteriores deixam de valer."""
    if d.status not in EDITABLE_STATUSES:
        raise DomainError(409, "DRAFT_LOCKED", f"Rascunho em {d.status} não pode ser alterado.")
    if d.version != expected_version:
        raise DomainError(409, "VERSION_CONFLICT", "Rascunho alterado por outra pessoa. Recarregue antes de continuar.")
    info = resolver_operacao(s, d, core=core, user_id=user_id, now=now, trace_id=trace_id)
    d.issues, d.validated_version, d.validated_at = [], None, None
    d.version += 1
    d.updated_at = now
    return info


def recipient_from_document(s: Session, *, company: CompanyInfo, core: CoreClient, document_id: str) -> dict:
    """Tomador de uma nota EMITIDA pela empresa, lido do XML oficial guardado (DPS/infDPS/toma), para cadastro
    assistido em Clientes. Só devolve o que está no XML; o que faltar volta vazio e é listado em `missing`."""
    from defusedxml import ElementTree as SafeET

    from ..models import StoredBlob
    from .common import read_blob

    doc = s.scalar(select(Document).where(Document.id == document_id, Document.company_id == company.id))
    if doc is None:
        raise DomainError(404, "DOCUMENT_NOT_FOUND", "Documento não encontrado.")
    if doc.direction != "ISSUED":
        raise DomainError(422, "SOURCE_NOT_ISSUED", "Somente notas emitidas pela empresa têm tomador para cadastro.")
    out: dict = {"document_type": None, "document": None, "name": doc.recipient_name, "municipal_registration": None,
                 "email": None, "phone": None, "municipality_code": None, "postal_code": None,
                 "address": {"street": None, "number": None, "complement": None, "district": None},
                 "foreign": False, "source": "XML" if doc.xml_blob_id else "DOCUMENT"}
    if doc.recipient_doc:
        out["document_type"] = "CNPJ" if len(doc.recipient_doc) == 14 else "CPF" if len(doc.recipient_doc) == 11 else None
        out["document"] = doc.recipient_doc
    blob = s.get(StoredBlob, doc.xml_blob_id) if doc.xml_blob_id else None
    if blob is not None and blob.company_id == company.id:
        ns = "{http://www.sped.fazenda.gov.br/nfse}"
        root = SafeET.fromstring(read_blob(blob), forbid_dtd=True, forbid_entities=True, forbid_external=True)
        toma = root.find(f"{ns}infNFSe/{ns}DPS/{ns}infDPS/{ns}toma")

        def t(path: str) -> str | None:
            el = toma.find("/".join(f"{ns}{p}" for p in path.split("/"))) if toma is not None else None
            return el.text.strip() if el is not None and el.text and el.text.strip() else None

        if toma is not None:
            for kind in ("CNPJ", "CPF"):
                if t(kind):
                    out["document_type"], out["document"] = kind, t(kind)
            out["foreign"] = t("NIF") is not None or toma.find(f"{ns}end/{ns}endExt") is not None
            out.update(name=t("xNome") or out["name"], municipal_registration=t("IM"), email=t("email"), phone=t("fone"),
                       municipality_code=t("end/endNac/cMun"), postal_code=t("end/endNac/CEP"))
            out["address"] = {"street": t("end/xLgr"), "number": t("end/nro"), "complement": t("end/xCpl"),
                              "district": t("end/xBairro")}
    reg = core.customer_by_document(company.id, out["document"]) if out["document"] else None
    out["registered_customer_id"] = reg["id"] if reg else None
    out["missing"] = [k for k in ("document", "name", "municipality_code", "postal_code") if not out.get(k)] + \
        [f"address.{k}" for k in ("street", "number", "district") if not out["address"].get(k)]
    return out


def get_draft(s: Session, company: CompanyInfo, draft_id: str, lock: bool = False) -> Draft:
    q = select(Draft).where(Draft.id == draft_id, Draft.company_id == company.id)
    if lock:
        q = q.with_for_update()
    d = s.scalar(q)
    if d is None:
        raise DomainError(404, "DRAFT_NOT_FOUND", "Rascunho não encontrado.")
    if d.deleted_at is not None:
        raise DomainError(410, "DRAFT_DELETED", "Rascunho excluído: não pode mais ser aberto, editado nem emitido.")
    return d


# Situações em que o rascunho pode estar sem nenhum processamento fiscal: nunca entrou na fila, foi retirado dela
# antes do envio ou teve a tentativa barrada pela validação local do conector (nada transmitido). Quem decide é o
# histórico dos itens de emissão (avaliar_exclusao).
DELETABLE_STATUSES = ("DRAFT", "WITHDRAWN", "REJECTED")
_MOTIVO_STATUS = {
    "SCHEDULED": ("DRAFT_SCHEDULED", "Rascunho agendado. Retire-o da fila (cancelar o agendamento) antes de excluir."),
    "PROCESSING": ("DRAFT_PROCESSING", "Rascunho em processamento fiscal: aguarde o resultado; não pode ser excluído."),
    "AWAITING_CONFIRMATION": ("DRAFT_UNCERTAIN", "Transmissão com resultado a confirmar pela reconciliação oficial: "
                                                 "o rascunho não pode ser excluído."),
    "AUTHORIZED": ("DRAFT_AUTHORIZED", "NFS-e emitida a partir deste rascunho: ele não pode ser excluído "
                                       "(o cancelamento da nota é um fluxo próprio)."),
}


def sem_envio_comprovado(i: BatchItem) -> bool:
    """Item encerrado com EVIDÊNCIA de que nada foi transmitido e de que não houve resultado incerto — não basta o
    prefixo LOCAL_ dos códigos:
    - retirado da fila: só é possível na fase NONE (o conector nunca foi chamado) e sem nota vinculada;
    - rejeição da validação local: todos os códigos LOCAL_* (o conector barra antes do POST), sem nota vinculada e
      UMA única chamada ao conector — pelo contador do próprio conector gravado no resultado ou, em item anterior a esse
      registro, por uma única tentativa do item. Qualquer tentativa anterior (incerta, interrompida ou reconciliada)
      aumenta esses contadores e impede a exclusão."""
    if i.document_id:
        return False
    if i.status == "WITHDRAWN":
        return i.submit_phase == "NONE"
    if i.status != "REJECTED" or itens_lote.etapa(i) != "LOCAL_VALIDATION":
        return False
    chamadas = (i.result or {}).get("connector_transmissions")
    return chamadas == 1 if chamadas is not None else i.attempts == 1


def itens_por_rascunho(s: Session, company_id: str, draft_ids: list[str]) -> dict[str, list[BatchItem]]:
    """Itens de emissão (de qualquer situação) de cada rascunho, numa consulta só."""
    out: dict[str, list[BatchItem]] = {i: [] for i in draft_ids}
    if draft_ids:
        for it in s.scalars(select(BatchItem).where(BatchItem.company_id == company_id,
                                                    BatchItem.draft_id.in_(draft_ids))):
            out[it.draft_id].append(it)
    return out


def avaliar_exclusao(d: Draft, itens: list[BatchItem]) -> dict:
    """Se o rascunho pode ser excluído e, se não, por quê — a MESMA regra que a exclusão aplica com a linha travada.

    Decide pelo histórico real dos itens de emissão, não pelo simples preenchimento de current_item_id: corrigido
    depois de uma rejeição, o rascunho volta a DRAFT e o vínculo com o item encerrado permanece como histórico (não é
    apagado). Item retirado da fila ou barrado pela validação local antes do envio não impede; transmissão (rejeição
    oficial ou nota emitida), fila, processamento, resultado incerto e qualquer item sem evidência completa de não
    envio (sem_envio_comprovado) impedem."""
    if d.deleted_at is not None:
        return {"allowed": False, "reason_code": "DRAFT_DELETED", "reason": "Rascunho já excluído."}
    if d.status not in DELETABLE_STATUSES:
        code, msg = _MOTIVO_STATUS.get(d.status, ("DRAFT_LOCKED", f"Rascunho em {d.status} não pode ser excluído."))
        return {"allowed": False, "reason_code": code, "reason": msg}
    etapas = {itens_lote.etapa(i) for i in itens if not sem_envio_comprovado(i)}
    if d.current_item_id and d.current_item_id not in {i.id for i in itens}:
        etapas.add("UNKNOWN")  # vínculo sem item conhecido: na dúvida, não exclui
    if not etapas:
        return {"allowed": True, "reason_code": None, "reason": None}
    if "AUTHORIZED" in etapas:
        code, msg = _MOTIVO_STATUS["AUTHORIZED"]
    elif "OFFICIAL_REJECTION" in etapas:
        code, msg = ("DRAFT_TRANSMITTED", "Rascunho com histórico de transmissão: uma DPS dele foi transmitida e "
                                          "rejeitada pela Sefin. O histórico de emissão é preservado e o rascunho "
                                          "não pode ser excluído; corrija-o e emita de novo.")
    elif etapas & {"SENDING", "UNCERTAIN"}:
        code, msg = _MOTIVO_STATUS["AWAITING_CONFIRMATION"]
    elif etapas & {"QUEUED", "BLOCKED_BEFORE_SEND"}:
        code, msg = _MOTIVO_STATUS["SCHEDULED"]
    elif etapas & {"LOCAL_VALIDATION", "WITHDRAWN"}:
        code, msg = ("DRAFT_SEND_UNPROVEN", "Rascunho com tentativa de emissão sem comprovação completa de que nada "
                                            "foi transmitido (mais de uma tentativa ou envio registrado): não pode ser "
                                            "excluído. O histórico de emissão é preservado.")
    else:
        code, msg = ("DRAFT_HAS_SUBMISSION", "Rascunho vinculado a processamento fiscal: não pode ser excluído.")
    return {"allowed": False, "reason_code": code, "reason": msg}


def delete_draft(s: Session, company: CompanyInfo, draft_id: str, *, expected_version: int, user_id: str,
                 now: datetime, trace_id: str | None) -> tuple[Draft, bool]:
    """Exclusão LÓGICA, na mesma transação e com a linha travada (FOR UPDATE) — a mesma trava usada por editar, emitir
    agora e agendar, que passam a recusar o rascunho excluído. Permitida só sem transmissão e sem vínculo com
    processamento fiscal (avaliar_exclusao): nenhum item de fila ativo, enviado, incerto, emitido ou rejeitado pela
    Sefin (item retirado da fila ou barrado pela validação local antes do envio não conta). Vínculos e itens são
    preservados. Repetir a exclusão devolve o mesmo resultado (idempotente). Notas, XMLs, eventos, jobs e documentos de
    referência não são tocados. Devolve (rascunho, excluído_agora)."""
    d = s.scalar(select(Draft).where(Draft.id == draft_id, Draft.company_id == company.id).with_for_update())
    if d is None:  # inclusive de outro workspace: nada é revelado
        raise DomainError(404, "DRAFT_NOT_FOUND", "Rascunho não encontrado.")
    if d.deleted_at is not None:
        return d, False
    if d.version != expected_version:
        raise DomainError(409, "VERSION_CONFLICT", "Rascunho alterado por outra pessoa. Recarregue antes de excluir.")
    itens = itens_por_rascunho(s, company.id, [d.id])[d.id]
    ex = avaliar_exclusao(d, itens)
    if not ex["allowed"]:
        raise DomainError(409, "DRAFT_NOT_DELETABLE", ex["reason"],
                          [{"field": "draft_id", "code": ex["reason_code"],
                            "message": f"{len(itens)} item(ns) de emissão em {sorted({i.status for i in itens})}."}])
    d.deleted_at, d.deleted_by = now, user_id
    d.version += 1
    d.updated_at = now
    audit(s, now, "draft.deleted", company_id=d.company_id, actor_id=user_id, target_type="draft", target_id=d.id,
          details={"version": d.version, "status": d.status, "customer_id": d.customer_id, "amount": str(d.amount),
                   "source_document_id": d.source_document_id, "logical": True,
                   "items": [{"id": i.id, "status": i.status, "stage": itens_lote.etapa(i), "attempts": i.attempts,
                              "submit_phase": i.submit_phase,
                              "connector_transmissions": (i.result or {}).get("connector_transmissions")}
                             for i in itens]},
          trace_id=trace_id)
    return d, True


def patch_draft(
    s: Session, d: Draft, *, changes: dict, expected_version: int, user_id: str, core: CoreClient | None,
    now: datetime, trace_id: str | None,
) -> Draft:
    if d.status not in EDITABLE_STATUSES:
        hint = " Retire-o da fila (POST /drafts/{id}/withdraw) antes de editar." if d.status == "SCHEDULED" else ""
        raise DomainError(409, "DRAFT_LOCKED", f"Rascunho em {d.status} não pode ser editado.{hint}")
    if d.version != expected_version:
        raise DomainError(409, "VERSION_CONFLICT", "Rascunho alterado por outra pessoa. Recarregue antes de salvar.")
    # Perfil de serviço: a troca (outro perfil ou desvínculo) é conferida antes de qualquer alteração. Enviar o MESMO
    # perfil é "reaplicar": registra a versão vigente (o painel só envia o campo quando o perfil muda ou é reaplicado).
    troca_perfil = None
    if "service_profile_id" in changes:
        prof = changes.get("_service_profile")
        novo = prof["id"] if prof else None
        if novo != d.service_profile_id:
            perfil_vinculavel(prof)
        troca_perfil = {"from": {"id": d.service_profile_id, "version": d.service_profile_version},
                        "to": {"id": novo, "version": prof["version"] if prof else None,
                               "status": prof.get("status") if prof else None}}
    if "customer_id" in changes:
        # Troca de tomador ou recarga dos dados atuais do mesmo tomador (cadastro editado no core).
        cust = require_customer(core, d.company_id, changes["customer_id"])
        d.customer_id = cust["id"]
        d.customer_snapshot = customer_snapshot(cust)
    if troca_perfil:
        d.service_profile_id = troca_perfil["to"]["id"]
        d.service_profile_version = troca_perfil["to"]["version"]
    if "competence" in changes:
        d.competence = changes["competence"]
    if "service_date" in changes:
        d.service_date = str(changes["service_date"]) if changes["service_date"] else None
    if "service" in changes and changes["service"] is not None:
        svc = changes["service"]
        if "national_code" in svc:
            d.service_national_code = svc["national_code"]
        if "municipal_code" in svc:
            d.service_municipal_code = svc["municipal_code"]
        if "description" in svc and svc["description"] is not None:
            d.service_description = svc["description"]
        if "nbs_code" in svc:
            d.service_nbs_code = svc["nbs_code"]
        if "location_code" in svc:
            d.service_location_code = svc["location_code"]
        if "obra_code" in svc:
            d.service_obra_code = svc["obra_code"]
        if "obra_address" in svc:
            d.service_obra_address = svc["obra_address"]
        if any(k in svc for k in EXTRA_KEYS):
            d.service_extra = _extra(svc, d.service_extra)
        _check_obra_choice(d)
    if "amount" in changes:
        d.amount = Decimal(changes["amount"])
    if "deductions" in changes:
        d.deductions = Decimal(changes["deductions"] or "0.00")  # null = sem dedução
    if "unconditional_discount" in changes:
        d.discount_unconditional = _opt_dec(changes["unconditional_discount"])
    if "conditional_discount" in changes:
        d.discount_conditional = _opt_dec(changes["conditional_discount"])
    if "tax_settings" in changes:
        merged = dict(d.tax_settings or {})
        # campo a campo; null remove; grupos (approx_tax, ibs_cbs) substituídos inteiros
        merged.update({k: v for k, v in changes["tax_settings"].items() if k in TAX_KEYS})
        merged["ibs_cbs"] = _ibs(merged.get("ibs_cbs"))
        d.tax_settings = merged
    # Qualquer alteração invalida a validação anterior: o conteúdo atual precisa ser validado de novo. As pendências
    # antigas são descartadas; a versão/data validadas ficam para a tela mostrar "validado na vN, editado depois"
    # (a situação é NOT_VALIDATED porque validated_version deixa de ser igual à versão).
    d.issues = []
    if d.status == "REJECTED":
        d.status = "DRAFT"  # correção após rejeição fiscal confirmada
    d.version += 1
    d.updated_at = now
    audit(s, now, "draft.updated", company_id=d.company_id, actor_id=user_id, target_type="draft", target_id=d.id,
          details={"fields": sorted(k for k in changes if not k.startswith("_"))}, trace_id=trace_id)
    if troca_perfil and troca_perfil["from"]["id"] != troca_perfil["to"]["id"]:
        audit(s, now, "draft.service_profile_changed", company_id=d.company_id, actor_id=user_id, target_type="draft",
              target_id=d.id, details={**troca_perfil, "draft_version": d.version}, trace_id=trace_id)
    return d


def _issue(field: str, code: str, message: str, severity: str = "error") -> dict:
    return {"field": field, "code": code, "message": message, "severity": severity}


def perfil_vinculavel(prof: dict | None) -> dict | None:
    """Perfil escolhido para o rascunho (criação ou troca): perfil inativo não pode ser vinculado. Pendente de revisão
    pode (ajuda a preparar o rascunho; o agendamento continua bloqueado até a aprovação)."""
    if prof and prof.get("status") == "INACTIVE":
        raise DomainError(422, "SERVICE_PROFILE_INACTIVE",
                          f"Perfil \"{prof.get('name')}\" está inativo: escolha outro perfil ou reative-o em "
                          "Configurações → Perfis de serviço.",
                          [{"field": "service_profile_id", "code": "INACTIVE", "message": "Perfil inativo."}])
    return prof


def load_profile(core: CoreClient | None, company_id: str, profile_id: str | None) -> dict | None:
    """Perfil aplicado (situação, versão e pendências), conferido no core — nunca confiado ao navegador."""
    if not profile_id or core is None:
        return None
    p = core.service_profile(company_id, profile_id)
    if p is None:
        raise DomainError(422, "SERVICE_PROFILE_NOT_FOUND", "Perfil de serviço não encontrado neste workspace.",
                          [{"field": "service_profile_id", "code": "NOT_FOUND", "message": "Perfil inexistente."}])
    return p


def profile_issues(d: Draft, profile: dict | None) -> list[dict]:
    """Perfil pendente/inativo bloqueia a transmissão; divergências entre rascunho e perfil viram aviso."""
    if not d.service_profile_id:
        return []
    if profile is None:
        return [_issue("service_profile_id", "SERVICE_PROFILE_NOT_FOUND", "Perfil de serviço aplicado não existe mais.")]
    out = []
    nome = profile.get("name")
    if profile.get("status") == "INACTIVE":
        out.append(_issue("service_profile_id", "SERVICE_PROFILE_INACTIVE",
                          f"Perfil \"{nome}\" está inativo: escolha outro perfil ou desvincule-o."))
    elif profile.get("status") != "APPROVED":
        falta = "; ".join(f"{i['label']}" for i in profile.get("blocking") or [])
        out.append(_issue("service_profile_id", "SERVICE_PROFILE_NOT_APPROVED",
                          f"Perfil \"{nome}\" pendente de revisão: aprove-o em Configurações → Perfis de serviço "
                          "antes de agendar" + (f" (falta: {falta})" if falta else "") + ". O rascunho pode ser preparado."))
    if d.service_profile_version and profile.get("version") != d.service_profile_version:
        out.append(_issue("service_profile_id", "SERVICE_PROFILE_CHANGED",
                          f"O perfil mudou desde a aplicação (versão {d.service_profile_version} → "
                          f"{profile.get('version')}): reaplique o perfil ou confira os campos.", "warning"))
    data = d.service_date
    vf, vt = profile.get("valid_from"), profile.get("valid_to")
    if data and ((vf and data < vf) or (vt and data > vt)):
        out.append(_issue("service_profile_id", "SERVICE_PROFILE_OUT_OF_VALIDITY",
                          f"Data da prestação fora da vigência do perfil ({vf or '…'} a {vt or '…'})."))
    from ctrl_common import operacao

    op_ = operacao_do_rascunho(d)
    diverg = operacao.diferencas(
        operacao.assinatura(op_["national_code"], op_["nbs_code"], op_["issqn_taxation"], op_["pis_cofins_cst"],
                            op_["ibs_cbs"]),
        operacao.assinatura(profile.get("national_code"), profile.get("nbs_code"), profile.get("issqn_taxation"),
                            profile.get("pis_cofins_cst"), profile.get("ibs_cbs")))
    if diverg:
        # Os dados do rascunho são mantidos; a operação diferente é outra configuração, com revisão própria.
        out.append(_issue("service_profile_id", "SERVICE_PROFILE_DIVERGENT",
                          f"A operação do rascunho difere da configuração \"{nome}\" em: " + ", ".join(diverg)
                          + ". Os dados do rascunho foram mantidos; registre a configuração desta operação para "
                            "revisão (“Registrar configuração da operação”).", "warning"))
    return out


def operacao_issues(d: Draft) -> list[dict]:
    """Situação da configuração tributária da operação (nota de referência ou preenchimento manual)."""
    info = (d.origin or {}).get("operation") or {}
    out: list[dict] = []
    if info.get("resolution") == "NOT_REGISTERED":
        faltas = "; ".join(f"{e.get('field')}: {e.get('message')}" for e in info.get("errors") or [])
        out.append(_issue("service_profile_id", "OPERATION_NOT_REGISTERED",
                          "A configuração tributária desta operação ainda não pôde ser registrada para revisão"
                          + (f" ({faltas})" if faltas else "") + ". Corrija e registre novamente.", "warning"))
    elif info.get("resolution") == "INACTIVE_EQUIVALENT" and not d.service_profile_id:
        out.append(_issue("service_profile_id", "OPERATION_CONFIG_INACTIVE",
                          f"A configuração equivalente \"{info.get('profile_name')}\" foi inativada: reative-a em "
                          "Configurações → Perfis de serviço (volta para revisão) ou ajuste a operação."))
    if d.service_profile_id and d.service_profile_id == info.get("profile_id"):
        for div in info.get("divergent_from") or []:
            out.append(_issue("service_profile_id", "OPERATION_VARIANT",
                              f"Variante do perfil aprovado \"{div.get('name')}\": difere em "
                              f"{', '.join(div.get('fields') or [])}. Exige revisão e aprovação próprias; o perfil "
                              "aprovado não foi alterado.", "info"))
    return out


def validate_draft(d: Draft, company: CompanyInfo, customer: dict | None, now: datetime,
                   profile: dict | None = None, *, production_emission_enabled: bool = False,
                   emissao: datetime | None = None, modo: str | None = None,
                   parametrizacao: dict | None = None) -> list[dict]:
    """Validações locais e de formato do leiaute verificado. Não autoriza nem transmite.
    `emissao`: instante em que a DPS será emitida (emitir agora = agora; agendar = data programada). Sem ele (salvar ou
    validar o rascunho), a prestação futura é só aviso; com ele, vale a regra E0015 contra essa data.
    `parametrizacao`: leitura oficial do convênio/alíquota (consultar_parametrizacao_iss); None = não consultada."""
    from .referencia import pendencias_atuais

    issues: list[dict] = profile_issues(d, profile) + operacao_issues(d) + pendencias_atuais(d)
    if company.environment == "production":
        # Produção: o perfil aprovado precisa corresponder EXATAMENTE ao rascunho e à versão revisada.
        for i in issues:
            if i["code"] in ("SERVICE_PROFILE_DIVERGENT", "SERVICE_PROFILE_CHANGED"):
                i["severity"] = "error"
                i["message"] += " Em produção isto bloqueia o agendamento."
    if customer is None:
        issues.append(_issue("customer_id", "CUSTOMER_NOT_FOUND", "Cliente não encontrado."))
    else:
        if not customer.get("is_active", True):
            issues.append(_issue("customer_id", "CUSTOMER_INACTIVE", "Cliente inativo."))
        doc = customer.get("document", "")
        valid = is_valid_cnpj(doc) if customer.get("document_type") == "CNPJ" else is_valid_cpf(doc)
        if not valid:
            issues.append(_issue("customer_id", "CUSTOMER_DOCUMENT_INVALID", "Documento do cliente inválido (E0188/E0206)."))
    if d.amount is None or d.amount <= 0:
        issues.append(_issue("amount", "AMOUNT_NOT_POSITIVE", "Valor do serviço deve ser maior que zero."))
    if d.deductions is not None and d.deductions < 0:
        issues.append(_issue("deductions", "DEDUCTIONS_NEGATIVE", "Deduções não podem ser negativas."))
    if d.amount is not None and d.deductions is not None and d.deductions > d.amount:
        issues.append(_issue("deductions", "DEDUCTIONS_EXCEED_AMOUNT", "Deduções maiores que o valor do serviço."))
    if not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", d.competence or ""):
        issues.append(_issue("competence", "COMPETENCE_INVALID", "Competência deve estar no formato AAAA-MM."))
    else:
        current = (emissao or now).astimezone(ZoneInfo(company.timezone)).strftime("%Y-%m")
        # Com dCompet informado, o aviso preciso é o de prestação futura (E0015); este fica para rascunhos sem data.
        if d.competence > current and not d.service_date:
            issues.append(_issue("competence", "COMPETENCE_IN_FUTURE", "Competência posterior ao mês atual da empresa.", "warning"))
    desc = (d.service_description or "").strip()
    if not desc:
        issues.append(_issue("service.description", "DESCRIPTION_REQUIRED", "Descrição do serviço obrigatória."))
    elif len(desc) > 2000:  # xDescServ: TSDesc2000
        issues.append(_issue("service.description", "DESCRIPTION_TOO_LONG", "Descrição excede 2000 caracteres."))
    if not d.service_national_code:
        issues.append(_issue("service.national_code", "NATIONAL_CODE_REQUIRED", "Código de tributação nacional obrigatório."))
    elif not re.match(r"^[0-9]{6}$", d.service_national_code):  # cTribNac: TSCodTribNac [0-9]{6}
        issues.append(_issue("service.national_code", "NATIONAL_CODE_FORMAT", "Código de tributação nacional deve ter 6 dígitos."))
    if d.service_obra_code:
        from .referencia import cno_cei_valido  # noqa: PLC0415

        if not cno_cei_valido(d.service_obra_code):
            # O leiaute aceita 1 a 30 caracteres (a Sefin não confere o CNO), mas cObra deve ser o CNO/CEI da obra.
            issues.append(_issue("service.obra_code", "OBRA_CODE_NOT_CNO",
                                 f"cObra \"{d.service_obra_code}\" não tem o formato de CNO/CEI (12 dígitos): confira a "
                                 "identificação da obra ou use o endereço, a inscrição imobiliária ou o CIB.", "warning"))
    tax = d.tax_settings or {}
    if tax.get("issqn_taxation") is None:  # tribISSQN [1..1]
        issues.append(_issue("tax_settings.issqn_taxation", "ISSQN_TAXATION_REQUIRED", "Informe a tributação do ISSQN."))
    if tax.get("iss_retention") is None:  # tpRetISSQN [1..1]
        issues.append(_issue("tax_settings.iss_retention", "ISS_RETENTION_REQUIRED", "Informe se o ISS é retido."))
    # Mesmas contas exibidas em retention_summary (retencoes.resumo): total retido sem vPis/vCofins; líquido ≥ 0.
    for field, code, msg, sev, rule in retencoes.issues(retention_summary(d)):
        issues.append({**_issue(field, code, msg, sev), "rule": rule})
    issues.extend(dominio_issues(d, customer))
    # IBS/CBS: exigência legal (vale em qualquer ambiente; a simulação também mostra as pendências reais).
    from . import ibscbs  # noqa: PLC0415

    issues.extend(ibscbs.validacao_issues(d, company.fiscal_profile, d.environment))
    issues.extend(datas_issues(d, company, now, emissao, modo))
    if company.environment == "mock":
        issues.append(_issue("environment", "SIMULATION_ONLY", "Ambiente de simulação: nenhuma NFS-e real será gerada.", "info"))
    else:
        issues.extend(_official_issues(d, company, production_emission_enabled, parametrizacao))
        issues.extend(negocio_issues(d, company, customer, now))
    return issues


def record_validation(d: Draft, issues: list[dict], now: datetime) -> None:
    """Guarda o resultado para a versão ATUAL; qualquer edição posterior o invalida."""
    d.issues = issues
    d.validated_version = d.version
    d.validated_at = now


def validation_state(d: Draft) -> dict:
    if d.validated_version is None or d.validated_version != d.version:
        return {"status": "NOT_VALIDATED", "validated_version": d.validated_version, "validated_at": d.validated_at}
    bad = any(i.get("severity") == "error" for i in (d.issues or []))
    return {"status": "INVALID" if bad else "VALID", "validated_version": d.validated_version, "validated_at": d.validated_at}


def withdraw_draft(s: Session, d: Draft, *, expected_version: int, user_id: str, now: datetime,
                   trace_id: str | None) -> Draft:
    """Retira da fila o item do rascunho SOMENTE se nada pode ter sido transmitido (SCHEDULED, fase NONE e sem
    lease ativo). O item vira WITHDRAWN (fencing invalida qualquer lease residual) e o rascunho volta a DRAFT."""
    if d.version != expected_version:
        raise DomainError(409, "VERSION_CONFLICT", "Rascunho alterado por outra pessoa. Recarregue antes de retirar.")
    if d.status != "SCHEDULED" or not d.current_item_id:
        raise DomainError(409, "DRAFT_NOT_WITHDRAWABLE", f"Rascunho em {d.status}: não há agendamento retirável.")
    item = s.scalar(select(BatchItem).where(BatchItem.id == d.current_item_id).with_for_update())
    lease_active = item is not None and item.lease_expires_at is not None and item.lease_expires_at > now
    if item is None or item.status != "SCHEDULED" or item.submit_phase != "NONE" or lease_active:
        raise DomainError(409, "ITEM_IN_PROGRESS",
                          "O item já está em processamento ou com envio a confirmar; não pode ser retirado agora.")
    item.status = "WITHDRAWN"
    item.finished_at = now
    item.updated_at = now
    item.fencing_token += 1
    d.status = "DRAFT"
    d.current_item_id = None
    d.version += 1
    d.updated_at = now
    d.issues = []
    d.validated_version = None
    d.validated_at = None
    audit(s, now, "draft.withdrawn", company_id=d.company_id, actor_id=user_id, target_type="draft", target_id=d.id,
          details={"item_id": item.id, "batch_id": item.batch_id}, trace_id=trace_id)
    return d


def _official_issues(d: Draft, company: CompanyInfo, production_emission_enabled: bool = False,
                     parametrizacao: dict | None = None) -> list[dict]:
    """Campos obrigatórios da DPS v1.01 (sem valores presumidos)."""
    out: list[dict] = []
    if company.environment == "production" and not production_emission_enabled:
        out.append(_issue("environment", "PRODUCTION_EMISSION_BLOCKED",
                          "Emissão em produção desligada na configuração desta instalação "
                          "(NFSE_PRODUCTION_EMISSION_ENABLED); o rascunho pode ser preparado e editado.", "error"))
    elif company.environment == "production":
        out.append(_issue("environment", "PRODUCTION_REAL", "Produção: a NFS-e emitida terá validade fiscal.", "info"))
        if not d.service_profile_id:
            out.append(_issue("service_profile_id", "SERVICE_PROFILE_REQUIRED_PRODUCTION",
                              "Em produção, a operação precisa de configuração tributária APROVADA: registre a "
                              "configuração desta operação (ou aplique um perfil aprovado) e aprove-a antes de agendar."))
    else:
        out.append(_issue("environment", "HOMOLOGATION", "Produção Restrita: NFS-e sem validade fiscal.", "info"))
    if not d.service_date:
        out.append(_issue("service_date", "SERVICE_DATE_REQUIRED", "Informe dCompet (data de início da prestação)."))
    elif d.competence and d.service_date[:7] != d.competence:
        out.append(_issue("service_date", "SERVICE_DATE_OUTSIDE_COMPETENCE", "dCompet deve pertencer à competência."))
    if not d.service_location_code:
        out.append(_issue("service.location_code", "LOCATION_REQUIRED", "Informe o município da prestação (cLocPrestacao)."))
    if d.service_nbs_code is None:
        out.append(_issue("service.nbs_code", "NBS_RECOMMENDED", "cNBS não informado (opcional no XSD; verificar regra municipal).", "warning"))
    tax = d.tax_settings or {}
    if not (tax.get("approx_tax") or {}).get("mode"):
        out.append(_issue("tax_settings.approx_tax", "APPROX_TAX_REQUIRED", "Informe totTrib (Lei 12.741/2012)."))
    ibs = tax.get("ibs_cbs") or None
    if ibs:
        if not d.service_nbs_code:  # Anexo I, E0322
            out.append(_issue("service.nbs_code", "NBS_REQUIRED_WITH_IBS_CBS",
                              "cNBS é obrigatório quando o grupo IBS/CBS é informado (regra E0322)."))
        imovel = ibs.get("real_estate")
        obra_item = d.service_national_code in CONSTRUCAO_CTRIBNAC
        if imovel and obra_item:
            out.append(_issue("tax_settings.ibs_cbs.real_estate", "REAL_ESTATE_NOT_ALLOWED_FOR_OBRA",
                              "Subitem de obra: o grupo 'imovel' do IBS/CBS não é permitido — use o grupo obra do "
                              "serviço (regra E0931)."))
        elif not obra_item and ibs.get("operation_indicator") in IMOVEL_CINDOP and not imovel:
            out.append(_issue("tax_settings.ibs_cbs.real_estate", "REAL_ESTATE_REQUIRED",
                              f"Operação com bem imóvel (cIndOp {'/'.join(IMOVEL_CINDOP)}): informe o imóvel (cCIB "
                              "ou endereço) (regra E0932)."))
        elif imovel and not obra_item and ibs.get("operation_indicator") not in IMOVEL_CINDOP:
            out.append(_issue("tax_settings.ibs_cbs.real_estate", "REAL_ESTATE_NOT_ALLOWED",
                              f"Grupo 'imovel' só para operações com bem imóvel (cIndOp {'/'.join(IMOVEL_CINDOP)}) "
                              "(regra E0928)."))
        if imovel and not obra_item and not imovel.get("municipality_code"):
            # NT 009 (TCRTCInfoImovel): cMun do imóvel obrigatório. Exigido em qualquer leiaute para que um rascunho
            # salvo ou agendado antes da implantação não falhe depois dela; nunca deduzido de outro campo.
            out.append(_issue("tax_settings.ibs_cbs.real_estate.municipality_code", "REAL_ESTATE_MUNICIPALITY_REQUIRED",
                              "Informe o município do imóvel (imovel/cMun, obrigatório no leiaute da NT 009)."))
    pis_detail = ("pis_cofins_retention", "pis_cofins_base", "pis_rate", "cofins_rate", "pis_amount", "cofins_amount")
    if any(tax.get(k) is not None for k in pis_detail) and not tax.get("pis_cofins_cst"):
        out.append(_issue("tax_settings.pis_cofins_cst", "PIS_COFINS_CST_REQUIRED", "CST obrigatório quando informar PIS/COFINS."))
    perfil = company.fiscal_profile or {}
    out.extend(_paliq_issues(tax, perfil))
    out.extend(_iss_aliquota_issues(tax, perfil, parametrizacao, company.timezone))
    if not company.municipality_code:
        out.append(_issue("company.municipality_code", "COMPANY_MUNICIPALITY_REQUIRED", "Perfil fiscal: município do emitente."))
    if not perfil.get("simples_option"):
        out.append(_issue("company.simples_option", "COMPANY_SIMPLES_REQUIRED", "Perfil fiscal: opSimpNac."))
    if perfil.get("special_regime") is None:
        out.append(_issue("company.special_regime", "COMPANY_SPECIAL_REGIME_REQUIRED", "Perfil fiscal: regEspTrib."))
    return out


def _paliq_issues(tax: dict, perfil: dict) -> list[dict]:
    """pAliq (Anexo I, RN DPS_NFS-e 501–506). A alíquota nunca é calculada; quando informada, estas regras
    oficiais de rejeição são antecipadas localmente."""
    rate = tax.get("iss_rate")
    if rate in (None, ""):
        return []
    out = []
    def add(code: str, rule: str, msg: str) -> None:  # noqa: E306
        out.append(_issue("tax_settings.iss_rate", code, f"{msg} (regra {rule})."))
    if Decimal(str(rate)) > Decimal("5"):
        add("PALIQ_ABOVE_5", "E0595", "Alíquota acima de 5% não é permitida")
    if perfil.get("simples_option") == "2":
        add("PALIQ_NOT_ALLOWED_MEI", "E0600", "Prestador MEI não informa alíquota")
    if tax.get("issqn_taxation") in ("IMMUNE", "EXPORT", "NOT_INCIDENT"):
        add("PALIQ_NOT_ALLOWED_TAXATION", "E0602", "Sem alíquota para imunidade, exportação ou não incidência")
    if perfil.get("special_regime") not in (None, "0"):
        add("PALIQ_NOT_ALLOWED_SPECIAL_REGIME", "E0604", "Sem alíquota com regime especial de tributação")
    return out


AMBIENTES = {"production": "Produção", "restricted": "Produção Restrita"}
REGRAS_CONVENIO = {"E0617", "E0619", "E0621", "E0625", "E0628", "E0631", "E0635", "E0640"}
MOTIVOS_PARAMETRIZACAO = {
    "INCIDENCE_MUNICIPALITY_UNKNOWN": "município de incidência do ISSQN não determinado (confira cTribNac, local da "
                                      "prestação e o município do tomador/prestador)",
    "NOT_CHECKED": "consulta não realizada nesta validação",
    "CORE_UNAVAILABLE": "serviço interno indisponível",
    "INTEGRATION_UNAVAILABLE": "conector NFS-e indisponível",
    "PARAMETRIZACAO_UNAVAILABLE": "a Parametrização oficial não respondeu",
    "PRODUCTION_DISTRIBUTION_DISABLED": "leitura oficial de produção desligada na configuração",
    "CERTIFICATE_NOT_CONFIGURED": "certificado A1 não instalado para este ambiente",
}


def consultar_parametrizacao_iss(core: CoreClient | None, company: CompanyInfo, d: Draft,
                                 customer: dict | None) -> dict | None:
    """Leitura oficial (via core → conector) do convênio do município de INCIDÊNCIA no ambiente e da alíquota
    parametrizada para o serviço na competência. None em simulação. Nunca levanta erro."""
    if company.environment not in OFFICIAL_ENVS:
        return None
    mun = aliquota_iss.municipio_incidencia(d.service_national_code, d.service_location_code,
                                            (customer or {}).get("municipality_code"), company.municipality_code)
    servico = aliquota_iss.codigo_servico_parametrizacao(d.service_national_code, d.service_municipal_code)
    comp = d.competence if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", d.competence or "") else None
    if not mun or core is None:
        return {"environment": company.environment, "municipio": mun,
                "convenio": {"status": "UNAVAILABLE",
                             "detail": "INCIDENCE_MUNICIPALITY_UNKNOWN" if not mun else "CORE_UNAVAILABLE"},
                "aliquota": {"status": "NOT_REQUESTED", "rate": None, "servico": servico, "competencia": comp}}
    return {"environment": company.environment, **core.parametrizacao_iss(company.id, mun, servico, comp)}


def _pct(v: str | None) -> str:
    return f"{Decimal(str(v)):.2f}".replace(".", ",") + "%"


def _municipio(code: str | None) -> dict | None:
    from ctrl_common import dominios  # noqa: PLC0415

    return dominios.municipio(code) if code else None


def _iss_aliquota_issues(tax: dict, perfil: dict, param: dict | None, tz: str) -> list[dict]:
    """pAliq ENVIADO na DPS × alíquota de REFERÊNCIA interna, pela situação oficial (Anexo I, linhas 502–513).
    Cada pendência diz o resultado da consulta e traz orientação própria (sem mandar "corrigir" o que não é erro)."""
    param = param or {"convenio": {"status": "UNAVAILABLE", "detail": "NOT_CHECKED"}}
    conv = param.get("convenio") or {}
    ativo = {"ACTIVE": True, "INACTIVE": False}.get(conv.get("status"))
    st = aliquota_iss.situacao_paliq(perfil, tax, ativo)
    paliq, ref = tax.get("iss_rate"), tax.get("iss_reference_rate")
    tem_paliq, tem_ref = aliquota_iss.informado(paliq), aliquota_iss.informado(ref)
    mun = param.get("municipio")
    info_mun = _municipio(mun)
    nome = f"{info_mun['nome']}/{info_mun['uf']} ({mun})" if info_mun else (mun or "município não determinado")
    amb = AMBIENTES.get(param.get("environment") or "", param.get("environment") or "")
    quando = ""
    if param.get("consulted_at"):
        try:
            quando = datetime.fromisoformat(param["consulted_at"]).astimezone(ZoneInfo(tz)).strftime("%d/%m/%Y %H:%M")
        except ValueError:
            quando = ""
    aliq = param.get("aliquota") or {}
    municipal = aliq.get("rate") if aliq.get("status") == "FOUND" else None
    comp = aliq.get("competencia") or ""
    comp_txt = f"{comp[5:7]}/{comp[:4]}" if len(comp) == 7 else comp
    if municipal:
        txt_mun = (f" Alíquota parametrizada pelo município para o serviço {aliq.get('servico')} em {comp_txt}: "
                   f"{_pct(municipal)}.")
    elif aliq.get("status") == "NOT_FOUND":
        txt_mun = f" A Parametrização não devolveu alíquota para o serviço {aliq.get('servico')} em {comp_txt}."
    elif aliq.get("status") == "UNAVAILABLE":
        txt_mun = " A alíquota parametrizada pelo município não pôde ser consultada agora."
    else:
        txt_mun = ""
    regra = st["rule"]
    por_convenio = regra in REGRAS_CONVENIO
    fonte = (f"convênio de {nome} {'ATIVO' if ativo else 'NÃO ativo'} em {amb} (Parametrização consultada em "
             f"{quando}; a regra é conferida de novo na transmissão)") if por_convenio else ""
    det = {"paliq_status": st["status"], "rule": regra, "possible_rules": st["possible_rules"],
           "convenio": conv.get("status"), "convenio_detail": conv.get("detail"), "municipio": mun,
           "municipio_nome": nome if mun else None, "environment": param.get("environment"),
           "consulted_at": param.get("consulted_at"), "municipal_rate": municipal,
           "municipal_rate_status": aliq.get("status"), "service_code": aliq.get("servico"),
           "competence": comp or None, "dps_rate": paliq if tem_paliq else None,
           "reference_rate": ref if tem_ref else None}
    out: list[dict] = []

    def add(field: str, code: str, sev: str, msg: str, action: str | None = None, rule: str | None = None) -> None:
        out.append({**_issue(field, code, msg, sev), "rule": rule, "action": action, "details": det})

    ref_txt = (f" A alíquota de referência {_pct(ref)} é usada só na estimativa de ISS, retenção e líquido (não vai "
               "na DPS)." if tem_ref else
               " Sem alíquota de referência, ISS retido e líquido estimados ficam sem o ISS até a autorização (não é "
               "ISS zero).")
    if st["status"] == aliquota_iss.PROHIBITED:
        if tem_paliq and por_convenio:  # E0600/E0602/E0604 com pAliq já saem em _paliq_issues
            add("tax_settings.iss_rate", "PALIQ_NOT_ALLOWED_BY_CONVENIO", "error",
                f"A DPS não pode levar pAliq ({_pct(paliq)}): {fonte}. A alíquota será determinada pelo município."
                + txt_mun,
                "Use “Mover para a referência” no campo pAliq: o valor passa para a alíquota de referência (continua "
                "no cálculo estimado) e o pAliq fica em branco. Nada é removido sem a sua ação.", regra)
        elif not tem_paliq:
            motivo = fonte if por_convenio else f"regra {regra}"
            add("tax_settings.iss_reference_rate", "ISS_RATE_SET_BY_MUNICIPALITY", "info",
                f"pAliq não será enviado na DPS ({motivo}). A alíquota será determinada pelo município." + txt_mun
                + ref_txt,
                None if tem_ref else ("Para conferir retenção e líquido, informe a alíquota de referência"
                                      + (f" (ex.: a parametrizada, {_pct(municipal)})" if municipal else "") + "."),
                regra)
    elif st["status"] == aliquota_iss.REQUIRED:
        if not tem_paliq:
            add("tax_settings.iss_rate", "PALIQ_REQUIRED_BY_CONVENIO", "error",
                f"A DPS precisa levar pAliq: {fonte}." + txt_mun,
                "Informe o pAliq" + (f" (“Enviar a referência como pAliq” usa {_pct(ref)})" if tem_ref else "")
                + ". A alíquota de referência sozinha não é enviada.", regra)
        else:
            add("tax_settings.iss_rate", "PALIQ_WILL_BE_SENT", "info",
                f"pAliq {_pct(paliq)} será enviado na DPS (obrigatório: {fonte})." + txt_mun, None, regra)
    elif st["status"] == aliquota_iss.OPTIONAL:
        add("tax_settings.iss_rate", "PALIQ_OPTIONAL", "info",
            (f"pAliq {_pct(paliq)} será enviado na DPS (permitido neste caso)." if tem_paliq else
             "pAliq não será enviado: a Sefin aplicará a alíquota parametrizada do município.")
            + txt_mun + ("" if tem_paliq else ref_txt))
    elif st["possible_rules"]:
        detalhe = conv.get("detail") or ""
        motivo = MOTIVOS_PARAMETRIZACAO.get(detalhe, f"motivo: {detalhe or 'desconhecido'}")
        proib, obrig = st["possible_rules"][0], st["possible_rules"][-1]
        add("tax_settings.iss_rate", "PALIQ_PARAMETRIZACAO_UNAVAILABLE", "warning",
            f"Não foi possível confirmar na Parametrização a situação do convênio de {nome} em {amb} ({motivo}). "
            f"Por isso não se sabe se o pAliq é proibido ({proib}) ou obrigatório ({obrig}). "
            + (f"A DPS levará pAliq {_pct(paliq)}: se o convênio estiver ativo, a transmissão será bloqueada antes "
               "do envio." if tem_paliq else
               "A DPS irá sem pAliq: se o convênio não estiver ativo, a transmissão será bloqueada antes do envio.")
            + " Os valores exibidos são estimativas.",
            "Nada precisa ser alterado agora: valide de novo quando a consulta for possível. A regra é conferida na "
            "transmissão e nada é enviado em desacordo com ela.")
    if tem_ref and tem_paliq and Decimal(str(ref)) != Decimal(str(paliq)):
        add("tax_settings.iss_reference_rate", "ISS_REFERENCE_DIFFERS_FROM_PALIQ", "warning",
            f"Alíquota de referência ({_pct(ref)}) diferente do pAliq enviado ({_pct(paliq)}): a estimativa usa o "
            "pAliq, que é o que a Sefin aplica; a referência não é usada.",
            "Confira qual alíquota é a correta; se o pAliq estiver certo, a referência pode ficar em branco.")
    if tem_ref and not tem_paliq and municipal and Decimal(str(ref)) != Decimal(municipal):
        add("tax_settings.iss_reference_rate", "ISS_REFERENCE_DIFFERS_FROM_MUNICIPAL", "warning",
            f"Alíquota de referência ({_pct(ref)}) diferente da parametrizada pelo município ({_pct(municipal)}) para "
            f"o serviço {aliq.get('servico')} em {comp_txt}. Sem pAliq, a Sefin aplicará a do município: ISS, "
            "retenção e líquido oficiais podem divergir da estimativa.",
            f"Confira a alíquota de referência; se a do município estiver correta, ajuste-a para {_pct(municipal)}.")
    return out


def retention_summary(d: Draft) -> dict:
    """Total retido e líquido do rascunho pela fórmula oficial (domain/retencoes.py)."""
    return retencoes.resumo(d.amount, d.discount_unconditional, d.discount_conditional, d.deductions, d.tax_settings)


def draft_out(d: Draft, deletion: dict | None = None) -> dict:
    """deletion: resultado de avaliar_exclusao já calculado (listas calculam em lote); sem ele, calcula aqui."""
    if deletion is None and (s := object_session(d)) is not None:
        deletion = avaliar_exclusao(d, itens_por_rascunho(s, d.company_id, [d.id])[d.id])
    return {
        "id": d.id,
        "customer_id": d.customer_id,
        "customer": d.customer_snapshot,
        "source_document_id": d.source_document_id,
        "status": d.status,
        "version": d.version,
        "competence": d.competence,
        "service_date": d.service_date,
        "service_profile_id": d.service_profile_id,
        "service_profile_version": d.service_profile_version,
        "origin": {k: v for k, v in (d.origin or {}).items() if k != "copied_operation"} or None,
        "service": {
            "national_code": d.service_national_code,
            "municipal_code": d.service_municipal_code,
            "description": d.service_description,
            "nbs_code": d.service_nbs_code,
            "location_code": d.service_location_code,
            "obra_code": d.service_obra_code,
            "obra_address": d.service_obra_address,
            **{k: (d.service_extra or {}).get(k) for k in EXTRA_KEYS},
        },
        "amount": money(d.amount),
        "deductions": money(d.deductions),
        "unconditional_discount": money(d.discount_unconditional),
        "conditional_discount": money(d.discount_conditional),
        "tax_settings": {k: (d.tax_settings or {}).get(k) for k in TAX_KEYS},
        "retention_summary": retention_summary(d),
        "issues": pendencias.detalhar_todas(d.issues, d) if d.validated_version == d.version else [],
        "validation": validation_state(d),
        "editable": d.status in EDITABLE_STATUSES,
        "environment": d.environment,
        "current_item_id": d.current_item_id,
        "deletion": deletion,
        "created_at": d.created_at,
        "updated_at": d.updated_at,
    }
