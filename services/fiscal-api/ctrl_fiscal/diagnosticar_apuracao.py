"""Conferência SOMENTE LEITURA das consultas CBS reais (roda dentro do contêiner do fiscal-api, em /app).

Mostra só formas, contagens, sim/não, ids internos e hashes: nunca raiz, CNPJ, chave, valor, tíquete, token ou URL.
Uma transação READ ONLY; só SELECT. Arquivo autocontido (só SQLAlchemy e o FiscalSettings da imagem), para rodar
também numa versão que ainda não o traz. Uso na VPS (root):
  sudo docker exec ctrlfiscal-fiscal-api-1 python -m ctrl_fiscal.diagnosticar_apuracao [dias]   (padrão: 3)
  sudo docker exec -i ctrlfiscal-fiscal-api-1 python - [dias] < diagnosticar_apuracao.py         (versão sem o módulo)
"""
import gzip
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, text


def sn(v: bool) -> str:
    return "sim" if v else "não"


def digitos(v: object) -> str:
    return "".join(ch for ch in str(v) if ch.isdigit())


def forma(v: object) -> str:
    if v is None:
        return "ausente"
    if isinstance(v, bool):
        return "booleano"
    if isinstance(v, int):
        return f"número inteiro com {len(str(abs(v)))} algarismos"
    if isinstance(v, float):
        return "número decimal"
    if isinstance(v, str):
        n = len(digitos(v))
        return (f"texto de {len(v)} caracteres, só dígitos" if v.isdigit()
                else f"texto de {len(v)} caracteres ({n} dígitos e {len(v) - n} outros)")
    return type(v).__name__


def raiz_designada(v: object) -> str | None:
    """Cópia de ctrl_fiscal.domain.apuracao.cbs.raiz_do_ni (regra da versão que reprocessa), para este arquivo rodar
    também numa versão que não a tem. Um teste garante que as duas concordam."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        if 0 <= v < 10**8:
            return str(v).zfill(8)
        if 10**8 <= v < 10**14:
            return str(v).zfill(14)[:8]
        return None
    if isinstance(v, str):
        v = v.strip()
    if isinstance(v, str) and v and all(ch in "0123456789.-/" for ch in v):
        d = "".join(ch for ch in v if ch in "0123456789")
        if len(d) == 8:
            return d
        if len(d) == 14:
            return d[:8]
    return None


def comparar_ni(ni: object, raiz: str) -> list[str]:
    d = digitos(ni) if isinstance(ni, (str, int)) and not isinstance(ni, bool) else ""
    out = [f"ni: {forma(ni)}",
           f"  ni igual à raiz do workspace, na forma do contrato (texto de 8 dígitos): {sn(ni == raiz)}",
           f"  pela regra que reprocessa (mesma raiz em qualquer forma sem ambiguidade): "
           f"{sn(raiz_designada(ni) == raiz)}"]
    if isinstance(ni, int) and not isinstance(ni, bool):
        out.append(f"  número completado com zeros à esquerda (8) = raiz: {sn(str(ni).zfill(8) == raiz)}")
    if d:
        out.append(f"  só os dígitos = raiz: {sn(d == raiz)}")
        if len(d) == 14:
            out.append(f"  14 dígitos (CNPJ completo): 8 primeiros = raiz: {sn(d[:8] == raiz)}")
        if len(d) == 11:
            out.append("  11 dígitos (formato de CPF)")
    return out


def chave_raiz(chave: object) -> str | None:
    d = digitos(chave)
    if len(d) == 44:      # NF-e/NFC-e/CT-e: cUF(2) AAMM(4) CNPJ(14)
        return d[6:20]
    if len(d) == 50:      # NFS-e nacional: cLocEmi(7) ambGer(1) tpInsc(1) inscrição(14)
        return d[9:23]
    return None


def somente_leitura(conn) -> None:  # noqa: ANN001
    """Põe a SESSÃO em somente leitura e confirma pelo próprio banco, ANTES da transação da conferência.

    Os comandos daqui não leem nem gravam dados, mas o SQLAlchemy 2 abre uma transação implícita (autobegin) ao
    executá-los; ela é encerrada com rollback (nada a desfazer: a configuração da sessão não é transacional) para a
    conferência abrir a SUA transação, que já nasce somente leitura. Sem a confirmação, nada é lido."""
    banco = conn.dialect.name
    if banco == "mysql":
        conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")
        ativo = conn.exec_driver_sql("SELECT @@SESSION.transaction_read_only").scalar()
    elif banco == "sqlite":
        conn.exec_driver_sql("PRAGMA query_only = ON")
        ativo = conn.exec_driver_sql("PRAGMA query_only").scalar()
    else:
        raise SystemExit(f"banco {banco} não suportado por esta conferência: nada foi lido")
    conn.rollback()
    if str(ativo) != "1":
        raise SystemExit("o banco não confirmou a sessão somente leitura: nada foi lido")


def main(argv: list[str]) -> int:
    dias = int(argv[0]) if argv and argv[0].isdigit() else 3
    url = os.environ.get("DIAG_DB_URL")
    if not url:
        from ctrl_fiscal.settings import FiscalSettings

        url = FiscalSettings.from_env("fiscal-api").database_url
    bom = bytes((0xEF, 0xBB, 0xBF))
    eng = create_engine(url)
    agora = datetime.now(timezone.utc)
    with eng.connect() as conn:
        somente_leitura(conn)
        tx = conn.begin()
        sols = conn.execute(text(
            "SELECT id, company_id, ambiente, cnpj_raiz, api, origem, status, tiquete, tea_segundos, simulado, "
            "cota_dia, cota_slot, solicitado_em, concluido_em, proxima_em, verificacoes, attempts, codigo, mensagem, "
            "arquivo_id, created_at, finished_at FROM apuracao_solicitacoes "
            "WHERE orgao = 'CBS' AND ambiente <> 'mock' AND created_at >= :desde ORDER BY created_at"),
            {"desde": (agora - timedelta(days=dias)).replace(tzinfo=None)}).mappings().all()  # o banco guarda UTC sem fuso
        print(f"== consultas CBS reais dos últimos {dias} dia(s): {len(sols)} (horários em UTC; sessão somente "
              "leitura confirmada pelo banco)")
        for s in sols:
            print(f"\n-- solicitação {s['id'][:8]} | workspace {s['company_id'][:8]} | {s['ambiente']} | {s['api']} | "
                  f"{s['origem']} | status {s['status']}")
            print(f"   tíquete: {'presente, ' + str(len(s['tiquete'])) + ' caracteres' if s['tiquete'] else 'ausente'}"
                  f" | tEA {s['tea_segundos']} s | simulado {s['simulado']} | cota {s['cota_dia']} vaga {s['cota_slot']}")
            print(f"   criada {s['created_at']} | POST {s['solicitado_em']} | pronto {s['concluido_em']} | "
                  f"fim {s['finished_at']}")
            print(f"   verificações {s['verificacoes']} | tentativas de envio {s['attempts']} | próxima {s['proxima_em']}")
            print(f"   código: {s['codigo']} | mensagem: {s['mensagem']}")
            if not s["arquivo_id"]:
                continue
            a = conn.execute(text("SELECT id, company_id, ambiente, cnpj_raiz, api, status, blob_id, sha256, tamanho, "
                                  "gerado_em, erros, resumo, solicitacao_id FROM apuracao_arquivos WHERE id = :i"),
                             {"i": s["arquivo_id"]}).mappings().first()
            if a is None:
                print("   arquivo: registro AUSENTE")
                continue
            erros = a["erros"] if not isinstance(a["erros"], str) else json.loads(a["erros"])
            print(f"   arquivo {a['id']}: {a['status']} | sha256 {a['sha256']} | {a['tamanho']} bytes | "
                  f"erros {[e.get('code') for e in (erros or [])]}")
            print(f"   arquivo da mesma solicitação/workspace/ambiente/raiz/API: "
                  f"{sn(a['solicitacao_id'] == s['id'] and a['company_id'] == s['company_id'] and a['ambiente'] == s['ambiente'] and a['cnpj_raiz'] == s['cnpj_raiz'] and a['api'] == s['api'])}")
            b = conn.execute(text("SELECT sha256, size, content_gz FROM blobs WHERE id = :i"),
                             {"i": a["blob_id"]}).mappings().first()
            if b is None:
                print("   bruto: AUSENTE")
                continue
            bruto = gzip.decompress(b["content_gz"])
            print(f"   bruto guardado: {len(bruto)} bytes | sha256 confere com o registro: "
                  f"{sn(hashlib.sha256(bruto).hexdigest() == a['sha256'] == b['sha256'])}")
            print(f"   começa com BOM UTF-8: {sn(bruto.startswith(bom))}")
            try:
                corpo = json.loads(bruto.decode("utf-8-sig"))
            except ValueError as exc:
                print(f"   JSON ilegível: {type(exc).__name__}")
                continue
            if not isinstance(corpo, dict):
                print(f"   raiz do JSON: {forma(corpo)} (objeto esperado)")
                continue
            raiz = s["cnpj_raiz"]
            print(f"   campos do topo: {sorted(corpo)}")
            for linha in comparar_ni(corpo.get("ni"), raiz):
                print("   " + linha)
            nc = corpo.get("niConsumidor")
            print(f"   niConsumidor: {forma(nc)} | mesma raiz do workspace: {sn(digitos(nc)[:8] == raiz)}")
            if "ni" in corpo and "niConsumidor" in corpo:
                print(f"   ni igual aos 8 primeiros do niConsumidor: {sn(digitos(corpo['ni'])[:8] == digitos(nc)[:8])}")
            print(f"   tíquete do arquivo = tíquete da solicitação: {sn(corpo.get('tiqueteSolicitacao') == s['tiquete'])}")
            print(f"   geradoEm presente: {sn(bool(corpo.get('geradoEm')))}")
            ap = corpo.get("apuracao")
            if not isinstance(ap, list):
                print(f"   apuracao: {forma(ap)} (lista esperada)")
                continue
            lista = "debitos" if s["api"] == "debitos" else "creditos"
            regs = [r for g in ap if isinstance(g, dict) for r in (g.get(lista) or []) if isinstance(r, dict)]
            print(f"   apuracao: {len(ap)} período(s), {len(regs)} registro(s); documentos "
                  f"{dict(Counter(r.get('documento') for r in regs))}")
            if s["api"] == "debitos":
                cn = [chave_raiz(r.get("chave")) for r in regs]
                ok = [c for c in cn if c and c[:8] == raiz]
                print(f"   chaves com CNPJ do emitente na mesma raiz: {len(ok)} | de outra raiz: "
                      f"{sum(1 for c in cn if c and c[:8] != raiz)} | formato não reconhecido: {cn.count(None)} | "
                      f"estabelecimentos distintos da raiz: {len({c[8:12] for c in ok})}")
        tx.rollback()
    eng.dispose()
    print("\nfim (nada foi alterado)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
