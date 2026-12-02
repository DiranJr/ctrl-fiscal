"""Prontidão da calculadora RTC vista pelo código do fiscal-api (mesmo cliente, mesma URL, mesma rede).

Roda DENTRO da imagem do fiscal-api, lida pela entrada padrão (a imagem não precisa conter este arquivo):
    docker run --rm -i --network <rede-rtc> -e RTC_CALCULATOR_URL=... --entrypoint python <imagem-fiscal-api> - < deploy/rtc-sonda.py
    docker exec -i <container-fiscal-api> python - < deploy/rtc-sonda.py

Dados fictícios e fixos; nenhum CNPJ, certificado, documento ou banco. Duas chamadas reais:
  1. GET  indicadores da operação (lista não vazia);
  2. POST base IBS/CBS da NFS-e: 15.000,00 - 0,00 - 300,00 - 97,50 - 450,00 = 14.152,50.
Repete até o prazo (a JVM da calculadora leva cerca de 40 s para subir). Sai 0 só se as duas conferirem.
"""
import os
import sys
import time
from decimal import Decimal

from ctrl_fiscal.rtc import RtcBaseNfse, RtcClient

URL = os.environ.get("RTC_CALCULATOR_URL", "http://rtc-calculator:8080/api/calculadora")
PRAZO = int(os.environ.get("RTC_SONDA_PRAZO", "180"))
ESPERADA = Decimal("14152.50")


def uma_vez(cliente):
    ind = cliente.call("GET", "/nfse/indicador-operacao",
                       params={"nbs": "101011100", "dataOcorrenciaFatoGerador": "2026-10-08"})
    if not isinstance(ind["data"], list) or not ind["data"]:
        raise RuntimeError("indicadores: lista vazia")
    corpo = RtcBaseNfse(year=2026, opSimpNac="1", situacao="comum", vServ=Decimal("15000.00"),
                        vDescIncond=Decimal("0.00"), vISSQN=Decimal("300.00"), vPIS=Decimal("97.50"),
                        vCOFINS=Decimal("450.00"), ajustes=[])
    base = cliente.base_nfse(corpo)
    valor = base["data"].get("baseRG") if isinstance(base["data"], dict) else None
    if valor != ESPERADA:
        raise RuntimeError(f"base: esperada {ESPERADA}, recebida {valor}")
    return len(ind["data"]), valor, ind.get("app_version"), ind.get("db_version")


def main():
    cliente = RtcClient(URL)
    fim = time.monotonic() + PRAZO
    ultimo = ""
    while True:
        try:
            n, valor, app, db = uma_vez(cliente)
            print(f"RTC pronta em {URL}: {n} indicadores; base {valor}; versão app={app or '-'} base={db or '-'}")
            return 0
        except Exception as exc:  # noqa: BLE001
            ultimo = f"{type(exc).__name__}: {getattr(exc, 'detail', None) or exc}"
        if time.monotonic() >= fim:
            print(f"RTC NÃO pronta em {URL} após {PRAZO}s: {ultimo}", file=sys.stderr)
            return 1
        time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
