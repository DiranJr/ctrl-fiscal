"""DANFSe gerado PELA PLATAFORMA a partir do XML oficial armazenado (NT SE/CGNFS-e nº 008 v1.02, 14/07/2026).

Não é um arquivo baixado do governo: a API nacional de DANFSe foi suspensa em 03/08/2026 (NT 008 v1.02, item 1) e a
geração passou a ser responsabilidade dos sistemas emissores. Rascunhos nunca geram DANFSe.
"""
from __future__ import annotations

import io
from typing import Callable

from reportlab.pdfgen.canvas import Canvas

from . import layout
from .campos import Danfse, XmlNaoNfse, extrair
from .fontes import FontSet, resolve as resolve_fontes
from .layout import render

NT_VERSAO = "NT SE/CGNFS-e 008 v1.02 (14/07/2026)"
MARCAS = ("CANCELADA", "SUBSTITUÍDA")


def gerar(xml: bytes, marca: str | None = None, fontes: FontSet | None = None) -> bytes:
    if marca is not None and marca not in MARCAS:
        raise ValueError(f"marca d'água inválida: {marca!r}")
    d = extrair(xml)
    return render(d, marca, title=f"DANFSe {d.chave}", subject=f"NFS-e {d.numero} - {NT_VERSAO}", fontes=fontes)


def reunir(itens: list[tuple[Danfse, str | None]], capa: Callable[[Canvas], object] | None = None,
           fontes: FontSet | None = None) -> bytes:
    """Um PDF com as páginas dos DANFSe (as mesmas do PDF individual de cada nota, na ordem dada), precedidas pelas
    páginas desenhadas por `capa` (resumo identificado como do CTRL Fiscal), se houver."""
    for _, marca in itens:
        if marca is not None and marca not in MARCAS:
            raise ValueError(f"marca d'água inválida: {marca!r}")
    buf = io.BytesIO()
    c = layout.novo_canvas(buf, fontes or resolve_fontes(), title=f"NFS-e reunidas ({len(itens)} DANFSe)",
                           subject=f"{len(itens)} NFS-e - {NT_VERSAO}")
    if capa is not None:
        capa(c)
    for d, marca in itens:
        layout.pagina(c, d, marca)
    c.save()
    return buf.getvalue()


__all__ = ["Danfse", "FontSet", "MARCAS", "NT_VERSAO", "XmlNaoNfse", "extrair", "gerar", "resolve_fontes", "reunir"]
