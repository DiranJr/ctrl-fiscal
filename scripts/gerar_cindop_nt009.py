"""Gera services/shared/ctrl_common/dominios/cindop_nt009.json a partir do Anexo VII oficial da NT 009 (v1.03.00).

Fonte: docs/oficial/nt009-20261203/arquivos/anexovii-indop_ibscbs_v1-03-00-nt009.xlsx (hash no manifesto.json da pasta).
Só entram os códigos com indNFSe = "S" (os que a DPS aceita). Uso: python scripts/gerar_cindop_nt009.py
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
FONTE = ROOT / "docs/oficial/nt009-20261203/arquivos/anexovii-indop_ibscbs_v1-03-00-nt009.xlsx"
OUT = ROOT / "services/shared/ctrl_common/dominios/cindop_nt009.json"
COLUNAS = {"Código indOp": "codigo", "Tipo de operação": "tipo", "Característica do fornecimento": "caracteristica",
           "Local do fornecimento a ser identificado no DFe": "local_dfe", "Dispositivo Legal: LC 214/2025": "artigo",
           "indNFSe": "ind_nfse", "NFSeLocIncidIBS": "local_incidencia"}


def _s(v: object) -> str:
    return " ".join(str(v).split()) if v is not None else ""


def main() -> int:
    ws = load_workbook(FONTE, read_only=True, data_only=True).worksheets[0]
    linhas = ws.iter_rows(values_only=True)
    cab = [_s(x) for x in next(linhas)]
    pos = {COLUNAS[c]: i for i, c in enumerate(cab) if c in COLUNAS}
    faltam = set(COLUNAS.values()) - set(pos)
    if faltam:
        print(f"colunas ausentes no Anexo VII: {sorted(faltam)}", file=sys.stderr)
        return 1
    codigos = {}
    for r in linhas:
        r = list(r) + [None] * len(cab)
        cod = _s(r[pos["codigo"]])
        if not re.fullmatch(r"\d{6}", cod) or _s(r[pos["ind_nfse"]]).upper() != "S":
            continue
        codigos[cod] = {k: _s(r[i])[:300] for k, i in pos.items() if k not in ("codigo", "ind_nfse")}
    OUT.write_text(json.dumps({
        "fonte": FONTE.name, "sha256": hashlib.sha256(FONTE.read_bytes()).hexdigest(),
        "observacao": "NT 009 release 2 (produção restrita 24/11/2026; produção prevista 07/12/2026). indNFSe = S.",
        "codigos": dict(sorted(codigos.items())),
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"cIndOp NT 009 (indNFSe=S): {len(codigos)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
