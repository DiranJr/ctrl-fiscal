"""Tratamento do arquivo de retorno CBS (débitos e créditos): bruto guardado, observações imutáveis e estado atual.

Identidade CANDIDATA (o contrato não declara identificador; os exemplos oficiais se contradizem):
(empresa, ambiente, raiz, API, pa, origem, documento, chave). Regras (documento de desenho, seção 4):
- mesma identidade repetida no MESMO arquivo => AMBIGUO: nada é sobrescrito nem somado (o estado sai dos totais);
- entre arquivos, pela `atualizacao`: mais nova => estado atual (anterior vira histórico); mais antiga => só
  histórico; igual com o mesmo conteúdo => nada muda; igual com conteúdo diferente => CONFLITO (fora dos totais até
  chegar uma versão mais nova);
- totais somam só situacao=ATUAL e informam quantos ficaram de fora.
Tudo numa transação só (quem chama controla o commit): bruto, observações e estado entram juntos ou nada entra.
"""
from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import CBS_COLUNAS, ApuracaoArquivo, ApuracaoCbsRegistro, ApuracaoObservacao
from ..common import store_blob
from . import pagamentos as pagamentos_d
from .comum import (
    CONTRATO_CBS,
    DOCUMENTOS,
    ArquivoInvalido,
    RegistroInvalido,
    data_iso,
    hash_conteudo,
    identidade,
    inteiro,
    jsonavel,
    ler_json,
    obrigatorio,
    opcional,
    texto,
    valor,
)

MAX_ERROS = 200
LISTA = {"debitos": "debitos", "creditos": "creditos"}


DIGITOS = "0123456789"


def raiz_do_ni(v: object) -> str | None:
    """Raiz (8 dígitos) designada pelo campo `ni` do arquivo, ou None quando ele não designa raiz alguma.

    Contrato (débitos e créditos v1.3): `ni` é texto de 8 dígitos, "Ni base do contribuinte" (o exemplo oficial traz
    zeros à esquerda: "00409834"). Também são lidas, sem mudar a regra de identidade, as formas que designam a MESMA
    base sem ambiguidade: número inteiro (zeros à esquerda perdidos), CNPJ completo de 14 dígitos (a base são os 8
    primeiros) e texto com a pontuação do CNPJ, com ou sem espaços nas pontas. A raiz obtida ainda precisa ser IGUAL
    à do workspace; o `niConsumidor` (quem detém a credencial, que pode ser um terceiro) nunca é usado para isso."""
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
    if isinstance(v, str) and v and all(ch in DIGITOS or ch in ".-/" for ch in v):
        d = "".join(ch for ch in v if ch in DIGITOS)
        if len(d) == 8:
            return d
        if len(d) == 14:
            return d[:8]
    return None


def forma(v: object) -> str:
    """Como um campo veio, sem o valor (para mensagens e diagnóstico)."""
    if v is None:
        return "ausente"
    if isinstance(v, bool):
        return "booleano"
    if isinstance(v, int):
        return f"número com {len(str(abs(v)))} algarismos"
    if isinstance(v, str):
        n = sum(1 for ch in v if ch in DIGITOS)
        return (f"texto de {len(v)} dígitos" if n == len(v)
                else f"texto de {len(v)} caracteres ({n} dígitos)")
    return {"dict": "objeto", "list": "lista", "float": "número decimal"}.get(type(v).__name__, type(v).__name__)


def _pa(v: object) -> str:
    if not isinstance(v, str) or len(v) != 7 or v[2] != "/" or not (v[:2] + v[3:]).isdigit():
        raise RegistroInvalido("pa: formato MM/AAAA esperado.")
    mes, ano = int(v[:2]), int(v[3:])
    if not 1 <= mes <= 12 or not 2000 <= ano <= 2100:
        raise RegistroInvalido("pa: mês/ano inválido.")
    return f"{ano:04d}-{mes:02d}"


def valores_debito(cbs: dict) -> tuple[dict, list[str]]:
    zeros: list[str] = []
    v = {"apurado": valor(obrigatorio(cbs, "apurado", "cbs.apurado"), "cbs.apurado"),
         "saldo": valor(obrigatorio(cbs, "saldoDevedor", "cbs.saldoDevedor"), "cbs.saldoDevedor")}
    for nome in ("excedente", "inexigivel", "suspenso", "pgtoAntecipado", "extinto"):
        v[nome] = opcional(cbs, nome, f"cbs.{nome}", zeros)
    return v, zeros


def valores_credito(cbs: dict) -> tuple[dict, list[str]]:
    zeros: list[str] = []
    v = {"apurado": valor(obrigatorio(cbs, "apurado", "cbs.apurado"), "cbs.apurado")}
    v["excedente"] = opcional(cbs, "excedente", "cbs.excedente", zeros)
    ap = obrigatorio(cbs, "apropriacao", "cbs.apropriacao")
    if not isinstance(ap, dict):
        raise RegistroInvalido("cbs.apropriacao: grupo esperado.")
    for nome in ("inapropriavel", "suspenso", "prescrito", "aApropriar", "apropriado"):
        v[nome] = opcional(ap, nome, f"cbs.apropriacao.{nome}", zeros)
    ut = obrigatorio(ap, "utilizacao", "cbs.apropriacao.utilizacao")
    if not isinstance(ut, dict):
        raise RegistroInvalido("cbs.apropriacao.utilizacao: grupo esperado.")
    for nome in ("inutilizavel", "utilizado", "restabelecido"):
        v[nome] = opcional(ut, nome, f"cbs.apropriacao.utilizacao.{nome}", zeros)
    nu = obrigatorio(ut, "naoUtilizado", "cbs.apropriacao.utilizacao.naoUtilizado")
    if not isinstance(nu, dict):
        raise RegistroInvalido("cbs.apropriacao.utilizacao.naoUtilizado: grupo esperado.")
    campo = "cbs.apropriacao.utilizacao.naoUtilizado.saldoCredor"
    v["saldo"] = valor(obrigatorio(nu, "saldoCredor", campo), campo)
    v["pedidoRessarcimento"] = opcional(nu, "pedidoRessarcimento",
                                        "cbs.apropriacao.utilizacao.naoUtilizado.pedidoRessarcimento", zeros)
    return v, zeros


def _registro(api: str, pa: str, reg: object) -> dict:
    if not isinstance(reg, dict):
        raise RegistroInvalido("registro: objeto esperado.")
    origem = inteiro(obrigatorio(reg, "origem", "origem"), "origem")
    documento = inteiro(obrigatorio(reg, "documento", "documento"), "documento")
    if documento not in DOCUMENTOS:
        raise RegistroInvalido(f"documento: código {documento} fora da tabela do contrato.")
    chave = texto(obrigatorio(reg, "chave", "chave"), "chave", 100)
    emissao = obrigatorio(reg, "emissao", "emissao")
    registro = obrigatorio(reg, "registro", "registro")
    data_iso(emissao, "emissao")
    data_iso(registro, "registro")
    atualizacao = data_iso(obrigatorio(reg, "atualizacao", "atualizacao"), "atualizacao")
    cbs = obrigatorio(reg, "cbs", "cbs")
    if not isinstance(cbs, dict):
        raise RegistroInvalido("cbs: grupo esperado.")
    vals, zeros = valores_debito(cbs) if api == "debitos" else valores_credito(cbs)
    return {"origem": origem, "documento": documento, "chave": chave, "emissao": emissao, "registro": registro,
            "atualizacao": atualizacao, "valores": vals, "zeros": zeros}


def _normal(r: dict) -> dict:
    """Conteúdo normalizado para comparar versões (10 e 10.00 são o mesmo valor; o texto bruto fica na observação)."""
    return {"emissao": r["emissao"], "registro": r["registro"], "atualizacao": r["atualizacao"].isoformat(),
            "valores": {k: format(v, "f") for k, v in sorted(r["valores"].items())}, "zeros": sorted(r["zeros"])}


def _aplicar_valores(reg: ApuracaoCbsRegistro, vals: dict | None) -> None:
    for nome, col in CBS_COLUNAS.items():
        setattr(reg, col, None if vals is None else vals.get(nome))


def arquivo_existente(s: Session, company_id: str, ambiente: str, orgao: str, sha: str) -> ApuracaoArquivo | None:
    return s.scalar(select(ApuracaoArquivo).where(
        ApuracaoArquivo.company_id == company_id, ApuracaoArquivo.ambiente == ambiente,
        ApuracaoArquivo.orgao == orgao, ApuracaoArquivo.sha256 == sha))


def integrar(s: Session, *, company_id: str, ambiente: str, raiz: str, api: str, dados: bytes, now: datetime,
             solicitacao_id: str | None = None, tiquete: str | None = None, simulado: bool = False,
             nome: str | None = None, enviado_por: str | None = None) -> ApuracaoArquivo:
    """Guarda o bruto e trata os registros. Mesmo conteúdo já recebido => devolve o arquivo existente (idempotente)."""
    if api not in LISTA and api not in pagamentos_d.APIS_PAGAMENTO:
        raise ValueError("api inválida")
    sha = hashlib.sha256(dados).hexdigest()
    existente = arquivo_existente(s, company_id, ambiente, "CBS", sha)
    if existente is not None:
        return existente
    blob = store_blob(s, company_id, dados, "APURACAO", now)
    arq = ApuracaoArquivo(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, orgao="CBS", api=api,
                          origem="CONSULTA" if solicitacao_id else "UPLOAD", solicitacao_id=solicitacao_id,
                          blob_id=blob.id, sha256=sha, tamanho=len(dados),
                          nome=(nome or f"cbs-{api}-{(tiquete or sha[:12])}.json")[:160], simulado=simulado,
                          contrato=CONTRATO_CBS, status="PROCESSADO", enviado_por=enviado_por, recebido_em=now)
    s.add(arq)
    s.flush()
    return tratar(s, arq, dados, company_id=company_id, ambiente=ambiente, raiz=raiz, api=api, now=now,
                  tiquete=tiquete)


def tratar(s: Session, arq: ApuracaoArquivo, dados: bytes, *, company_id: str, ambiente: str, raiz: str, api: str,
           now: datetime, tiquete: str | None = None) -> ApuracaoArquivo:
    """Valida o cabeçalho e trata os registros de um arquivo JÁ guardado (bruto e registro em apuracao_arquivos).
    Usado no recebimento e no reprocessamento do MESMO arquivo (reprocessar.py): a regra da raiz é a mesma."""
    detalhe: dict | None = None
    try:
        corpo = ler_json(dados)
        if not isinstance(corpo, dict):
            raise ArquivoInvalido("ESTRUTURA_INVALIDA", "Objeto JSON esperado na raiz do arquivo.")
        for campo in ("tiqueteSolicitacao", "ni", "niConsumidor", "geradoEm", "apuracao"):
            if campo not in corpo:
                raise ArquivoInvalido("ESTRUTURA_INVALIDA", f"Campo obrigatório ausente: {campo}.")
        designada = raiz_do_ni(corpo["ni"])
        if designada != raiz:
            detalhe = {"ni_forma": forma(corpo["ni"]), "ni_designa_raiz": designada is not None}
            raise ArquivoInvalido("NI_DIVERGENTE", "O arquivo é de outra raiz de CNPJ: nada foi tratado. "
                                  + (f"O campo ni veio como {detalhe['ni_forma']} e designa outra raiz."
                                     if designada is not None else
                                     f"O campo ni veio como {detalhe['ni_forma']}, que não designa uma raiz de CNPJ."))
        if tiquete is not None and corpo["tiqueteSolicitacao"] != tiquete:
            raise ArquivoInvalido("TIQUETE_DIVERGENTE", "O arquivo não corresponde ao tíquete da solicitação.")
        if not isinstance(corpo["apuracao"], list):
            raise ArquivoInvalido("ESTRUTURA_INVALIDA", "apuracao: lista esperada.")
        arq.gerado_em = str(corpo["geradoEm"])[:40]
    except ArquivoInvalido as exc:
        erro = {"code": exc.codigo, "message": exc.mensagem}
        arq.status, arq.erros = "REJEITADO", [{**erro, "detalhe": detalhe} if detalhe else erro]
        arq.resumo = {"registros": 0}
        return arq
    if api in pagamentos_d.APIS_PAGAMENTO:
        return pagamentos_d.tratar(s, arq, corpo, company_id=company_id, ambiente=ambiente, raiz=raiz, api=api,
                                   now=now)

    # 1) observa cada registro (imutável) e calcula identidades
    itens: list[tuple[ApuracaoObservacao, dict | None]] = []
    erros: list[dict] = []
    pos = 0
    for grupo in corpo["apuracao"]:
        try:
            pa = _pa(obrigatorio(grupo, "pa", "pa"))
            lista = obrigatorio(grupo, LISTA[api], LISTA[api])
            if not isinstance(lista, list):
                raise RegistroInvalido(f"{LISTA[api]}: lista esperada.")
        except RegistroInvalido as exc:
            pos += 1
            obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                     orgao="CBS", identidade=None, conteudo_hash=hash_conteudo(grupo),
                                     conteudo=jsonavel({"grupo": grupo if isinstance(grupo, dict) else str(grupo)[:200]}),
                                     resultado="INVALIDO", erro=str(exc)[:300])
            s.add(obs)
            if len(erros) < MAX_ERROS:
                erros.append({"posicao": pos, "code": "GRUPO_INVALIDO", "message": str(exc)[:300]})
            continue
        for reg in lista:
            pos += 1
            try:
                r = _registro(api, pa, reg)
                r["pa"] = pa
                ident = identidade(company_id, ambiente, raiz, api, pa, r["origem"], r["documento"], r["chave"])
                obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                         orgao="CBS", identidade=ident, conteudo_hash=hash_conteudo(_normal(r)),
                                         conteudo=jsonavel({"pa": pa, "registro": reg}), resultado="NOVO")
                itens.append((obs, r))
            except RegistroInvalido as exc:
                obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                         orgao="CBS", identidade=None, conteudo_hash=hash_conteudo(reg),
                                         conteudo=jsonavel({"pa": pa, "registro": reg}), resultado="INVALIDO",
                                         erro=str(exc)[:300])
                if len(erros) < MAX_ERROS:
                    erros.append({"posicao": pos, "code": "REGISTRO_INVALIDO", "message": str(exc)[:300]})
            s.add(obs)
    s.flush()

    # 2) aplica ao estado atual
    repetidas = Counter(o.identidade for o, _ in itens)
    feitos: set[str] = set()
    for obs, r in itens:
        ident = obs.identidade
        atual = s.scalar(select(ApuracaoCbsRegistro).where(ApuracaoCbsRegistro.identidade == ident).with_for_update())
        if repetidas[ident] > 1:
            obs.resultado = "AMBIGUO"
            if ident in feitos:
                continue
            feitos.add(ident)
            if atual is None:
                atual = ApuracaoCbsRegistro(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, api=api,
                                            pa=r["pa"], origem=r["origem"], documento=r["documento"], chave=r["chave"],
                                            identidade=ident, emissao=r["emissao"], registro=r["registro"],
                                            atualizacao=r["atualizacao"], observacao_id=obs.id, arquivo_id=arq.id)
                _aplicar_valores(atual, None)
                s.add(atual)
            atual.situacao, atual.conflito_observacao_id, atual.atualizado_em = "AMBIGUO", obs.id, now
            continue
        if atual is None:
            atual = ApuracaoCbsRegistro(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, api=api, pa=r["pa"],
                                        origem=r["origem"], documento=r["documento"], chave=r["chave"], identidade=ident)
            s.add(atual)
            obs.resultado = "NOVO"
        else:
            ref = s.get(ApuracaoObservacao, atual.observacao_id)
            if r["atualizacao"] < atual.atualizacao:
                obs.resultado = "HISTORICO"
                continue
            if r["atualizacao"] == atual.atualizacao:
                versoes = {ref.conteudo_hash if ref else None}
                if atual.conflito_observacao_id:
                    outra = s.get(ApuracaoObservacao, atual.conflito_observacao_id)
                    versoes.add(outra.conteudo_hash if outra else None)
                if obs.conteudo_hash in versoes and atual.situacao != "AMBIGUO":
                    obs.resultado = "IGUAL"
                    continue
                obs.resultado = "CONFLITO"
                atual.situacao, atual.conflito_observacao_id, atual.atualizado_em = "CONFLITO", obs.id, now
                continue
            obs.resultado = "ATUALIZOU"
        atual.emissao, atual.registro, atual.atualizacao = r["emissao"], r["registro"], r["atualizacao"]
        atual.situacao, atual.observacao_id, atual.conflito_observacao_id = "ATUAL", obs.id, None
        atual.arquivo_id, atual.zeros_por_regra, atual.atualizado_em = arq.id, sorted(r["zeros"]) or None, now
        _aplicar_valores(atual, r["valores"])
        s.flush()
    cont = Counter(o.resultado for o, _ in itens)
    arq.resumo = {"registros": pos, "validos": len(itens), "invalidos": pos - len(itens),
                  **{k.lower(): cont.get(k, 0) for k in ("NOVO", "ATUALIZOU", "IGUAL", "HISTORICO", "CONFLITO",
                                                          "AMBIGUO")}}
    arq.erros = erros or None
    return arq


def totais(s: Session, company_id: str, ambiente: str, api: str, pa: str | None = None) -> dict:
    """Somas só do que é ATUAL (único e sem conflito) + quantos ficaram de fora e por quê."""
    q = select(ApuracaoCbsRegistro).where(ApuracaoCbsRegistro.company_id == company_id,
                                         ApuracaoCbsRegistro.ambiente == ambiente, ApuracaoCbsRegistro.api == api)
    if pa:
        q = q.where(ApuracaoCbsRegistro.pa == pa)
    soma = {col: Decimal("0.00") for col in CBS_COLUNAS.values()}
    fora = Counter()
    n = 0
    zeros = 0
    for r in s.scalars(q):
        if r.situacao != "ATUAL":
            fora[r.situacao] += 1
            continue
        n += 1
        zeros += 1 if r.zeros_por_regra else 0
        for col in CBS_COLUNAS.values():
            v = getattr(r, col)
            if v is not None:
                soma[col] += v
    campos = CAMPOS_DEBITO if api == "debitos" else CAMPOS_CREDITO
    return {"api": api, "pa": pa, "registros_somados": n, "fora_dos_totais": dict(fora),
            "registros_com_zero_por_regra": zeros,
            "valores": {c: (format(soma[c], "f") if n else None) for c in campos}}


CAMPOS_DEBITO = ("apurado", "extinto", "saldo", "suspenso", "inexigivel", "excedente", "pgto_antecipado")
CAMPOS_CREDITO = ("apurado", "a_apropriar", "apropriado", "utilizado", "saldo", "excedente", "inapropriavel",
                  "suspenso", "prescrito", "inutilizavel", "restabelecido", "pedido_ressarcimento")


def registro_out(r: ApuracaoCbsRegistro) -> dict:
    campos = CAMPOS_DEBITO if r.api == "debitos" else CAMPOS_CREDITO
    return {"id": r.id, "api": r.api, "pa": r.pa, "origem": r.origem, "documento": r.documento,
            "documento_nome": DOCUMENTOS.get(r.documento), "chave": r.chave, "emissao": r.emissao,
            "registro": r.registro, "atualizacao": r.atualizacao, "situacao": r.situacao,
            "zeros_por_regra": r.zeros_por_regra or [], "arquivo_id": r.arquivo_id,
            "valores": {c: (format(getattr(r, c), "f") if getattr(r, c) is not None else None) for c in campos}}
