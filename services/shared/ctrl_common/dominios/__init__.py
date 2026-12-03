"""Domínios OFICIAIS do Sistema Nacional NFS-e (Anexos A, B, C e I), gerados por scripts/gerar_dominios_oficiais.py.

Um código só é aceito se EXISTIR na tabela oficial correspondente — tamanho correto não basta.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_DATA = Path(__file__).resolve().parent / "dados.json"
_NT009 = Path(__file__).resolve().parent / "cindop_nt009.json"
ANTIGO, NT009 = "ANTIGO", "NT009"  # leiautes da DPS (services/nfse-api/nfse_api/leiaute.py)
# E0928/E0932: cIndOp de operações com bem imóvel (grupo IBSCBS/imovel) — Anexo I 20260209 e Anexo I 20261124.
CINDOP_IMOVEL_ANTIGO = ("020101", "020201", "020301")
CINDOP_IMOVEL_NT009 = ("020101", "020201", "020202", "020301", "020401")
CINDOP_IMOVEL = tuple(sorted(set(CINDOP_IMOVEL_ANTIGO) | set(CINDOP_IMOVEL_NT009)))
AGUAS_MARITIMAS = "0000000"
# E0370/E0372 (Anexo I): subitens em que o grupo "obra" é OBRIGATÓRIO; fora deles é PROIBIDO (exceto 99.01.01).
OBRA_EXCECAO = "990101"


@lru_cache(maxsize=1)
def dados() -> dict:
    return json.loads(_DATA.read_text(encoding="utf-8"))


def municipio(code: str | None) -> dict | None:
    return dados()["municipios"].get(code or "")


def municipio_ou_local_especial(code: str | None) -> bool:
    return municipio(code) is not None or code == AGUAS_MARITIMAS


def servico_nacional(code: str | None) -> str | None:
    return dados()["servicos_nacionais"].get(code or "")


def nbs(code: str | None) -> str | None:
    return dados()["nbs"].get(code or "")


@lru_cache(maxsize=1)
def _tabela_nt009() -> dict:
    return json.loads(_NT009.read_text(encoding="utf-8"))


def cindop_antigo() -> frozenset:
    """Anexo C v1.01 (20260122): tabela de cIndOp anterior à NT 009."""
    return frozenset(dados()["cindop"])


def cindop_nt009() -> frozenset:
    """Anexo VII v1.03.00 (NT 009, release 2), códigos com indNFSe = S (scripts/gerar_cindop_nt009.py)."""
    return frozenset(_tabela_nt009()["codigos"])


def cindop_leiautes(code: str | None) -> tuple[str, ...]:
    """Leiautes da DPS em que o cIndOp existe: ("ANTIGO",), ("NT009",), ambos ou nenhum. Quem transmite decide o
    leiaute (nfse-api, por ambiente e implantação); aqui só se informa onde o código vale."""
    c = code or ""
    return tuple(n for n, t in ((ANTIGO, cindop_antigo()), (NT009, cindop_nt009())) if c in t)


def cindop_valido(code: str | None) -> bool:
    """Existe em ALGUMA das tabelas oficiais (transição da NT 009). A transmissão confere a tabela do leiaute em uso."""
    return bool(cindop_leiautes(code))


def cindop_info(code: str | None) -> dict | None:
    """Tipo de operação, local da operação (art. 11 da LC 214/2025) e local a identificar no DF-e.
    Anexo C quando o código existe nele; senão Anexo VII da NT 009 (códigos novos), com a fonte indicada."""
    info = dados().get("cindop_info", {}).get(code or "")
    if info:
        return {**info, "fonte": "Anexo C — cIndOp v1.01 (art. 11 da LC 214/2025)"}
    novo = _tabela_nt009()["codigos"].get(code or "")
    if not novo:
        return None
    return {"tipo": novo["tipo"], "caracteristica": novo["caracteristica"], "artigo": novo["artigo"],
            "local_operacao": novo["local_incidencia"], "local_dfe": novo["local_dfe"], "campo_leiaute": "",
            "fonte": "Anexo VII — cIndOp v1.03.00 (NT 009)"}


def incidencia(c_trib_nac: str | None) -> str | None:
    """EP (estabelecimento do prestador), LP (local da prestação) ou ET (estabelecimento do tomador)."""
    return dados()["incidencia"].get((c_trib_nac or "").zfill(6)) if c_trib_nac else None


def grupo_obrigatorio(c_trib_nac: str | None) -> str | None:
    """"obra" ou "atvEvento" quando o Anexo I exige o grupo para o subitem; None caso contrário."""
    return dados()["grupo_obrigatorio"].get((c_trib_nac or "").zfill(6)) if c_trib_nac else None


def fontes() -> dict:
    return dados()["fontes_sha256"]
