"""Pagamentos (PCONT e RAD recebidos como fornecedor) e recolhimentos como adquirente (RAD) da CBS.

Contratos: RFB "Consultar pagamentos de CBS" e "Consultar recolhimentos de CBS como adquirente" (docs v1.3 de
13/11/2026). As duas APIs estão SÓ DOCUMENTADAS (a liberação não foi confirmada): nesta versão só o governo SIMULADO
(ambiente "mock") as atende; o conector real as bloqueia.

O que o contrato traz: número do DARF, tipo (1 = RAD, 2 = PCONT), data de arrecadação e a composição (sequencial, PA,
vencimento, principal, multa, juros, total; no RAD também a chave do documento e o NI do contribuinte/fornecedor).
O que NÃO traz (e o CTRL não calcula nem presume): valor alocado/utilizado de cada pagamento na apuração, saldo de
pagamento não utilizado, "a transferir", pagamento a maior, extinção do débito por forma. A extinção e o saldo
devedor vêm SÓ do registro de débito; um pagamento recebido aqui nunca reduz saldo nenhum.

Identidade candidata (o contrato não declara identificador): (empresa, ambiente, raiz, API, número do DARF,
sequencial da composição). Sem data de atualização no contrato: mesma identidade com conteúdo diferente = CONFLITO
(fora dos totais), nunca "a mais nova vence"; com o mesmo conteúdo = IGUAL (reprocessar não duplica).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import ApuracaoArquivo, ApuracaoCbsPagamento, ApuracaoObservacao
from .comum import RegistroInvalido, hash_conteudo, identidade, inteiro, jsonavel, obrigatorio, texto, valor

APIS_PAGAMENTO = ("pagamentos", "recolhimentos")
TIPOS = {1: "RAD — recolhimento pelo adquirente", 2: "PCONT — pagamento pelo contribuinte"}
NAO_INFORMADO = [
    "Valor alocado/utilizado de cada pagamento na apuração e saldo de pagamento não utilizado.",
    "Valores \"a transferir\" e pagamento a maior.",
    "Extinção do débito por forma (pagamento, RAD, split payment, compensação): o registro de débito traz só o "
    "total extinto.",
]
MAX_ERROS = 200


def _pa(v: object) -> str:
    if not isinstance(v, str) or len(v) != 7 or v[2] != "/" or not (v[:2] + v[3:]).isdigit():
        raise RegistroInvalido("pa: formato MM/AAAA esperado.")
    mes, ano = int(v[:2]), int(v[3:])
    if not 1 <= mes <= 12 or not 2000 <= ano <= 2100:
        raise RegistroInvalido("pa: mês/ano inválido.")
    return f"{ano:04d}-{mes:02d}"


def _data(v: object, campo: str) -> str:
    if not isinstance(v, str):
        raise RegistroInvalido(f"{campo}: data AAAA-MM-DD esperada.")
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise RegistroInvalido(f"{campo}: data AAAA-MM-DD inválida.") from None


def _ni(v: object, campo: str, obrigatorio_: bool) -> str | None:
    if v is None and not obrigatorio_:
        return None
    t = texto(v, campo, 14)
    if len(t) not in (11, 14):
        raise RegistroInvalido(f"{campo}: CPF ou CNPJ esperado.")
    return t


def _itens(api: str, data_arrecadacao: str, pag: object) -> list[dict]:
    if not isinstance(pag, dict):
        raise RegistroInvalido("pagamento: objeto esperado.")
    darf = texto(obrigatorio(pag, "numeroDARF", "numeroDARF"), "numeroDARF", 17)
    tipo = inteiro(obrigatorio(pag, "tipo", "tipo"), "tipo")
    if tipo not in ((1,) if api == "recolhimentos" else (1, 2)):
        raise RegistroInvalido(f"tipo: {tipo} fora da tabela do contrato.")
    ni_adq = _ni(pag.get("niAdquirente"), "niAdquirente", False) if api == "pagamentos" else None
    ni_contrib = _ni(pag.get("niContribuinte"), "niContribuinte", False) if api == "pagamentos" else None
    comp = obrigatorio(pag, "composicao", "composicao")
    if not isinstance(comp, list) or not comp:
        raise RegistroInvalido("composicao: lista com ao menos um item esperada.")
    out = []
    for item in comp:
        if not isinstance(item, dict):
            raise RegistroInvalido("composicao: objeto esperado.")
        seq = inteiro(obrigatorio(item, "sequencial", "composicao.sequencial"), "composicao.sequencial")
        it = {"numero_darf": darf, "tipo": tipo, "data_arrecadacao": data_arrecadacao, "sequencial": seq,
              "pa": _pa(obrigatorio(item, "pa", "composicao.pa")),
              "vencimento": _data(obrigatorio(item, "vencimento", "composicao.vencimento"), "composicao.vencimento"),
              "ni_adquirente": ni_adq, "ni_contribuinte": ni_contrib, "ni_fornecedor": None,
              "chave_dfe": texto(item.get("chaveDFE"), "composicao.chaveDFE", 100, obrigatorio_=False)}
        if api == "pagamentos" and tipo == 1:  # RAD recebido como fornecedor: NI do contribuinte vem no item
            it["ni_contribuinte"] = _ni(item.get("niContribuinte"), "composicao.niContribuinte", False) \
                or it["ni_contribuinte"]
        if api == "recolhimentos":
            it["ni_fornecedor"] = _ni(obrigatorio(item, "niFornecedor", "composicao.niFornecedor"),
                                      "composicao.niFornecedor", True)
        for nome in ("principal", "multa", "juros", "total"):
            it[nome] = valor(obrigatorio(item, nome, f"composicao.{nome}"), f"composicao.{nome}")
        out.append(it)
    return out


def _normal(it: dict) -> dict:
    return {k: (format(v, "f") if isinstance(v, Decimal) else v) for k, v in sorted(it.items())}


def tratar(s: Session, arq: ApuracaoArquivo, corpo: dict, *, company_id: str, ambiente: str, raiz: str, api: str,
           now: datetime) -> ApuracaoArquivo:
    """Trata o arquivo (cabeçalho já conferido por cbs.integrar). Tudo na transação de quem chama."""
    itens: list[tuple[ApuracaoObservacao, dict]] = []
    erros: list[dict] = []
    pos = 0

    def invalido(conteudo: object, exc: RegistroInvalido, code: str) -> None:
        nonlocal pos
        s.add(ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                 orgao="CBS", identidade=None, conteudo_hash=hash_conteudo(jsonavel(conteudo)),
                                 conteudo=jsonavel(conteudo if isinstance(conteudo, dict) else {"valor": str(conteudo)}),
                                 resultado="INVALIDO", erro=str(exc)[:300]))
        if len(erros) < MAX_ERROS:
            erros.append({"posicao": pos, "code": code, "message": str(exc)[:300]})

    for grupo in corpo["apuracao"]:
        try:
            data_arr = _data(obrigatorio(grupo, "dataArrecadacao", "dataArrecadacao"), "dataArrecadacao")
            lista = obrigatorio(grupo, "pagamentos", "pagamentos")
            if not isinstance(lista, list):
                raise RegistroInvalido("pagamentos: lista esperada.")
        except RegistroInvalido as exc:
            pos += 1
            invalido({"grupo": grupo if isinstance(grupo, dict) else str(grupo)[:200]}, exc, "GRUPO_INVALIDO")
            continue
        for pag in lista:
            try:
                its = _itens(api, data_arr, pag)
            except RegistroInvalido as exc:
                pos += 1
                invalido(pag, exc, "REGISTRO_INVALIDO")
                continue
            for it in its:  # uma observação por item da composição
                pos += 1
                ident = identidade(company_id, ambiente, raiz, api, it["numero_darf"], it["sequencial"])
                obs = ApuracaoObservacao(arquivo_id=arq.id, posicao=pos, company_id=company_id, ambiente=ambiente,
                                         orgao="CBS", identidade=ident, conteudo_hash=hash_conteudo(_normal(it)),
                                         conteudo=jsonavel({"dataArrecadacao": data_arr, "pagamento": pag,
                                                            "sequencial": it["sequencial"]}),
                                         resultado="NOVO")
                s.add(obs)
                itens.append((obs, it))
    s.flush()

    repetidas = Counter(o.identidade for o, _ in itens)
    feitos: set[str] = set()
    for obs, it in itens:
        ident = obs.identidade
        atual = s.scalar(select(ApuracaoCbsPagamento).where(ApuracaoCbsPagamento.identidade == ident)
                         .with_for_update())
        if repetidas[ident] > 1:
            obs.resultado = "AMBIGUO"
            if ident in feitos:
                continue
            feitos.add(ident)
            if atual is None:
                atual = ApuracaoCbsPagamento(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, api=api,
                                             identidade=ident, observacao_id=obs.id, arquivo_id=arq.id,
                                             **{k: (None if k in ("principal", "multa", "juros", "total") else v)
                                                for k, v in it.items()})
                s.add(atual)
            atual.situacao, atual.conflito_observacao_id, atual.atualizado_em = "AMBIGUO", obs.id, now
            continue
        if atual is not None:
            ref = s.get(ApuracaoObservacao, atual.observacao_id)
            if ref is not None and ref.conteudo_hash == obs.conteudo_hash and atual.situacao == "ATUAL":
                obs.resultado = "IGUAL"
                continue
            obs.resultado = "CONFLITO"
            atual.situacao, atual.conflito_observacao_id, atual.atualizado_em = "CONFLITO", obs.id, now
            continue
        s.add(ApuracaoCbsPagamento(company_id=company_id, ambiente=ambiente, cnpj_raiz=raiz, api=api, identidade=ident,
                                   situacao="ATUAL", observacao_id=obs.id, arquivo_id=arq.id, atualizado_em=now,
                                   **it))
        s.flush()
    cont = Counter(o.resultado for o, _ in itens)
    arq.resumo = {"registros": len(itens) + len(erros), "validos": len(itens), "invalidos": len(erros),
                  **{k.lower(): cont.get(k, 0) for k in ("NOVO", "IGUAL", "CONFLITO", "AMBIGUO")}}
    arq.erros = erros or None
    return arq


def pagamento_out(p: ApuracaoCbsPagamento) -> dict:
    def f(v: Decimal | None) -> str | None:
        return format(v, "f") if v is not None else None

    return {"id": p.id, "api": p.api, "numero_darf": p.numero_darf, "tipo": p.tipo, "tipo_nome": TIPOS.get(p.tipo),
            "data_arrecadacao": p.data_arrecadacao, "sequencial": p.sequencial, "pa": p.pa, "vencimento": p.vencimento,
            "ni_adquirente": p.ni_adquirente, "ni_contribuinte": p.ni_contribuinte, "ni_fornecedor": p.ni_fornecedor,
            "chave_dfe": p.chave_dfe, "principal": f(p.principal), "multa": f(p.multa), "juros": f(p.juros),
            "total": f(p.total), "situacao": p.situacao, "arquivo_id": p.arquivo_id,
            # o contrato não informa a utilização do pagamento: nunca preenchido com estimativa
            "alocado": None, "saldo_nao_utilizado": None}


def totais(s: Session, company_id: str, ambiente: str, pa: str | None = None) -> dict:
    """Somas por API e tipo, só do que é ATUAL. São valores ARRECADADOS (total da composição), não alocações."""
    q = select(ApuracaoCbsPagamento).where(ApuracaoCbsPagamento.company_id == company_id,
                                           ApuracaoCbsPagamento.ambiente == ambiente)
    if pa:
        q = q.where(ApuracaoCbsPagamento.pa == pa)
    soma: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    n: Counter = Counter()
    fora: Counter = Counter()
    for p in s.scalars(q):
        if p.situacao != "ATUAL":
            fora[p.situacao] += 1
            continue
        chave = {("pagamentos", 2): "pcont", ("pagamentos", 1): "rad_recebido",
                 ("recolhimentos", 1): "rad_recolhido"}[(p.api, p.tipo)]
        soma[chave] += p.total
        n[chave] += 1
    return {"pa": pa, "fora_dos_totais": dict(fora),
            "valores": {k: (format(soma[k], "f") if n[k] else None) for k in ("pcont", "rad_recebido", "rad_recolhido")},
            "itens": {k: n[k] for k in ("pcont", "rad_recebido", "rad_recolhido")},
            "nao_informado": NAO_INFORMADO}


def vinculados(s: Session, company_id: str, ambiente: str, chave: str, api_registro: str) -> list[dict]:
    """RAD ligados a uma operação pela chave do documento (vínculo oficial: chaveDFE da composição).
    Débito (fornecedor): RAD recebidos (API pagamentos, tipo 1). Crédito (adquirente): recolhimentos como adquirente."""
    api = "pagamentos" if api_registro == "debitos" else "recolhimentos"
    q = select(ApuracaoCbsPagamento).where(ApuracaoCbsPagamento.company_id == company_id,
                                           ApuracaoCbsPagamento.ambiente == ambiente,
                                           ApuracaoCbsPagamento.api == api, ApuracaoCbsPagamento.tipo == 1,
                                           ApuracaoCbsPagamento.chave_dfe == chave)
    return [pagamento_out(p) for p in s.scalars(q.order_by(ApuracaoCbsPagamento.data_arrecadacao,
                                                           ApuracaoCbsPagamento.numero_darf))]
