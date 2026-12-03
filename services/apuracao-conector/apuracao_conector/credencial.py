"""Credencial de API de um órgão (client_id/client_secret), cifrada no conector e guardada como envelope pelo core.

O envelope só abre com: as chaves do cofre (só o conector tem) E o mesmo dono (empresa, órgão, ambiente, raiz).
Nenhuma rota devolve a credencial; a impressão (hash curto do client_id) só identifica qual está cadastrada.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from dataclasses import dataclass

from ctrl_common.cofre import Cofre, EnvelopeInvalido

ORGAOS = ("CBS", "IBS")
AMBIENTES = ("mock", "restricted", "production")


@dataclass(frozen=True)
class Dono:
    company_id: str
    orgao: str
    ambiente: str
    cnpj_raiz: str

    def aad(self) -> bytes:
        if self.orgao not in ORGAOS or self.ambiente not in AMBIENTES:
            raise ValueError("órgão ou ambiente inválido")
        if len(self.cnpj_raiz) != 8:
            raise ValueError("raiz do CNPJ deve ter 8 caracteres")
        return f"ctrl-apuracao/v1|{self.orgao}|{self.company_id}|{self.ambiente}|{self.cnpj_raiz}".encode()


@dataclass(frozen=True)
class Credencial:
    client_id: str
    client_secret: str

    def __repr__(self) -> str:  # nunca expor em logs ou tracebacks
        return "Credencial(client_id=***, client_secret=***)"

    __str__ = __repr__

    def impressao(self) -> str:
        return hashlib.sha256(self.client_id.encode()).hexdigest()[:12]


def cifrar(cofre: Cofre, dono: Dono, cred: Credencial) -> dict:
    corpo = json.dumps({"client_id": cred.client_id, "client_secret": cred.client_secret}).encode()
    env = cofre.cifrar(corpo, dono.aad())
    return {"envelope": base64.b64encode(env).decode(), "kid": cofre.kid_de(env), "impressao": cred.impressao()}


def abrir(cofre: Cofre, dono: Dono, envelope_b64: str) -> Credencial:
    try:
        env = base64.b64decode(envelope_b64, validate=True)
    except (binascii.Error, ValueError):
        raise EnvelopeInvalido("envelope não está em base64") from None
    dados = json.loads(cofre.decifrar(env, dono.aad()))
    return Credencial(client_id=dados["client_id"], client_secret=dados["client_secret"])


def recifrar(cofre: Cofre, dono: Dono, envelope_b64: str) -> dict:
    """Troca de chave: abre com a chave antiga (ainda configurada) e cifra com a atual."""
    return cifrar(cofre, dono, abrir(cofre, dono, envelope_b64))
