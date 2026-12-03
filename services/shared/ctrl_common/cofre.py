"""Cofre de envelopes: AES-256-GCM com chave identificada (kid), AAD obrigatório e troca de chave.

Usado pelo conector da apuração assistida: o segredo é cifrado dentro do conector (único serviço com as chaves) e o
envelope é guardado por outro serviço, que não consegue abri-lo. O AAD amarra o envelope ao seu dono (empresa, órgão,
ambiente e raiz do CNPJ): o mesmo envelope não abre em outro workspace, ambiente ou raiz.

Formato do envelope: 0x02 | len(kid) (1 byte) | kid (ASCII) | nonce (12) | texto cifrado + tag (16).
Chaves: "kid1:base64,kid2:base64" (32 bytes cada). A chave atual cifra; todas as listadas decifram (troca sem parada).
"""
from __future__ import annotations

import base64
import binascii
import os
import re

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMATO = 2
_KID = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")


class CofreIndisponivel(Exception):
    """Sem chave configurada: nada é cifrado nem decifrado (sem fallback em texto aberto)."""


class EnvelopeInvalido(Exception):
    """Envelope adulterado, de outro dono (AAD diferente), de chave desconhecida ou em formato desconhecido.

    A mensagem nunca traz o conteúdo do envelope nem o AAD."""


def ler_chaves(texto: str | None) -> dict[str, bytes]:
    """'kid1:b64,kid2:b64' -> {kid: chave de 32 bytes}. Recusa kid repetido, inválido ou chave de tamanho errado."""
    chaves: dict[str, bytes] = {}
    for parte in (texto or "").replace("\n", ",").split(","):
        parte = parte.strip()
        if not parte:
            continue
        kid, sep, b64 = parte.partition(":")
        if not sep or not _KID.match(kid):
            raise ValueError("chave do cofre sem identificador válido (formato kid:base64)")
        if kid in chaves:
            raise ValueError(f"identificador de chave repetido: {kid}")
        try:
            chave = base64.b64decode(b64.strip(), validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(f"chave {kid} não está em base64") from None
        if len(chave) != 32:
            raise ValueError(f"chave {kid} deve ter 32 bytes")
        chaves[kid] = chave
    return chaves


class Cofre:
    def __init__(self, chaves: dict[str, bytes], atual: str | None = None) -> None:
        if chaves and atual is None:
            if len(chaves) != 1:
                raise ValueError("várias chaves no cofre: informe qual é a atual")
            atual = next(iter(chaves))
        if atual is not None and atual not in chaves:
            raise ValueError("a chave atual do cofre não está entre as chaves configuradas")
        self._aeads = {kid: AESGCM(chave) for kid, chave in chaves.items()}
        self.atual = atual

    @property
    def disponivel(self) -> bool:
        return self.atual is not None

    def cifrar(self, dados: bytes, aad: bytes) -> bytes:
        if not self.disponivel:
            raise CofreIndisponivel("cofre sem chave")
        if not aad:
            raise ValueError("AAD obrigatório")
        kid = self.atual.encode("ascii")
        nonce = os.urandom(12)
        return bytes([FORMATO, len(kid)]) + kid + nonce + self._aeads[self.atual].encrypt(nonce, dados, aad)

    @staticmethod
    def kid_de(envelope: bytes) -> str:
        if len(envelope) < 2 or envelope[0] != FORMATO:
            raise EnvelopeInvalido("formato de envelope desconhecido")
        n = envelope[1]
        kid = envelope[2:2 + n]
        if len(kid) != n or not _KID.match(kid.decode("ascii", "replace")):
            raise EnvelopeInvalido("envelope sem identificador de chave válido")
        return kid.decode("ascii")

    def decifrar(self, envelope: bytes, aad: bytes) -> bytes:
        if not self.disponivel:
            raise CofreIndisponivel("cofre sem chave")
        kid = self.kid_de(envelope)
        aead = self._aeads.get(kid)
        if aead is None:
            raise EnvelopeInvalido("envelope cifrado com chave que este cofre não tem")
        corpo = envelope[2 + len(kid):]
        if len(corpo) < 12 + 16:
            raise EnvelopeInvalido("envelope truncado")
        try:
            return aead.decrypt(corpo[:12], corpo[12:], aad)
        except InvalidTag:
            raise EnvelopeInvalido("envelope adulterado ou de outro dono") from None

    def precisa_recifrar(self, envelope: bytes) -> bool:
        return self.kid_de(envelope) != self.atual
