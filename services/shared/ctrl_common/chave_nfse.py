"""Chave de acesso da NFS-e (50 posições, sem o literal "NFS" do atributo Id). Só formato; nenhuma regra fiscal.

Dois formatos convivem e TODOS os pontos do fluxo (API, importação, consulta, cancelamento, reconciliação, QR Code,
nomes de arquivo) devem aceitar ambos — nunca reescrever nem "corrigir" a chave recebida:

- XSD publicado (TSChaveNFSe): produção 20260209 = [0-9]{50}; produção restrita 20261124 =
  [0-9]{6}([0-9A-Z]{14})[0-9]{30} (CNPJ alfanumérico). O primeiro é caso particular do segundo.
- NT 009 v1.02, item 2.17 (release 3, SEM XSD publicado até 03/12/2026): Mun(7) + AmbGer(1) + TpInsc(1) +
  Inscrição(14) + nNFSe(13) + AnoMes(4) + Série da DPS(5) + Código aleatório ALFANUMÉRICO(4) + DV(1).

A chave da DPS (Id "DPS" + 42 posições) NÃO muda com a NT 009 (TSIdDPS igual nos XSDs) e não passa por aqui.
"""
from __future__ import annotations

import re

PADRAO_XSD = r"[0-9]{6}[0-9A-Z]{14}[0-9]{30}"
PADRAO_RELEASE3 = r"[0-9]{9}[0-9A-Z]{14}[0-9]{22}[0-9A-Z]{4}[0-9]"
PADRAO = f"(?:{PADRAO_XSD}|{PADRAO_RELEASE3})"
PATTERN = f"^{PADRAO}$"  # para Field/Query (pydantic) e contratos OpenAPI

_XSD = re.compile(PADRAO_XSD)
_R3 = re.compile(PADRAO_RELEASE3)


def chave_valida(valor: str | None) -> bool:
    v = valor or ""
    return bool(_XSD.fullmatch(v) or _R3.fullmatch(v))


def formato_release3(valor: str | None) -> bool:
    """Chave que só a composição do release 3 admite (letra no código aleatório): o XSD publicado ainda a recusa."""
    v = valor or ""
    return bool(_R3.fullmatch(v)) and not _XSD.fullmatch(v)


def sem_prefixo(id_nfse: str | None) -> str:
    """Id do infNFSe ("NFS" + chave) → chave. Não altera nada além do prefixo."""
    v = (id_nfse or "").strip()
    return v[3:] if v.startswith("NFS") else v
