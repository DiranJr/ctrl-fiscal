"""Reprocessa o MESMO arquivo CBS já guardado (sem consultar a Receita). Simula por padrão; grava só com --aplicar.

Uso (VPS, root):
  sudo docker exec ctrlfiscal-fiscal-api-1 python -m ctrl_fiscal.reprocessar_apuracao --arquivo <id>
  sudo docker exec ctrlfiscal-fiscal-api-1 python -m ctrl_fiscal.reprocessar_apuracao --arquivo <id> --aplicar
O id do arquivo aparece na conferência (python -m ctrl_fiscal.diagnosticar_apuracao). Mostra só contagens e códigos.
"""
from __future__ import annotations

import argparse
import sys

from ctrl_common.clock import SystemClock

from .domain.apuracao.reprocessar import NaoReprocessavel, reprocessar
from .settings import FiscalSettings


def main(argv: list[str] | None = None, sessions=None, clock=None) -> int:  # noqa: ANN001
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--arquivo", required=True, help="id do arquivo (apuracao_arquivos.id)")
    ap.add_argument("--aplicar", action="store_true", help="grava o resultado (sem isto, só simula)")
    a = ap.parse_args(argv)
    if sessions is None:
        from ctrl_common.db import make_engine, make_sessionmaker

        sessions = make_sessionmaker(make_engine(FiscalSettings.from_env("fiscal-api").database_url))
    clock = clock or SystemClock()
    with sessions() as s:
        try:
            r = reprocessar(s, a.arquivo, clock.now())
        except NaoReprocessavel as exc:
            s.rollback()
            print(f"nada feito: {exc.codigo} - {exc.mensagem}")
            return 2
        print(f"arquivo {r['arquivo']} ({r['api']}, {r['ambiente']}), sha256 {r['sha256']}")
        if r["resultado"] == "NADA_A_FAZER":
            s.rollback()
            print(f"nada a fazer: o arquivo já está {r['status']} (resumo {r['resumo']})")
            return 0
        if r["resultado"] == "CONTINUA_REJEITADO":
            s.rollback()
            for e in r["erros"]:
                print(f"continua rejeitado: {e.get('code')} - {e.get('message')}")
            print("nada foi gravado")
            return 1
        print(f"releitura: REJEITADO ({', '.join(c or '?' for c in r['erros_anteriores'])}) -> PROCESSADO; "
              f"resumo {r['resumo']}")
        if not a.aplicar:
            s.rollback()
            print("simulação: nada foi gravado (use --aplicar)")
            return 0
        s.commit()
        print(f"gravado: arquivo PROCESSADO e solicitação {r['solicitacao']} CONCLUIDA (auditoria "
              "apuracao.arquivo_reprocessado). Nenhuma consulta foi feita à Receita.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
