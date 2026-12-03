"""Leiaute da DPS em uso por ambiente: estrutura ANTIGA (até a implantação da NT 009) ou NT009 (releases 1 e 2).

Por que existe: a NT 009 muda a ESTRUTURA da DPS mantendo versao="1.01" (finNFSe/indDest/dest em infDPS, xDescServ
no fim de cServ, vDedRed → vAjusteBC, CST/cClassTrib em IBSCBS/valores/trib, imovel com cMun). Nem o atributo versao
nem a dCompet dizem qual estrutura o servidor oficial aceita: o que decide é a IMPLANTAÇÃO em cada ambiente.

Fontes (docs/oficial/nt009-20261203/manifesto.json):
- Produção restrita: release 1 em 20/10/2026 e release 2 em 24/11/2026 (XSD prodrest 20261124) — já implantados.
- Produção: releases 1, 2 e 3 previstos para 07/12/2026 e release 4 para 24/12/2026 (notícia CGNFS-e de 25/11/2026,
  atualizada em 27/11/2026). Previsão, não confirmação: a troca em produção é decidida pela operação, nunca presumida.
- XSD de PRODUÇÃO da nova estrutura não publicado até 03/12/2026: a nova estrutura valida contra o pacote de produção
  restrita 20261124, o contrato publicado mais recente. O release 3 (condomínios, série na chave, emitRepres) não tem
  XSD publicado e não é implementado.

Seleção (por ambiente, no instante do envio):
- NFSE_LEIAUTE_RESTRICTED: ANTIGO | NT009 (padrão NT009: a produção restrita já opera a nova estrutura).
- NFSE_LEIAUTE_PRODUCTION: ANTIGO | NT009 (padrão ANTIGO: nada muda em produção sem decisão explícita).
- NFSE_LEIAUTE_PRODUCTION_NT009_DESDE: instante ISO-8601 COM fuso (ex.: 2026-12-07T00:00:00-03:00). Com
  NFSE_LEIAUTE_PRODUCTION=ANTIGO, a nova estrutura passa a valer a partir desse instante (relógio do envio). Permite
  instalar o pacote antes da virada sem ativar a nova estrutura antes da hora.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ctrl_common import dominios
from ctrl_common.config import ConfigError

XSD_DIR = Path(__file__).resolve().parent / "xsd"
ANTIGO, NT009 = dominios.ANTIGO, dominios.NT009
CODIGOS = (ANTIGO, NT009)

# Tabelas oficiais de cIndOp e de cIndOp de imóveis: fonte única em ctrl_common/dominios (Anexo C v1.01 e
# Anexo VII v1.03.00 da NT 009, gerado por scripts/gerar_cindop_nt009.py).
CINDOP_ANTIGO = dominios.cindop_antigo()
CINDOP_NT009 = dominios.cindop_nt009()


@dataclass(frozen=True)
class Leiaute:
    codigo: str
    descricao: str
    xsd: dict  # ambiente -> diretório do pacote XSD
    cindop: frozenset
    imovel_cindop: tuple  # E0928/E0932: cIndOp de operações com imóveis

    def xsd_dps(self, environment: str) -> Path:
        return XSD_DIR / self.xsd[environment] / "DPS_v1.01.xsd"

    def xsd_evento(self, environment: str) -> Path:
        return XSD_DIR / self.xsd[environment] / "pedRegEvento_v1.01.xsd"


LEIAUTES = {
    ANTIGO: Leiaute(ANTIGO, "DPS v1.01 anterior à NT 009 (XSD produção 20260209 / produção restrita 20260727)",
                    {"production": "producao-v1.01-20260209", "restricted": "prodrest-v1.01-20260727"},
                    CINDOP_ANTIGO, dominios.CINDOP_IMOVEL_ANTIGO),
    NT009: Leiaute(NT009, "DPS v1.01 com a NT 009 releases 1 e 2 (XSD produção restrita 20261124)",
                   {"production": "prodrest-v1.01-20261124", "restricted": "prodrest-v1.01-20261124"},
                   CINDOP_NT009, dominios.CINDOP_IMOVEL_NT009),
}


@dataclass(frozen=True)
class SelecaoLeiaute:
    restricted: str = NT009
    production: str = ANTIGO
    production_nt009_desde: datetime | None = None

    def validate(self) -> None:
        for nome, v in (("NFSE_LEIAUTE_RESTRICTED", self.restricted), ("NFSE_LEIAUTE_PRODUCTION", self.production)):
            if v not in CODIGOS:
                raise ConfigError(f"{nome} deve ser ANTIGO ou NT009")
        if self.production_nt009_desde is not None:
            if self.production_nt009_desde.tzinfo is None:
                raise ConfigError("NFSE_LEIAUTE_PRODUCTION_NT009_DESDE exige fuso horário (ex.: -03:00)")
            if self.production == NT009:
                raise ConfigError("NFSE_LEIAUTE_PRODUCTION_NT009_DESDE só faz sentido com NFSE_LEIAUTE_PRODUCTION=ANTIGO")

    def para(self, environment: str, agora: datetime) -> Leiaute:
        if environment == "restricted":
            return LEIAUTES[self.restricted]
        if environment == "production":
            if self.production == NT009:
                return LEIAUTES[NT009]
            if self.production_nt009_desde is not None and agora >= self.production_nt009_desde:
                return LEIAUTES[NT009]
            return LEIAUTES[ANTIGO]
        raise ValueError("ambiente oficial inválido")

    def descrever(self, agora: datetime) -> dict:
        """Situação para a tela de integração e para o registro de operação (sem dados sensíveis)."""
        return {
            "restricted": self.para("restricted", agora).codigo,
            "production": self.para("production", agora).codigo,
            "production_configured": self.production,
            "production_nt009_since": self.production_nt009_desde.isoformat() if self.production_nt009_desde else None,
        }


def ler_instante(texto: str | None) -> datetime | None:
    if not texto:
        return None
    try:
        return datetime.fromisoformat(texto.strip())
    except ValueError:
        raise ConfigError("NFSE_LEIAUTE_PRODUCTION_NT009_DESDE: use ISO-8601 com fuso (ex.: 2026-12-07T00:00:00-03:00)") from None
