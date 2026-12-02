"""Correspondência entre a NFS-e encontrada pela consulta da DPS e a operação que ESTE envio transmitiria.

A consulta `/dps/{Id}` encontra a nota pelo Id DPS (município, CNPJ, série e número). O mesmo Id pode ter sido usado
por outro emissor do mesmo CNPJ (outro sistema, numeração reiniciada, banco restaurado de backup). Antes de registrar
a nota encontrada como resultado deste envio, os campos que identificam a operação na DPS embutida na NFS-e são
comparados com os da DPS montada a partir do mesmo snapshot. O dhEmi não entra: é gerado a cada transmissão.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from lxml import etree

from . import dps as dps_mod

NS = "{http://www.sped.fazenda.gov.br/nfse}"
# Campos comparados (caminhos relativos a infDPS).
CAMPOS = {
    "tpAmb": "tpAmb",
    "serie": "serie",
    "nDPS": "nDPS",
    "dCompet": "dCompet",
    "prestador": ("prest/CNPJ", "prest/CPF"),
    "tomador": ("toma/CNPJ", "toma/CPF", "toma/NIF", "toma/cNaoNIF"),
    "vServ": "valores/vServPrest/vServ",
}
_PARSER = dict(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _texto(inf, caminho) -> str | None:  # noqa: ANN001
    caminhos = caminho if isinstance(caminho, tuple) else (caminho,)
    for c in caminhos:
        v = inf.findtext("/".join(f"{NS}{p}" for p in c.split("/")))
        if v is not None and v.strip():
            return v.strip()
    return None


def _normalizar(campo: str, valor: str | None) -> str | None:
    if valor is None:
        return None
    if campo == "vServ":
        try:
            return str(Decimal(valor).quantize(Decimal("0.01")))
        except InvalidOperation:
            return valor
    if campo in ("nDPS", "serie"):
        return valor.lstrip("0") or "0"
    return valor


def campos(inf) -> dict[str, str | None]:  # noqa: ANN001
    return {nome: _normalizar(nome, _texto(inf, caminho)) for nome, caminho in CAMPOS.items()}


def referencia(payload: dict, environment: str, dps: dict) -> dict[str, str | None] | None:
    """Campos da DPS que este envio transmite (mesmo construtor do envio). None se não for possível montar."""
    try:
        montada = dps_mod.montar(payload, environment=environment, serie=dps["series"], numero=int(dps["number"]),
                                 agora=datetime.now(timezone.utc))
        inf = etree.fromstring(montada.xml, etree.XMLParser(**_PARSER)).find(f"{NS}infDPS")
    except Exception:  # noqa: BLE001 - sem referência confiável, a nota encontrada não é vinculada
        return None
    return campos(inf) if inf is not None else None


def conferir(nfse_xml: bytes | None, ref: dict[str, str | None] | None) -> tuple[str, list[str]]:
    """CONFERE | DIVERGE | SEM_XML | SEM_REFERENCIA, com a lista de campos divergentes."""
    if not nfse_xml:
        return "SEM_XML", []
    if ref is None:
        return "SEM_REFERENCIA", []
    try:
        root = etree.fromstring(nfse_xml, etree.XMLParser(**_PARSER))
    except etree.XMLSyntaxError:
        return "SEM_XML", []
    inf = root.find(f".//{NS}DPS/{NS}infDPS")
    if inf is None:
        return "SEM_XML", []
    achados = campos(inf)
    divergentes = [nome for nome in CAMPOS if achados.get(nome) != ref.get(nome)]
    return ("DIVERGE", divergentes) if divergentes else ("CONFERE", [])
