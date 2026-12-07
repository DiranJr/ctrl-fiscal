"""Cache dos tokens do Receita Integra, só no conector (nunca sai daqui nem vai para log).

Regras publicadas: token de 1 hora e no máximo 2 tokens por hora por credencial ("Deverá ser implementado um cache
para reutilização do token"). Por isso:
- um token por credencial (client_id + hash do segredo: trocar o segredo nunca reaproveita o token da anterior),
  reaproveitado até 5 minutos antes de expirar;
- pedidos simultâneos da mesma credencial esperam o primeiro (trava por credencial): um único POST /token;
- guarda local do limite: com 2 tokens pedidos na última hora, o terceiro NÃO é pedido (o pedido conta mesmo se a
  resposta se perder: o servidor pode tê-lo emitido);
- reiniciar o conector perde o cache (ele não tem banco): cada reinício pode custar 1 dos 2 tokens da hora.
"""
from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import TypeVar

from ..base import ErroOrgao
from . import contrato

MARGEM_SEGUNDOS = 300  # renova 5 min antes de expirar
RENOVA_APOS_SEGUNDOS = 300  # 401 com token do cache: só renova se ele tinha mais de 5 min (senão não é expiração)
T = TypeVar("T")


class Token:
    __slots__ = ("valor", "ate", "obtido")

    def __init__(self, valor: str, ate: datetime, obtido: datetime) -> None:
        self.valor, self.ate, self.obtido = valor, ate, obtido

    def __repr__(self) -> str:
        return f"Token(***, ate={self.ate.isoformat()})"


class CacheTokens:
    def __init__(self, clock, pedir: Callable[[object], tuple[str, int]], limite_hora: int = contrato.TOKENS_POR_HORA,
                 ) -> None:  # noqa: ANN001
        """pedir(cred) -> (access_token, expires_in em segundos). Lança ErroOrgao/NaoEnviado do provedor."""
        self.clock = clock
        self._pedir = pedir
        self._limite = limite_hora
        self._trava = threading.Lock()
        self._travas: dict[tuple[str, str], threading.Lock] = {}
        self._tokens: dict[tuple[str, str], Token] = {}
        self._pedidos: dict[tuple[str, str], list[datetime]] = {}

    @staticmethod
    def chave(cred) -> tuple[str, str]:  # noqa: ANN001
        return cred.client_id, hashlib.sha256(cred.client_secret.encode()).hexdigest()

    def _trava_de(self, chave: tuple[str, str]) -> threading.Lock:
        with self._trava:
            return self._travas.setdefault(chave, threading.Lock())

    def obter(self, cred, renovar: bool = False) -> tuple[Token, bool]:  # noqa: ANN001
        """(token, reaproveitado). renovar=True descarta o do cache (token recusado com 401)."""
        chave = self.chave(cred)
        with self._trava_de(chave):
            agora = self.clock.now()
            atual = self._tokens.get(chave)
            if not renovar and atual is not None and atual.ate > agora:
                return atual, True
            self._tokens.pop(chave, None)
            recentes = [t for t in self._pedidos.get(chave, []) if t > agora - timedelta(hours=1)]
            if len(recentes) >= self._limite:
                libera = min(recentes) + timedelta(hours=1)
                raise ErroOrgao(429, "LIMITE_TOKEN_LOCAL",
                                f"{self._limite} tokens já foram pedidos na última hora com esta credencial (limite do "
                                f"Receita Integra): nenhum pedido foi feito. Novo token a partir de "
                                f"{libera.astimezone().strftime('%H:%M')}.")
            self._pedidos[chave] = [*recentes, agora]
            valor, expira_em = self._pedir(cred)
            ate = agora + timedelta(seconds=max(60, int(expira_em) - MARGEM_SEGUNDOS))
            tok = Token(valor, ate, agora)
            self._tokens[chave] = tok
            return tok, False

    def com_token(self, cred, fn: Callable[[str], T]) -> T:  # noqa: ANN001
        """Executa fn(token). 401 com token do cache com mais de 5 min: descarta e renova UMA vez."""
        tok, reaproveitado = self.obter(cred)
        try:
            return fn(tok.valor)
        except ErroOrgao as exc:
            if (exc.status != 401 or not reaproveitado
                    or self.clock.now() - tok.obtido < timedelta(seconds=RENOVA_APOS_SEGUNDOS)):
                raise
        tok, _ = self.obter(cred, renovar=True)
        return fn(tok.valor)

    def descartar(self, cred) -> None:  # noqa: ANN001
        with self._trava_de(self.chave(cred)):
            self._tokens.pop(self.chave(cred), None)
