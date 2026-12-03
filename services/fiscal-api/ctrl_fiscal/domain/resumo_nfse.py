"""Conteúdo tratado da NFS-e para exportação: planilha consolidada, resumo do PDF reunido e pacote completo.

Fonte: campos ESTRUTURADOS do XML oficial guardado (infNFSe e DPS) e a situação atual do documento na plataforma
(eventos oficiais já ingeridos). Nada é extraído da descrição livre.

- Campo ausente no XML continua ausente (célula vazia / "—"), nunca zero.
- Tributo APURADO (vISSQN; vPis/vCofins fora da modalidade 1), tributo APROXIMADO (totTrib, Lei 12.741, não exportado
  aqui) e RETENÇÃO ficam em colunas distintas.
- ISS retido = vISSQN só com tpRetISSQN 2 ou 3; com tpRetISSQN 1 o XML diz "não retido" (0,00).
- Contribuições sociais: o leiaute traz UM valor retido (vRetCSLL) e a modalidade (tpRetPisCofins) que diz quais
  contribuições ele cobre; mesmo critério de retencoes_doc (modalidade 1: vRetCSLL + vPis + vCofins, NT 008 v1.02).
  PIS, COFINS e CSLL em colunas próprias só quando a modalidade cobre UMA contribuição (5, 6 ou 8); a que a modalidade
  declara não retida é 0,00; nenhum rateio do valor consolidado.
- Total das retenções = vTotalRet e líquido = vLiq, como estão no XML (não recalculados nem somados de novo).
- IBS/CBS (infNFSe/IBSCBS) em colunas próprias, fora das retenções.
- Totais: só notas autorizadas com XML (canceladas, substituídas e de situação desconhecida aparecem, mas ficam fora).
"""
from __future__ import annotations

import io
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from defusedxml import ElementTree as SafeET

from ..danfse.campos import DASH, NS, TP_RET_ISSQN, _dec, _f, _prestador, _pessoa, _t
from .retencoes_doc import TP_RET_PIS_COFINS, TP_RET_PIS_COFINS_LABELS

TITULO = "Resumo do CTRL Fiscal"
AVISO = ("Resumo gerado pelo CTRL Fiscal a partir dos campos estruturados do XML oficial de cada NFS-e. "
         "Não é documento fiscal e não substitui o DANFSe nem o XML.")

# (chave, cabeçalho, tipo) — tipo: txt | int | money | pct | date | datetime
COLUNAS: list[tuple[str, str, str]] = [
    ("seq", "Seq.", "int"),
    ("numero", "Número da NFS-e", "txt"),
    ("chave", "Chave de acesso", "txt"),
    ("direcao", "Direção", "txt"),
    ("situacao", "Situação", "txt"),
    ("emissao", "Emissão da NFS-e", "datetime"),
    ("competencia", "Competência", "date"),
    ("prestador", "Prestador", "txt"),
    ("prestador_doc", "CPF/CNPJ do prestador", "txt"),
    ("tomador", "Tomador", "txt"),
    ("tomador_doc", "CPF/CNPJ do tomador", "txt"),
    ("descricao", "Descrição do serviço", "txt"),
    ("bruto", "Valor bruto do serviço (vServ)", "money"),
    ("desc_incond", "Desconto incondicionado", "money"),
    ("desc_cond", "Desconto condicionado", "money"),
    ("deducoes", "Deduções/reduções", "money"),
    ("base_iss", "Base de cálculo do ISS", "money"),
    ("aliq_iss", "Alíquota do ISS (%)", "pct"),
    ("iss_apurado", "ISS apurado (vISSQN)", "money"),
    ("iss_retencao", "Retenção do ISS (tpRetISSQN)", "txt"),
    ("iss_retido", "ISS retido", "money"),
    ("irrf", "IRRF retido", "money"),
    ("inss", "INSS/CP retido", "money"),
    ("contrib", "Contribuições sociais retidas (valor consolidado)", "money"),
    ("contrib_modalidade", "Modalidade das contribuições (tpRetPisCofins)", "txt"),
    ("pis_retido", "PIS retido", "money"),
    ("cofins_retido", "COFINS retido", "money"),
    ("csll_retido", "CSLL retida", "money"),
    ("pis_apurado", "PIS apurado (não retido)", "money"),
    ("cofins_apurado", "COFINS apurado (não retido)", "money"),
    ("total_retencoes", "Total das retenções (vTotalRet)", "money"),
    ("liquido", "Valor líquido (vLiq)", "money"),
    ("ibscbs_base", "Base do IBS/CBS", "money"),
    ("ibs_uf", "IBS estadual", "money"),
    ("ibs_mun", "IBS municipal", "money"),
    ("ibs", "IBS total", "money"),
    ("cbs", "CBS", "money"),
    ("total_ibscbs", "Valor líquido + IBS/CBS (vTotNF)", "money"),
    ("origem", "Origem dos valores", "txt"),
]
MONEY = [k for k, _, t in COLUNAS if t == "money"]
ZERO = Decimal("0.00")


class XmlIlegivel(ValueError):
    """XML guardado não é uma NFS-e legível (sem infNFSe/DPS)."""


def _nome(v: str) -> str | None:
    return None if v in (None, "", DASH) else v


def _iso_datahora(v: str | None) -> datetime | None:
    """Hora registrada no próprio XML (sem conversão de fuso), sem o deslocamento."""
    if not v:
        return None
    try:
        return datetime.fromisoformat(v).replace(tzinfo=None)
    except ValueError:
        return None


def _iso_data(v: str | None) -> date | None:
    if not v:
        return None
    try:
        return date.fromisoformat(v[:10])
    except ValueError:
        return None


def valores_do_xml(xml: bytes) -> dict[str, Any]:
    """Campos estruturados da NFS-e. Ausente → None. Monetários em Decimal, como no XML."""
    try:
        root = SafeET.fromstring(xml, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except SafeET.ParseError as exc:
        raise XmlIlegivel("XML inválido") from exc
    inf = _f(root, "infNFSe") if root.tag == f"{NS}NFSe" else None
    dps = _f(inf, "DPS/infDPS")
    if inf is None or dps is None:
        raise XmlIlegivel("XML não é uma NFS-e (NFSe/infNFSe/DPS)")
    nfse_id = inf.get("Id") or ""
    prest = _prestador(inf, dps, _t(dps, "tpEmit"))
    toma_g = _f(dps, "toma")
    toma = _pessoa(toma_g) if toma_g is not None else None
    vals = _f(inf, "valores")
    tm = _f(dps, "valores/trib/tribMun")
    tf = _f(dps, "valores/trib/tribFed")
    ib = _f(inf, "IBSCBS")

    tp_ret_iss = _t(tm, "tpRetISSQN")
    iss_apurado = _dec(_t(vals, "vISSQN"))
    if tp_ret_iss in ("2", "3"):
        iss_retido = iss_apurado  # retido: o valor é o vISSQN (ausente continua ausente)
    elif tp_ret_iss == "1":
        iss_retido = ZERO  # o XML declara "não retido"
    else:
        iss_retido = None

    code = _t(tf, "piscofins/tpRetPisCofins")
    v_pis, v_cofins = _dec(_t(tf, "piscofins/vPis")), _dec(_t(tf, "piscofins/vCofins"))
    v_ret_csll = _dec(_t(tf, "vRetCSLL"))
    if code == "1":
        partes = [v for v in (v_ret_csll, v_pis, v_cofins) if v is not None]
        contrib = sum(partes, Decimal("0")) if partes else None
        pis_apurado = cofins_apurado = None  # na modalidade 1 vPis/vCofins compõem a retenção (NT 008 v1.02)
    else:
        contrib = v_ret_csll
        pis_apurado, cofins_apurado = v_pis, v_cofins
    separado: dict[str, Decimal | None] = {"pis": None, "cofins": None, "csll": None}
    cobertura = TP_RET_PIS_COFINS.get(code or "")
    if cobertura is not None:
        retidas = [n for n, c in zip(("pis", "cofins", "csll"), cobertura) if c]
        for n, c in zip(("pis", "cofins", "csll"), cobertura):
            if c is False:
                separado[n] = ZERO  # a modalidade declara não retida
        if len(retidas) == 1:
            separado[retidas[0]] = contrib  # o valor consolidado cobre uma só contribuição

    deducoes = _dec(_t(dps, "valores/vDedRed/vDR"))
    if deducoes is None:
        deducoes = _dec(_t(vals, "vCalcDR"))
    if deducoes is None:
        # NT 009 (Anexo I 20261124, E1295): ajuste da BC do ISSQN = vAjusteBCISSQN (DPS) + vCalcAjusteBCISSQN (Sefin).
        # Só o que existe entra na soma; nenhum dos dois no XML => None (campo ausente não vira zero).
        partes = [d for d in (_dec(_t(dps, "valores/vAjusteBC/vAjusteBCISSQN")), _dec(_t(vals, "vCalcAjusteBCISSQN")))
                  if d is not None]
        deducoes = sum(partes, Decimal("0")) if partes else None

    return {
        "numero": _t(inf, "nNFSe"),
        "chave": nfse_id[3:] if nfse_id.startswith("NFS") else (nfse_id or None),
        "emissao": _iso_datahora(_t(inf, "dhProc")),
        "competencia": _iso_data(_t(dps, "dCompet")),
        "prestador": _nome(prest.nome),
        "prestador_doc": _nome(prest.doc),
        "tomador": _nome(toma.nome) if toma else None,
        "tomador_doc": _nome(toma.doc) if toma else None,
        "descricao": _t(dps, "serv/cServ/xDescServ"),
        "bruto": _dec(_t(dps, "valores/vServPrest/vServ")),
        "desc_incond": _dec(_t(dps, "valores/vDescCondIncond/vDescIncond")),
        "desc_cond": _dec(_t(dps, "valores/vDescCondIncond/vDescCond")),
        "deducoes": deducoes,
        "base_iss": _dec(_t(vals, "vBC")),
        "aliq_iss": _dec(_t(vals, "pAliqAplic")),
        "iss_apurado": iss_apurado,
        "iss_retencao": TP_RET_ISSQN.get(tp_ret_iss, tp_ret_iss) if tp_ret_iss else None,
        "iss_retido": iss_retido,
        "irrf": _dec(_t(tf, "vRetIRRF")),
        "inss": _dec(_t(tf, "vRetCP")),
        "contrib": contrib,
        "contrib_modalidade": (f"{code} - {TP_RET_PIS_COFINS_LABELS.get(code, '')}".rstrip(" -") if code else None),
        "pis_retido": separado["pis"],
        "cofins_retido": separado["cofins"],
        "csll_retido": separado["csll"],
        "pis_apurado": pis_apurado,
        "cofins_apurado": cofins_apurado,
        "total_retencoes": _dec(_t(vals, "vTotalRet")),
        "liquido": _dec(_t(vals, "vLiq")),
        "ibscbs_base": _dec(_t(ib, "valores/vBC")),
        "ibs_uf": _dec(_t(ib, "totCIBS/gIBS/gIBSUFTot/vIBSUF")),
        "ibs_mun": _dec(_t(ib, "totCIBS/gIBS/gIBSMunTot/vIBSMun")),
        "ibs": _dec(_t(ib, "totCIBS/gIBS/vIBSTot")),
        "cbs": _dec(_t(ib, "totCIBS/gCBS/vCBS")),
        "total_ibscbs": _dec(_t(ib, "totCIBS/vTotNF")),
    }


SITUACAO = {"AUTHORIZED": "Autorizada", "CANCELLED": "Cancelada", "UNKNOWN": "Situação desconhecida"}


def linha(seq: int, doc: Any, xml: bytes | None, marca: str | None) -> dict[str, Any]:
    """Uma linha do resumo: identificação e situação do documento + valores do XML oficial (se houver)."""
    situacao = {"SUBSTITUÍDA": "Substituída", "CANCELADA": "Cancelada"}.get(marca or "") or SITUACAO.get(doc.status, doc.status)
    row: dict[str, Any] = {k: None for k, _, _ in COLUNAS}
    row.update(seq=seq, numero=doc.number, chave=doc.access_key,
               direcao="Emitida" if doc.direction == "ISSUED" else "Recebida", situacao=situacao)
    if xml is None:
        row["origem"] = "XML oficial indisponível: valores não exportados"
    else:
        try:
            v = valores_do_xml(xml)
        except XmlIlegivel:
            row["origem"] = "XML oficial ilegível: valores não exportados"
        else:
            row.update({k: val for k, val in v.items() if val is not None or k not in ("numero", "chave")})
            row["origem"] = "XML oficial"
    row["entra_no_total"] = situacao == "Autorizada" and row["origem"] == "XML oficial"
    return row


def totais(linhas: list[dict[str, Any]]) -> tuple[dict[str, Decimal | None], dict[str, int], int]:
    """Somas das colunas monetárias só das notas que entram no total; quantas delas não têm o campo; quantas entram."""
    base = [r for r in linhas if r.get("entra_no_total")]
    soma: dict[str, Decimal | None] = {}
    faltam: dict[str, int] = {}
    for k in MONEY:
        vals = [r[k] for r in base if r.get(k) is not None]
        soma[k] = sum(vals, Decimal("0")).quantize(Decimal("0.01")) if vals else None
        faltam[k] = len(base) - len(vals)
    return soma, faltam, len(base)


def _cell(v: Any) -> Any:
    # Neutraliza injeção de fórmula em planilhas (texto vindo do XML).
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def planilha(linhas: list[dict[str, Any]], meta: dict[str, str]) -> bytes:
    """XLSX: aba "Notas" (uma linha por nota + totais) e aba "Leia-me" (origem e critérios)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Notas"
    ws.append([TITULO])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"{meta.get('empresa', '')} · ambiente {meta.get('ambiente', '')} · gerado em {meta.get('gerado_em', '')}"])
    ws.append([AVISO])
    ws.append([])
    cab = 5
    ws.append([h for _, h, _ in COLUNAS])
    for i in range(1, len(COLUNAS) + 1):
        c = ws.cell(row=cab, column=i)
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="E8EEF5")
        c.alignment = Alignment(wrap_text=True, vertical="top")
    fmt = {"money": "#,##0.00", "pct": "0.00", "date": "DD/MM/YYYY", "datetime": "DD/MM/YYYY HH:MM:SS"}
    for r in linhas:
        ws.append([_cell(r.get(k)) for k, _, _ in COLUNAS])
        n = ws.max_row
        for i, (_, _, t) in enumerate(COLUNAS, 1):
            if t in fmt:
                ws.cell(row=n, column=i).number_format = fmt[t]
    soma, faltam, n_total = totais(linhas)
    ws.append([])
    rot = f"Totais das notas autorizadas com XML ({n_total} de {len(linhas)})"
    ws.append([rot] + [None] * (len(COLUNAS) - 1))
    tot_row = ws.max_row
    ws.append(["Notas incluídas no total sem o campo no XML (não somadas)"] + [None] * (len(COLUNAS) - 1))
    falt_row = ws.max_row
    for i, (k, _, t) in enumerate(COLUNAS, 1):
        if t == "money":
            c = ws.cell(row=tot_row, column=i, value=soma[k])
            c.number_format = fmt["money"]
            c.font = Font(bold=True)
            if faltam[k]:
                ws.cell(row=falt_row, column=i, value=faltam[k])
    ws.cell(row=tot_row, column=1).font = Font(bold=True)
    ws.freeze_panes = ws.cell(row=cab + 1, column=3)
    larguras = {"txt": 18, "int": 6, "money": 15, "pct": 10, "date": 12, "datetime": 19}
    for i, (k, _, t) in enumerate(COLUNAS, 1):
        w = {"chave": 52, "descricao": 48, "prestador": 32, "tomador": 32, "contrib_modalidade": 34,
             "origem": 30}.get(k, larguras[t])
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.row_dimensions[cab].height = 45

    li = wb.create_sheet("Leia-me")
    for txt in (
        TITULO, AVISO, "",
        "Origem: campos estruturados do XML oficial guardado de cada nota (infNFSe e DPS). Nada é lido da descrição livre.",
        "Situação: a atual na plataforma, pelos eventos oficiais ingeridos (cancelamento, substituição).",
        "Campo ausente no XML fica com a célula vazia (não é zero).",
        "ISS apurado (vISSQN) é diferente de ISS retido: retido só com tpRetISSQN 2 (tomador) ou 3 (intermediário); "
        "com tpRetISSQN 1 o XML declara 'não retido' (0,00).",
        "Contribuições sociais retidas: o XML traz um valor consolidado (vRetCSLL) e a modalidade (tpRetPisCofins) que "
        "diz quais contribuições ele cobre. PIS, COFINS e CSLL só aparecem separados quando a modalidade cobre uma "
        "única contribuição; nos demais casos o valor não é rateado. Modalidade 1: vRetCSLL + vPis + vCofins (NT 008 v1.02).",
        "PIS/COFINS apurados (vPis/vCofins fora da modalidade 1) são débitos de apuração própria, não retenções, e não "
        "entram no total das retenções.",
        "Total das retenções e valor líquido: vTotalRet e vLiq do XML, sem recálculo. vTotalRet é omitido pelo leiaute "
        "quando não há retenção (célula vazia).",
        "IBS/CBS: colunas próprias (grupo IBSCBS da NFS-e); não são somados às retenções.",
        "Tributos aproximados (Lei 12.741/2012) não são exportados nesta planilha.",
        "Totais: somente notas autorizadas com XML. Canceladas, substituídas e de situação desconhecida são listadas, "
        "mas ficam fora dos totais. A linha abaixo dos totais informa quantas notas incluídas não têm o campo.",
    ):
        li.append([txt])
    li["A1"].font = Font(bold=True, size=13)
    li.column_dimensions["A"].width = 150
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def brl(v: Decimal | None) -> str:
    if v is None:
        return DASH
    s = f"{v.quantize(Decimal('0.01')):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s


def desenhar_resumo(c: Any, linhas: list[dict[str, Any]], meta: dict[str, str], paginas_danfse: int) -> int:
    """Páginas iniciais do PDF reunido, identificadas como resumo do CTRL Fiscal (não fazem parte do DANFSe).
    Usa as fontes já registradas no canvas pelo DANFSe. Devolve quantas páginas desenhou."""
    from reportlab.lib.colors import CMYKColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import cm

    from ..danfse import layout as L

    preto, cinza = CMYKColor(0, 0, 0, 1), CMYKColor(0, 0, 0, 0.08)
    _, page_h = A4
    cols = [("Seq.", 0.9, "l"), ("NFS-e", 1.9, "l"), ("Compet.", 1.5, "l"), ("Prestador", 4.4, "l"),
            ("Tomador", 3.9, "l"), ("Situação", 1.9, "l"), ("Bruto", 2.0, "r"), ("Retenções", 1.9, "r"),
            ("Líquido", 2.0, "r")]
    x0, linha_h, topo_tab, base = 0.30, 0.46, 3.2, 28.2
    por_pagina = int((base - topo_tab - 0.6) / linha_h)
    soma, _, n_total = totais(linhas)
    paginas_linhas = max(1, -(-len(linhas) // por_pagina))
    na_ultima = len(linhas) - (paginas_linhas - 1) * por_pagina
    total_paginas = paginas_linhas + (1 if na_ultima + 3 > por_pagina else 0)  # totais não cabem: página extra

    def y(top: float) -> float:
        return page_h - top * cm

    def texto(x: float, top: float, s: str, bold: bool = False, size: float = 7, w: float | None = None,
              align: str = "l") -> None:
        font = L.FONT_B if bold else L.FONT
        if w is not None:
            s = L._fit(s, w - 0.1, font, size)
        c.setFillColor(preto)
        c.setFont(font, size)
        if align == "r" and w is not None:
            c.drawRightString((x + w - 0.05) * cm, y(top), s)
        else:
            c.drawString((x + 0.05) * cm, y(top), s)

    def cabecalho(pag: int) -> float:
        texto(x0, 0.9, f"{TITULO.upper()} — NÃO É DOCUMENTO FISCAL", bold=True, size=10)
        texto(x0, 1.45, f"{meta.get('empresa', '')} · ambiente {meta.get('ambiente', '')} · gerado em "
                        f"{meta.get('gerado_em', '')}", size=7)
        texto(x0, 1.9, AVISO, size=6.5)
        texto(x0, 2.3, f"As {paginas_danfse} página(s) seguintes a este resumo são os DANFSe gerados pela plataforma a "
                        "partir do XML oficial, um por nota, na ordem abaixo.", size=6.5)
        texto(x0, 28.9, f"{TITULO} · página {pag} de {total_paginas}", size=6.5)
        top = topo_tab
        c.setFillColor(cinza)
        c.rect(x0 * cm, y(top + 0.12), 20.4 * cm, linha_h * cm, stroke=0, fill=1)
        x = x0
        for nome, w, al in cols:
            texto(x, top, nome, bold=True, w=w, align=al)
            x += w
        return top + linha_h

    pag = 1
    top = cabecalho(pag)
    usados = 0
    for r in linhas:
        if usados == por_pagina:
            c.showPage()
            pag += 1
            top, usados = cabecalho(pag), 0
        comp = r.get("competencia")
        vals = [str(r["seq"]), r.get("numero") or DASH, comp.strftime("%m/%Y") if comp else DASH,
                r.get("prestador") or DASH, r.get("tomador") or DASH, r.get("situacao") or DASH,
                brl(r.get("bruto")), brl(r.get("total_retencoes")), brl(r.get("liquido"))]
        x = x0
        for (_, w, al), v in zip(cols, vals):
            texto(x, top, v, w=w, align=al)
            x += w
        top += linha_h
        usados += 1
    if usados + 3 > por_pagina:
        c.showPage()
        pag += 1
        top = cabecalho(pag)
    top += 0.2
    c.setStrokeColor(preto)
    c.setLineWidth(0.5)
    c.line(x0 * cm, y(top - 0.32), (x0 + 20.4) * cm, y(top - 0.32))
    largura_rot = sum(w for _, w, _ in cols[:6])
    texto(x0, top, f"Totais das notas autorizadas com XML ({n_total} de {len(linhas)})", bold=True, w=largura_rot)
    x = x0 + largura_rot
    for k, (_, w, al) in zip(("bruto", "total_retencoes", "liquido"), cols[6:]):
        texto(x, top, brl(soma[k]), bold=True, w=w, align=al)
        x += w
    texto(x0, top + 0.5, "Canceladas, substituídas, de situação desconhecida ou sem XML aparecem na lista, mas ficam "
                         "fora dos totais. Retenções = vTotalRet e líquido = vLiq do XML; sem o campo: “—”.", size=6.5)
    c.showPage()
    return pag
