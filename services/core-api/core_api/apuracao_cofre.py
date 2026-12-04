"""Conferência e troca de chave do cofre da apuração assistida (credenciais CBS cifradas). Uso, DENTRO do core-api:

  python -m core_api.apuracao_cofre verificar   # cada credencial cifrada abre no conector? (sem chamar o órgão)
  python -m core_api.apuracao_cofre recifrar    # recifra com a chave ATUAL as que ainda usam uma chave antiga

Na VPS use deploy/apuracao-cofre.sh, que chama este módulo e cuida do arquivo de chaves.

O cofre tem duas metades guardadas em lugares diferentes: os envelopes (ctrl_core.apuracao_modulos, que entram no
backup cifrado do banco) e as chaves (arquivo de segredo apuracao_cofre_chaves, só no conector, fora do backup).
"verificar" prova que as duas metades conversam: depois de restaurar um backup, trocar de servidor ou mexer nas
chaves. Nada aqui imprime client_id, segredo, envelope ou token: só empresa (8 primeiros caracteres), órgão,
ambiente, identificador da chave e o resultado. Sai com 1 se alguma credencial não abrir ou o conector não responder.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ctrl_common.config import database_url, env, secret
from ctrl_common.db import make_engine, make_sessionmaker
from ctrl_common.service_auth import service_headers

from .models import ApuracaoModulo, AuditEvent

ATOR = "core_api.apuracao_cofre"


@dataclass
class Linha:
    modulo_id: str
    company_id: str
    orgao: str
    ambiente: str
    kid: str | None
    resultado: str          # OK | RECIFRAR | NAO_ABRE | COFRE_INDISPONIVEL | IMPRESSAO_DIVERGENTE | CONECTOR_ERRO
    detalhe: str = ""

    def texto(self) -> str:
        return (f"{self.company_id[:8]}  {self.orgao:<4} {self.ambiente:<10} chave {self.kid or '-':<16} "
                f"{self.resultado}{('  ' + self.detalhe) if self.detalhe else ''}")


def _dono(m: ApuracaoModulo) -> dict:
    return {"company_id": m.company_id, "orgao": m.orgao, "ambiente": m.ambiente, "cnpj_raiz": m.credencial_raiz,
            "envelope": m.credencial_envelope}


def estado_conector(http: httpx.Client, headers: dict) -> dict:
    """Cofre do conector (chave atual e disponibilidade); nunca as chaves."""
    try:
        r = http.get("/internal/v1/modulos", headers=headers, timeout=10.0)
    except httpx.HTTPError as exc:
        return {"respondeu": False, "erro": type(exc).__name__}
    if r.status_code != 200:
        return {"respondeu": False, "erro": f"HTTP {r.status_code}"}
    return {"respondeu": True, **(r.json().get("cofre") or {})}


def verificar(s: Session, http: httpx.Client, headers: dict) -> list[Linha]:
    out: list[Linha] = []
    q = (select(ApuracaoModulo).where(ApuracaoModulo.credencial_envelope.is_not(None))
         .order_by(ApuracaoModulo.company_id, ApuracaoModulo.orgao, ApuracaoModulo.ambiente))
    for m in s.scalars(q):
        base = dict(modulo_id=m.id, company_id=m.company_id, orgao=m.orgao, ambiente=m.ambiente, kid=m.credencial_kid)
        try:
            r = http.post("/internal/v1/credenciais/verificar", headers=headers, json=_dono(m), timeout=10.0)
        except httpx.HTTPError as exc:
            out.append(Linha(**base, resultado="CONECTOR_ERRO", detalhe=type(exc).__name__))
            continue
        if r.status_code == 200:
            d = r.json()
            if d.get("impressao") != m.credencial_impressao:
                out.append(Linha(**base, resultado="IMPRESSAO_DIVERGENTE",
                                 detalhe="abre, mas não é a credencial registrada: recadastre"))
            elif d.get("precisa_recifrar"):
                out.append(Linha(**base, resultado="RECIFRAR", detalhe=f"chave atual {d.get('chave_atual')}"))
            else:
                out.append(Linha(**base, resultado="OK"))
        elif r.status_code == 422:
            out.append(Linha(**base, resultado="NAO_ABRE",
                             detalhe="chave do cofre ausente ou diferente da que cifrou (restaure a chave da custódia "
                                     "ou recadastre a credencial)"))
        elif r.status_code == 503:
            out.append(Linha(**base, resultado="COFRE_INDISPONIVEL", detalhe="conector sem chave no cofre"))
        else:
            out.append(Linha(**base, resultado="CONECTOR_ERRO", detalhe=f"HTTP {r.status_code}"))
    return out


def recifrar(s: Session, http: httpx.Client, headers: dict, now: Callable[[], datetime]) -> list[Linha]:
    """Só as que abrem e usam chave antiga. Cada troca confere a impressão (mesma credencial), grava com o registro
    travado e sem mudança concorrente, e audita. A validação da conexão (teste) é preservada: a credencial é a mesma."""
    out: list[Linha] = []
    for linha in verificar(s, http, headers):
        if linha.resultado != "RECIFRAR":
            out.append(linha)
            continue
        m = s.get(ApuracaoModulo, linha.modulo_id)
        envelope_antes, impressao = m.credencial_envelope, m.credencial_impressao
        try:
            r = http.post("/internal/v1/credenciais/recifrar", headers=headers, json=_dono(m), timeout=10.0)
        except httpx.HTTPError as exc:
            s.rollback()
            out.append(Linha(**{**linha.__dict__, "resultado": "CONECTOR_ERRO", "detalhe": type(exc).__name__}))
            continue
        s.rollback()  # não segura nada durante a chamada; relê travado abaixo
        if r.status_code != 200 or r.json().get("impressao") != impressao:
            out.append(Linha(**{**linha.__dict__, "resultado": "CONECTOR_ERRO",
                                "detalhe": f"recifrar respondeu HTTP {r.status_code}"}))
            continue
        novo = r.json()
        m = s.get(ApuracaoModulo, linha.modulo_id, with_for_update=True)
        if m is None or m.credencial_envelope != envelope_antes:
            s.rollback()
            out.append(Linha(**{**linha.__dict__, "resultado": "CONECTOR_ERRO",
                                "detalhe": "credencial trocada durante a recifragem: rode de novo"}))
            continue
        agora = now()
        kid_antes = m.credencial_kid
        m.credencial_envelope, m.credencial_kid = novo["envelope"], novo["kid"]
        m.version = (m.version or 0) + 1
        m.updated_at = agora
        s.add(AuditEvent(occurred_at=agora, actor_type="system", actor_id=ATOR, company_id=m.company_id,
                         action="apuracao.credencial_recifrada", target_type="apuracao_modulo",
                         target_id=f"{m.orgao}:{m.ambiente}",
                         details={"orgao": m.orgao, "ambiente": m.ambiente, "impressao": impressao,
                                  "kid_de": kid_antes, "kid_para": novo["kid"]}))
        s.commit()
        out.append(Linha(**{**linha.__dict__, "kid": novo["kid"], "resultado": "OK",
                            "detalhe": f"recifrada (antes: {kid_antes})"}))
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m core_api.apuracao_cofre")
    ap.add_argument("acao", choices=["verificar", "recifrar"])
    a = ap.parse_args(argv)
    url, chave = env("APURACAO_CONECTOR_URL"), secret("INTERNAL_KEY_CORE_TO_APURACAO", required=False)
    if not url or not chave:
        sys.stdout.write("conector da apuração não configurado neste core-api (APURACAO_CONECTOR_URL / chave)\n")
        return 1
    headers = service_headers("core-api", chave)
    with httpx.Client(base_url=url, timeout=10.0) as http, make_sessionmaker(make_engine(database_url("CORE")))() as s:
        cofre = estado_conector(http, headers)
        if not cofre.get("respondeu"):
            sys.stdout.write(f"conector não respondeu ({cofre.get('erro')}): nada conferido\n")
            return 1
        sys.stdout.write(f"cofre do conector: {'com chave' if cofre.get('disponivel') else 'SEM CHAVE'}"
                         f" (chave atual: {cofre.get('chave_atual') or '-'})\n")
        linhas = (verificar(s, http, headers) if a.acao == "verificar"
                  else recifrar(s, http, headers, lambda: datetime.now(timezone.utc)))
    for linha in linhas:
        sys.stdout.write(linha.texto() + "\n")
    cont: dict[str, int] = {}
    for linha in linhas:
        cont[linha.resultado] = cont.get(linha.resultado, 0) + 1
    sys.stdout.write(f"credenciais cifradas: {len(linhas)}  " +
                     "  ".join(f"{k}={v}" for k, v in sorted(cont.items())) + "\n")
    falhas = [linha for linha in linhas if linha.resultado not in ("OK", "RECIFRAR")]
    if not cofre.get("disponivel"):
        return 1
    return 1 if falhas else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
