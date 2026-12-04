"""Provedor REAL da CBS: bloqueado em código nesta versão.

Não há cliente HTTP aqui de propósito: o formato do /token e o endereço da produção restrita não foram publicados, e
nada é adivinhado. Quando o contrato for confirmado, o cliente entra numa etapa própria, com testes contra o contrato.
"""
from __future__ import annotations

from ..base import ModuloBloqueado
from . import contrato


class ProvedorCbsReal:
    simulado = False

    def __init__(self, ambiente: str) -> None:
        self.ambiente = ambiente

    def _bloquear(self, api: str | None = None) -> None:
        raise ModuloBloqueado("CONTRATO_NAO_CONFIRMADO", contrato.bloqueios_reais(self.ambiente, api))

    def testar_autenticacao(self, cred) -> dict:  # noqa: ANN001
        self._bloquear()

    def solicitar(self, cred, api: str, cnpj_raiz: str) -> dict:  # noqa: ANN001
        self._bloquear(api)

    def situacao(self, cred, tiquete: str) -> dict:  # noqa: ANN001
        self._bloquear()

    def baixar(self, cred, tiquete: str) -> bytes:  # noqa: ANN001
        self._bloquear()
