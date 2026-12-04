"""Cobertura e lacunas das consultas CBS, INFERIDAS da regra publicada do recorte incremental (nunca "apuração completa").

O servidor da RFB guarda o cursor: cada solicitação concluída devolve o que foi registrado desde a atualização da
última solicitação concluída, LIMITADO aos últimos 8 dias (00:00 do 7º dia anterior, horário de Brasília); sem
consulta concluída em 3 meses, desde o dia 1º do mês corrente. O cliente não vê o cursor, então:
- solicitação CONCLUIDA => trecho coberto [início estimado, momento do POST];
- intervalo maior que a janela => LACUNA "mais de 8 dias sem consulta concluída";
- POST INCERTA (pode ter criado tíquete) => o cursor pode ter andado: LACUNA possível no trecho dela;
- EXPIRADA (tíquete/arquivo não obtido em 48 h) => o cursor andou sem os dados chegarem: LACUNA;
- AGUARDANDO/BAIXANDO => trecho "aguardando carga" (o cursor anda quando o órgão concluir);
- NAO_ENVIADA e ERRO (recusa do órgão) não movem o cursor.
Datas são estimativas pela regra publicada: a tela mostra "inferido" e o motivo de cada lacuna.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...models import ApuracaoCbsRegistro, ApuracaoSolicitacao
from .comum import APIS_CBS, HISTORICO_MESES, JANELA_INCREMENTAL_DIAS, SP

MOTIVOS = {
    "JANELA_8_DIAS": "Mais de 8 dias sem consulta concluída: o órgão só devolve os últimos 8 dias.",
    "HISTORICO_3_MESES": "Mais de 3 meses sem consulta concluída: o órgão recomeça no dia 1º do mês.",
    "PEDIDO_INCERTO": "Pedido sem resposta (pode ter criado tíquete): o cursor do órgão pode ter andado.",
    "ARQUIVO_NAO_OBTIDO": "Tíquete ou arquivo expirou (48 h) sem os dados chegarem: o cursor do órgão andou.",
}


def _inicio(cursor: datetime | None, pedido: datetime) -> tuple[datetime, str | None]:
    """Início estimado do recorte de um pedido feito em `pedido`, dado o cursor estimado."""
    local = pedido.astimezone(SP)
    mes = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if cursor is None:
        return mes, None
    if cursor < pedido - timedelta(days=31 * HISTORICO_MESES):
        return mes, "HISTORICO_3_MESES"
    limite = (local - timedelta(days=JANELA_INCREMENTAL_DIAS - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if cursor < limite:
        return limite, "JANELA_8_DIAS"
    return cursor, None


def cobertura_api(sols: list[ApuracaoSolicitacao], now: datetime) -> dict:
    cursor: datetime | None = None
    cobertos, lacunas, pendentes = [], [], []
    ultima_ok = None
    for sol in sorted([x for x in sols if x.solicitado_em is not None], key=lambda x: x.solicitado_em):
        if sol.status in ("NAO_ENVIADA", "ERRO", "AGENDADA"):
            continue
        ini, motivo = _inicio(cursor, sol.solicitado_em)
        if motivo and cursor is not None:
            lacunas.append({"de": cursor, "ate": ini, "motivo": motivo, "texto": MOTIVOS[motivo], "inferido": True})
        trecho = {"de": ini, "ate": sol.solicitado_em, "solicitacao_id": sol.id, "inferido": True}
        if sol.status == "CONCLUIDA":
            cobertos.append(trecho)
            ultima_ok = sol.finished_at or sol.solicitado_em
        elif sol.status in ("AGUARDANDO", "BAIXANDO"):
            pendentes.append(trecho)
        elif sol.status == "INCERTA":
            lacunas.append({**trecho, "motivo": "PEDIDO_INCERTO", "texto": MOTIVOS["PEDIDO_INCERTO"]})
        elif sol.status == "EXPIRADA":
            lacunas.append({**trecho, "motivo": "ARQUIVO_NAO_OBTIDO", "texto": MOTIVOS["ARQUIVO_NAO_OBTIDO"]})
        cursor = sol.solicitado_em
    # Sem consulta recente: o próximo pedido já não alcançaria o trecho desde o cursor.
    if cursor is not None:
        prox_ini, motivo = _inicio(cursor, now)
        if motivo:
            lacunas.append({"de": cursor, "ate": prox_ini, "motivo": motivo, "texto": MOTIVOS[motivo],
                            "inferido": True, "previsao": True})
    desde = cobertos[0]["de"] if cobertos else None
    ate = cobertos[-1]["ate"] if cobertos else None
    return {"desde": desde, "ate": ate, "ultima_sincronizacao": ultima_ok, "cobertos": cobertos,
            "lacunas": lacunas, "aguardando_carga": pendentes}


def cobertura(s: Session, company_id: str, ambiente: str, now: datetime, modulo: dict | None = None) -> dict:
    """Situação de cada API CBS: NAO_HABILITADA | NAO_CONSULTADA | AGUARDANDO | COM_LACUNA | SEM_REGISTROS |
    COM_REGISTROS. `modulo` = situação do módulo no core (None = indisponível)."""
    out = {}
    for api in APIS_CBS:
        sols = list(s.scalars(select(ApuracaoSolicitacao).where(
            ApuracaoSolicitacao.company_id == company_id, ApuracaoSolicitacao.ambiente == ambiente,
            ApuracaoSolicitacao.api == api)))
        c = cobertura_api(sols, now)
        tem_registros = s.scalar(select(ApuracaoCbsRegistro.id).where(
            ApuracaoCbsRegistro.company_id == company_id, ApuracaoCbsRegistro.ambiente == ambiente,
            ApuracaoCbsRegistro.api == api).limit(1)) is not None
        if modulo is not None and not modulo.get("habilitado") and not sols:
            estado = "NAO_HABILITADA"
        elif not c["cobertos"] and not c["aguardando_carga"] and not c["lacunas"]:
            estado = "NAO_CONSULTADA"
        elif c["lacunas"]:
            estado = "COM_LACUNA"
        elif c["aguardando_carga"] and not c["cobertos"]:
            estado = "AGUARDANDO"
        else:
            estado = "COM_REGISTROS" if tem_registros else "SEM_REGISTROS"
        ultimo = max(sols, key=lambda x: x.created_at, default=None)
        out[api] = {**c, "estado": estado, "carga_parcial": estado != "COM_REGISTROS" and estado != "SEM_REGISTROS"
                    or bool(c["aguardando_carga"]),
                    "ultima_solicitacao": None if ultimo is None else {
                        "id": ultimo.id, "status": ultimo.status, "codigo": ultimo.codigo,
                        "mensagem": ultimo.mensagem, "created_at": ultimo.created_at}}
    return {"ambiente": ambiente, "apis": out, "inferido": True,
            "aviso": "Cobertura estimada pela regra publicada do recorte incremental (8 dias / 3 meses). Não é "
                     "apuração completa: registros de outros documentos, períodos não carregados e lacunas ficam "
                     "fora."}
