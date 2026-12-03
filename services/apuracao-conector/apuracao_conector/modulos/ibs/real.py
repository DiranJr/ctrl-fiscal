"""Provedor REAL do IBS: bloqueado em código (sem URL base nem especificação de download publicadas)."""
from __future__ import annotations

from ..base import ModuloBloqueado
from . import contrato


class ProvedorIbsReal:
    simulado = False

    def __init__(self, ambiente: str) -> None:
        self.ambiente = ambiente

    def bloqueios(self) -> list[str]:
        return contrato.bloqueios_reais(self.ambiente)

    def solicitar_arquivo(self, cred, cnpj: str, inicio: str, fim: str) -> dict:  # noqa: ANN001
        raise ModuloBloqueado("CONTRATO_NAO_CONFIRMADO", self.bloqueios())
