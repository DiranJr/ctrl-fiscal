"""Importação do arquivo da Apuração Assistida do IBS baixado no portal do CGIBS (MOC v1.10, Anexo I "Obter Arquivo").

Estrutura: header {nomearquivo, tiposolicitacao, datageracao, parametrosgeracao{datainicial, datafinal,
qtdoperacoes}, operacoes[{ID, CHAVE_ACESSO, DTH_EMISSAO, DTH_AUTORIZACAO, CNPJ_FORNECEDOR, CNPJ_ADQUIRENTE?,
extrato_cc?{hash, lista[{ID, DTH_LANCTO, MOV, 7 valores}]}}]}.
- Lançamento = linha imutável (sistemática incremental: linha nova complementa, não altera anteriores). Identidade
  CANDIDATA: (empresa, ambiente, raiz, ID da operação, ID do lançamento) - o MOC não define o escopo do ID da linha.
- Mesma identidade com o mesmo conteúdo = ignorada (fatias e reenvios); conteúdo diferente = CONFLITO (fora da
  soma); repetida no MESMO arquivo = AMBIGUO.
- Valor ausente = 0 por regra do contrato ("Vazio na origem = preencher com 0"), marcado.
- Isolamento: só entram operações em que a raiz do workspace é fornecedora ou adquirente; as demais são recusadas.
- Pendências do próprio MOC, mostradas e não adivinhadas: hash do extrato sem algoritmo definido (guardado, NÃO
  conferido) e MOV sem tabela de códigos (texto provisório).
"""
from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import IBS_COLUNAS, ApuracaoArquivo, ApuracaoIbsLancamento, ApuracaoObservacao
from ..common import store_blob
from .cbs import arquivo_existente
from .comum import (
    CONTRATO_IBS,
    ArquivoInvalido,
    RegistroInvalido,
    hash_conteudo,
    identidade,
    inteiro,
    jsonavel,
    ler_json,
    obrigatorio,
    opcional,
    texto,
)

MAX_ERROS = 200
CAMPOS_OPERACAO = ("ID", "CHAVE_ACESSO", "DTH_EMISSAO", "DTH_AUTORIZACAO", "CNPJ_FORNECEDOR", "CNPJ_ADQUIRENTE")
PENDENCIAS = ["Hash do extrato (extrato_cc.hash): algoritmo não definido pelo CGIBS (MOC v1.10, Pendência 1); "
              "guardado como veio e NÃO conferido.",
              "MOV: tabela de códigos não criada pelo CGIBS (Pendência 2); o texto da descrição é guardado como veio.",
              "ID do lançamento: o MOC diz \"único por linha\" sem definir o escopo; a identidade usada (operação + "
              "lançamento) é candidata, não confirmada."]


def _operacao(op: object, raiz: str) -> dict:
    if not isinstance(op, dict):
        raise RegistroInvalido("operação: objeto esperado.")
    oid = inteiro(obrigatorio(op, "ID", "ID"), "ID")
    chave = texto(obrigatorio(op, "CHAVE_ACESSO", "CHAVE_ACESSO"), "CHAVE_ACESSO", 60)
    emissao = texto(obrigatorio(op, "DTH_EMISSAO", "DTH_EMISSAO"), "DTH_EMISSAO", 40)
    autorizacao = texto(obrigatorio(op, "DTH_AUTORIZACAO", "DTH_AUTORIZACAO"), "DTH_AUTORIZACAO", 40)
    forn = texto(obrigatorio(op, "CNPJ_FORNECEDOR", "CNPJ_FORNECEDOR"), "CNPJ_FORNECEDOR", 14)
    adq = texto(op.get("CNPJ_ADQUIRENTE"), "CNPJ_ADQUIRENTE", 14, obrigatorio_=False)
    e_forn, e_adq = forn[:8] == raiz, bool(adq) and adq[:8] == raiz
    if not (e_forn or e_adq):
        raise RegistroInvalido("Operação de outra raiz de CNPJ (nem fornecedor nem adquirente é este workspace).")
    papel = "AMBOS" if e_forn and e_adq else ("FORNECEDOR" if e_forn else "ADQUIRENTE")
    ext = op.get("extrato_cc")
    if ext is not None and (not isinstance(ext, dict) or not isinstance(ext.get("lista"), list)):
        raise RegistroInvalido("extrato_cc: grupo com lista de lançamentos esperado.")
    return {"ID": oid, "CHAVE_ACESSO": chave, "DTH_EMISSAO": emissao, "DTH_AUTORIZACAO": autorizacao,
            "CNPJ_FORNECEDOR": forn, "CNPJ_ADQUIRENTE": adq, "papel": papel,
            "hash": (ext or {}).get("hash"), "lista": (ext or {}).get("lista") or []}


def _lancamento(lin: object) -> dict:
    if not isinstance(lin, dict):
        raise RegistroInvalido("lançamento: objeto esperado.")
    lid = inteiro(obrigatorio(lin, "ID", "lista.ID"), "lista.ID")
    dth = texto(obrigatorio(lin, "DTH_LANCTO", "DTH_LANCTO"), "DTH_LANCTO", 40)
    mov = obrigatorio(lin, "MOV", "MOV")
    if isinstance(mov, bool) or not isinstance(mov, (str, int)) or len(str(mov)) > 200:
        raise RegistroInvalido("MOV: texto (provisório) ou código esperado.")
    zeros: list[str] = []
    vals = {nome: opcional(lin, nome, nome, zeros) for nome in IBS_COLUNAS}
    return {"ID": lid, "DTH_LANCTO": dth, "MOV": str(mov), "valores": vals, "zeros": zeros}


def integrar(s: Session, *, company_id: str, ambiente: str, raiz: str, dados: bytes, nome: str, now: datetime,
             enviado_por: str | None) -> tuple[ApuracaoArquivo, bool]:
    """Guarda o bruto e trata os lançamentos. Devolve (arquivo, novo). Mesmo conteúdo => o arquivo existente."""
    sha = hashlib.sha256(dados).hexdigest()
    existente = arquivo_existente(s, company_id, ambiente, "IBS", sha)
    if existente is not None:
        return existente, False
    blob = store_blob(s, company_id, dados, "APURACAO", now)
    arq = ApuracaoArquivo(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, orgao="IBS", api="arquivo",
                          origem="UPLOAD", blob_id=blob.id, sha256=sha, tamanho=len(dados), nome=nome[:160],
                          simulado=False, contrato=CONTRATO_IBS, status="PROCESSADO", enviado_por=enviado_por,
                          recebido_em=now)
    s.add(arq)
    s.flush()
    try:
        corpo = ler_json(dados)
        h = corpo.get("header") if isinstance(corpo, dict) else None
        if not isinstance(h, dict):
            raise ArquivoInvalido("ESTRUTURA_INVALIDA", "Nó raiz \"header\" ausente (MOC v1.10, Anexo I).")
        for campo in ("nomearquivo", "tiposolicitacao", "datageracao", "parametrosgeracao", "operacoes"):
            if campo not in h:
                raise ArquivoInvalido("ESTRUTURA_INVALIDA", f"header.{campo} obrigatório e ausente.")
        pg = h["parametrosgeracao"]
        ops = h["operacoes"]
        if not isinstance(pg, dict) or not isinstance(ops, list):
            raise ArquivoInvalido("ESTRUTURA_INVALIDA", "parametrosgeracao (grupo) e operacoes (lista) esperados.")
        if pg.get("qtdoperacoes") != len(ops):
            raise ArquivoInvalido("QTD_OPERACOES_DIVERGENTE", f"qtdoperacoes={pg.get('qtdoperacoes')!s:.20} mas o "
                                                              f"arquivo tem {len(ops)} operações.")
        arq.tipo_solicitacao = str(h["tiposolicitacao"])[:40]
        arq.gerado_em = str(h["datageracao"])[:40]
        arq.periodo_inicio = str(pg.get("datainicial"))[:40] if pg.get("datainicial") is not None else None
        arq.periodo_fim = str(pg.get("datafinal"))[:40] if pg.get("datafinal") is not None else None
    except ArquivoInvalido as exc:
        arq.status, arq.erros, arq.resumo = "REJEITADO", [{"code": exc.codigo, "message": exc.mensagem}], {"registros": 0}
        return arq, True

    itens: list[tuple[ApuracaoObservacao, dict, dict]] = []
    erros: list[dict] = []
    pos = 0
    outras_raizes = 0
    for op in ops:
        try:
            o = _operacao(op, raiz)
        except RegistroInvalido as exc:
            pos += 1
            outras_raizes += 1 if "outra raiz" in str(exc) else 0
            s.add(ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                     orgao="IBS", identidade=None, conteudo_hash=hash_conteudo(op),
                                     conteudo=jsonavel({"operacao": {k: op.get(k) for k in CAMPOS_OPERACAO}
                                                        if isinstance(op, dict) else str(op)[:200]}),
                                     resultado="INVALIDO", erro=str(exc)[:300]))
            if len(erros) < MAX_ERROS:
                erros.append({"posicao": pos, "code": "OPERACAO_INVALIDA", "message": str(exc)[:300]})
            continue
        ident_op = {k: o[k] for k in CAMPOS_OPERACAO}
        for lin in o["lista"]:
            pos += 1
            try:
                r = _lancamento(lin)
                ident = identidade(company_id, ambiente, raiz, o["ID"], r["ID"])
                normal = {"operacao": ident_op, "DTH_LANCTO": r["DTH_LANCTO"], "MOV": r["MOV"],
                          "valores": {k: format(v, "f") for k, v in sorted(r["valores"].items())}}
                obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                         orgao="IBS", identidade=ident, conteudo_hash=hash_conteudo(normal),
                                         conteudo=jsonavel({"operacao": ident_op, "hash_extrato": o["hash"],
                                                            "lancamento": lin}), resultado="NOVO")
                itens.append((obs, o, r))
            except RegistroInvalido as exc:
                obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                         orgao="IBS", identidade=None, conteudo_hash=hash_conteudo(lin),
                                         conteudo=jsonavel({"operacao": ident_op, "lancamento": lin}),
                                         resultado="INVALIDO", erro=str(exc)[:300])
                if len(erros) < MAX_ERROS:
                    erros.append({"posicao": pos, "code": "LANCAMENTO_INVALIDO", "message": str(exc)[:300]})
            s.add(obs)
    if ops and outras_raizes == len(ops):
        arq.status = "REJEITADO"
        arq.erros = [{"code": "NENHUMA_OPERACAO_DA_RAIZ",
                      "message": "Nenhuma operação do arquivo tem este workspace como fornecedor ou adquirente."}]
        arq.resumo = {"registros": pos, "validos": 0, "invalidos": pos}
        return arq, True
    s.flush()

    repetidas = Counter(o.identidade for o, _, _ in itens)
    feitos: set[str] = set()
    for obs, o, r in itens:
        ident = obs.identidade
        atual = s.scalar(select(ApuracaoIbsLancamento).where(ApuracaoIbsLancamento.identidade == ident)
                         .with_for_update())
        if repetidas[ident] > 1:
            obs.resultado = "AMBIGUO"
            if ident in feitos:
                continue
            feitos.add(ident)
            if atual is None:
                atual = _novo(company_id, ambiente, raiz, ident, o, r, obs, arq, now)
                for col in IBS_COLUNAS.values():
                    setattr(atual, col, None)
                s.add(atual)
            atual.situacao, atual.conflito_observacao_id = "AMBIGUO", obs.id
            continue
        if atual is None:
            s.add(_novo(company_id, ambiente, raiz, ident, o, r, obs, arq, now))
            s.flush()
            continue
        ref = s.get(ApuracaoObservacao, atual.observacao_id)
        if ref is not None and ref.conteudo_hash == obs.conteudo_hash and atual.situacao == "VALIDO":
            obs.resultado = "IGUAL"
            continue
        obs.resultado = "CONFLITO"
        atual.situacao, atual.conflito_observacao_id = "CONFLITO", obs.id
    cont = Counter(o.resultado for o, _, _ in itens)
    arq.resumo = {"registros": pos, "validos": len(itens), "invalidos": pos - len(itens),
                  "operacoes": len(ops), "operacoes_outra_raiz": outras_raizes,
                  **{k.lower(): cont.get(k, 0) for k in ("NOVO", "IGUAL", "CONFLITO", "AMBIGUO")}}
    arq.erros = erros or None
    return arq, True


def _novo(company_id, ambiente, raiz, ident, o, r, obs, arq, now) -> ApuracaoIbsLancamento:  # noqa: ANN001
    lan = ApuracaoIbsLancamento(
        company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, operacao_id=o["ID"], lancamento_id=r["ID"],
        identidade=ident, papel=o["papel"], chave_acesso=o["CHAVE_ACESSO"], cnpj_fornecedor=o["CNPJ_FORNECEDOR"],
        cnpj_adquirente=o["CNPJ_ADQUIRENTE"], dth_emissao=o["DTH_EMISSAO"], dth_autorizacao=o["DTH_AUTORIZACAO"],
        dth_lancto=r["DTH_LANCTO"], mov=r["MOV"][:200], situacao="VALIDO", observacao_id=obs.id, arquivo_id=arq.id,
        zeros_por_regra=sorted(r["zeros"]) or None, created_at=now)
    for nome, col in IBS_COLUNAS.items():
        setattr(lan, col, r["valores"][nome])
    return lan


def totais(s: Session, company_id: str, ambiente: str, operacao_id: int | None = None) -> dict:
    """Saldos = soma das linhas VALIDO (únicas e sem conflito); quantas ficaram fora e por quê."""
    q = select(ApuracaoIbsLancamento).where(ApuracaoIbsLancamento.company_id == company_id,
                                           ApuracaoIbsLancamento.ambiente == ambiente)
    if operacao_id is not None:
        q = q.where(ApuracaoIbsLancamento.operacao_id == operacao_id)
    soma = {col: Decimal("0.00") for col in IBS_COLUNAS.values()}
    fora, n, ops = Counter(), 0, set()
    for lan in s.scalars(q):
        if lan.situacao != "VALIDO":
            fora[lan.situacao] += 1
            continue
        n += 1
        ops.add(lan.operacao_id)
        for col in IBS_COLUNAS.values():
            soma[col] += getattr(lan, col) or Decimal("0")
    return {"lancamentos_somados": n, "operacoes": len(ops), "fora_dos_totais": dict(fora),
            "valores": {c: (format(v, "f") if n else None) for c, v in soma.items()}, "pendencias_contrato": PENDENCIAS}


def lancamento_out(lan: ApuracaoIbsLancamento) -> dict:
    return {"id": lan.id, "operacao_id": lan.operacao_id, "lancamento_id": lan.lancamento_id, "papel": lan.papel,
            "chave_acesso": lan.chave_acesso, "cnpj_fornecedor": lan.cnpj_fornecedor,
            "cnpj_adquirente": lan.cnpj_adquirente, "dth_emissao": lan.dth_emissao, "dth_lancto": lan.dth_lancto,
            "mov": lan.mov, "situacao": lan.situacao, "zeros_por_regra": lan.zeros_por_regra or [],
            "arquivo_id": lan.arquivo_id,
            "valores": {c: (format(getattr(lan, c), "f") if getattr(lan, c) is not None else None)
                        for c in IBS_COLUNAS.values()}}
