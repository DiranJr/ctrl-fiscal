"""Gera o índice compacto das regras oficiais do Anexo I (código → elemento XML, regra, mensagem, efeito) usado pelo
detalhamento das pendências dos rascunhos. Fonte: docs/oficial/regras-dps-anexo-i.json (extraído da planilha oficial
do Anexo I, com sha256 registrado). Texto copiado sem alteração; nada é resumido nem reescrito.

Uso: .venv\\Scripts\\python -I scripts\\gerar_indice_regras_anexo_i.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Argumentos opcionais: origem.json destino.json. NT 009: docs/oficial/nt009-20261203/regras-dps-anexo-i-20261124.json
# -> services/shared/ctrl_common/dominios/regras_anexo_i_nt009.json
ORIGEM = Path(sys.argv[1]).resolve() if len(sys.argv) > 2 else ROOT / "docs" / "oficial" / "regras-dps-anexo-i.json"
DESTINO = (Path(sys.argv[2]).resolve() if len(sys.argv) > 2
           else ROOT / "services" / "shared" / "ctrl_common" / "dominios" / "regras_anexo_i.json")


def main() -> None:
    d = json.loads(ORIGEM.read_text(encoding="utf-8"))
    regras = {}
    for r in d["regras"]:
        item = {"elemento": r["elemento"], "regra": r["regra"], "mensagem": r["mensagem"], "efeito": r["efeito"]}
        if r["codigo"] in regras:
            # A planilha 20261124 traz o MESMO código para regras diferentes (E0653: CEP do tomador e retenção do
            # ISSQN). Nada é descartado: a primeira fica como principal e as demais em "homonimas", como vieram.
            if item != {k: regras[r["codigo"]][k] for k in item}:
                regras[r["codigo"]].setdefault("homonimas", []).append(item)
            continue
        regras[r["codigo"]] = item
    out = {"fonte": d["fonte"], "fonte_sha256": d["fonte_sha256"],
           "atribuicao": "Anexo I — RN DPS/NFS-e, Sistema Nacional NFS-e (gov.br), CC BY-ND 3.0; cópia sem alteração.",
           "regras": dict(sorted(regras.items()))}
    DESTINO.write_text(json.dumps(out, ensure_ascii=False, indent=0) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(regras)} regras -> {DESTINO.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
