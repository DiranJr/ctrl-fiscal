"""Adaptador de consulta/conferência RTC. Não é usado para autorizar uma DPS."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ctrl_common.problems import ProblemError

UPSTREAM_REVISION = "0d4b073da96db8d015e50736d1552bbc7623224e"
SOURCE = "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular"
Digits9 = Annotated[str, Field(pattern=r"^[0-9]{9}$")]
Digits6 = Annotated[str, Field(pattern=r"^[0-9]{6}$")]
Money = Annotated[Decimal, Field(ge=0, max_digits=15, decimal_places=2)]
# Alíquota em percentual com até 4 casas decimais (leiaute IBS/CBS: TDec_0302_04).
Rate = Annotated[Decimal, Field(ge=0, le=100, max_digits=7, decimal_places=4)]
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class RtcClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: date
    nbs: Digits9
    cIndOp: Digits6 | None = None
    cClassTrib: Digits6 | None = None
    cTribNac: Annotated[str, Field(pattern=r"^(?:[0-9]{4}|[0-9]{6})$")] | None = None

    @model_validator(mode="after")
    def pair(self):
        if bool(self.cIndOp) != bool(self.cClassTrib):
            raise ValueError("Informe cIndOp e cClassTrib juntos para conferir a combinação.")
        return self


class NominalRates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cbs: Rate
    ibsEstadual: Rate
    ibsMunicipal: Rate


class RtcCalculation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    occurred_at: datetime
    municipality: Annotated[int, Field(ge=1000000, le=9999999)]
    uf: Annotated[str, Field(pattern=r"^(AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)$")]
    nbs: Digits9
    cst: Annotated[str, Field(pattern=r"^[0-9]{3}$")]
    cClassTrib: Digits6
    base: Money
    nominal_rates: NominalRates | None = None

    @model_validator(mode="after")
    def valid_period(self):
        if self.occurred_at.utcoffset() is None:
            raise ValueError("Data do fato gerador precisa incluir o fuso horário.")
        if self.occurred_at.microsecond:
            # O leiaute (dhFatoGerador) é AAAA-MM-DDThh:mm:ss±hh:mm: fração de segundo não é arredondada em silêncio.
            raise ValueError("Data/hora do fato gerador sem frações de segundo (AAAA-MM-DDThh:mm:ss±hh:mm).")
        if (self.occurred_at.year >= 2027) != (self.nominal_rates is not None):
            raise ValueError("Em 2027 ou depois informe as três alíquotas para simulação; antes de 2027 não as informe.")
        return self


class RtcClient:
    def __init__(self, url: str, *, transport: httpx.BaseTransport | None = None):
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("URL interna RTC inválida")
        self.url = url.rstrip("/")
        self.transport = transport

    def call(self, method: str, path: str, *, params=None, body=None) -> dict:
        # URL só vem da configuração do servidor. Sem cookies, tokens ou certificados do contribuinte.
        try:
            with httpx.Client(transport=self.transport, timeout=httpx.Timeout(15, connect=3),
                              follow_redirects=False, trust_env=False) as client:
                with client.stream(method, self.url + path, params=params, json=body) as response:
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        content.extend(chunk)
                        if len(content) > 2_000_000:
                            raise ProblemError(502, "RTC_INVALID_RESPONSE", "Resposta da calculadora excedeu o limite.")
                    if response.status_code in (400, 404, 422):
                        motivo = rejection_reason(bytes(content))
                        texto = (motivo or {}).get("detail") or (motivo or {}).get("title")
                        raise ProblemError(
                            422, "RTC_INPUT_REJECTED",
                            f"A calculadora recusou a consulta (HTTP {response.status_code})"
                            + (f": {texto}" if texto else ". Confira os códigos, a data e a base."),
                            errors=[{"field": None, "code": f"RTC_HTTP_{response.status_code}",
                                     "message": texto or "Recusa sem motivo informado pela calculadora."}])
                    if response.status_code != 200:
                        raise ProblemError(503, "RTC_UNAVAILABLE", "Calculadora RTC indisponível; nenhum dado fiscal foi alterado.")
                    data = json.loads(content, parse_float=Decimal,
                                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Número não finito")))
                    if not isinstance(data, (dict, list)):
                        raise ValueError("Resposta não estruturada")
                    return {"data": data, "app_version": response.headers.get("X-CALC-APP-VERSION"),
                            "db_version": response.headers.get("X-CALC-DB-VERSION"),
                            "simulation_warning": response.headers.get("x-warning-dados-simulados")}
        except (httpx.HTTPError, ValueError) as exc:
            raise ProblemError(503, "RTC_UNAVAILABLE", "Não foi possível consultar a calculadora RTC.") from exc

    def classifications(self, body: RtcClassification) -> dict:
        params = {"nbs": body.nbs, "dataOcorrenciaFatoGerador": body.on.isoformat()}
        indicators = self.call("GET", "/nfse/indicador-operacao", params=params)
        classifications = self.call("GET", "/nfse/situacoes-classificacoes-tributarias",
                                    params={"nbs": body.nbs, "data": body.on.isoformat()})
        validation = None
        if body.cIndOp:
            payload = {"nbs": body.nbs, "cIndOp": body.cIndOp, "cClassTrib": body.cClassTrib,
                       "dataOcorrenciaFatoGerador": body.on.isoformat()}
            if body.cTribNac:
                payload["cTribNac"] = body.cTribNac
            validation = self.call("POST", "/nfse/indicador-operacao/validate", body=payload)
        return {"indicators": indicators, "classifications": classifications, "validation": validation}

    def calculate(self, body: RtcCalculation) -> dict:
        item = {"numero": 1, "nbs": body.nbs, "cst": body.cst, "cClassTrib": body.cClassTrib,
                "baseCalculo": str(body.base)}
        if body.nominal_rates is not None:
            item["aliquotasNominais"] = body.nominal_rates.model_dump(mode="json")
        # Sem CNPJ, tomador, certificado ou identidade da DPS no serviço RTC.
        return self.call("POST", "/regime-geral", body={"id": uuid4().hex, "versao": "1.0.0",
                         "dhFatoGerador": body.occurred_at.isoformat(timespec="seconds"), "municipio": body.municipality,
                         "uf": body.uf, "itens": [item]})


def rejection_reason(content: bytes) -> dict | None:
    """Motivo da recusa no formato da calculadora (RFC 7807: title/detail). Só texto, sem controle, truncado:
    nunca reflete o corpo inteiro nem outros campos."""
    try:
        data = json.loads(content[:20_000])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for key in ("title", "detail"):
        value = data.get(key)
        if isinstance(value, str):
            value = _CONTROL.sub(" ", value).strip()[:300]
            if value:
                out[key] = value
    return out or None


def _exact(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _exact(v) for key, v in value.items()}
    if isinstance(value, list):
        return [_exact(v) for v in value]
    return value


def envelope(result: dict) -> dict:
    return {"source": SOURCE, "revision": UPSTREAM_REVISION, "purpose": "CONFERENCE_ONLY",
            "notice": "Conferência RTC (NFS-e beta). Não aprova perfil, não valida a DPS na Sefin e não transmite notas.",
            "result": _exact(result)}
