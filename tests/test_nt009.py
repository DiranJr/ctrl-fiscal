"""NT SE/CGNFS-e 009 (releases 1 e 2): duas estruturas da DPS com o mesmo versao="1.01", escolhidas por ambiente e
implantação oficial (nunca pela dCompet nem pelo atributo versao); fila e reconciliação atravessando a troca; leitura
dos dois formatos (importação, DANFSe, resumo, planilha, conferência RTC e referência); chave da NFS-e do release 3.

Contratos usados (docs/oficial/nt009-20261203/manifesto.json): XSD produção 20260209 (estrutura antiga em produção),
XSD produção restrita 20260727 (antiga) e 20261124 (NT 009), Anexo I 20261124 e Anexo VII (cIndOp) v1.03.00.
Somente dados FICTÍCIOS; Sefin/ADN simulados por httpx.MockTransport; nenhuma rede, nenhum documento real."""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from lxml import etree
from pypdf import PdfReader

from conftest import SP, cnpj
from test_download_conteudo import XLSX, _arquivo, _gerar, _planilha
from test_emissao_producao import _confirmacao, _perfil, _producao, _rascunho
from test_official_integration import (  # noqa: F401 - fixtures reaproveitadas
    APPROX, MUN, NS, FakeGov, batch_items, gov, official_draft, ostack, real, schedule_now,
)
from test_rascunho_referencia import doc_por_numero, importar

ROOT = Path(__file__).resolve().parents[1]
OFICIAL = ROOT / "docs" / "oficial" / "nt009-20261203"
XSD = ROOT / "services" / "nfse-api" / "nfse_api" / "xsd"
F = "/api/fiscal/v1/companies"
AGORA = datetime(2026, 10, 9, 10, 0, tzinfo=SP)
IBS = {"operation_indicator": "100301", "cst": "000", "class_code": "000001", "personal_use": "0"}
DEST = {"document_type": "CPF", "document": "52998224725", "name": "Destinatario Teste",
        "address": {"municipality_code": MUN, "postal_code": "68500000", "street": "Rua B", "number": "20",
                    "district": "Centro"}}
IMOVEL = {"municipality_code": MUN, "address": {"postal_code": "68500000", "street": "Rua C", "number": "30",
                                                "district": "Centro"}}
# Chave do release 3 (NT 009 v1.02, item 2.17): Mun(7) Amb(1) TpInsc(1) Inscr(14) nNFSe(13) AnoMes(4) Série(5)
# Aleatório alfanumérico(4) DV(1). Valores fictícios.
CHAVE_R3 = "1505536" + "1" + "2" + "12ABC34500019" + "5" + "0000000000041" + "2612" + "00001" + "A7Z2" + "3"


def _lt(codigo: str):  # noqa: ANN202
    from nfse_api.leiaute import LEIAUTES

    return LEIAUTES[codigo]


def _snap(prest: str | None = None, *, ibs: dict | None = None, **over) -> dict:
    snap = {
        "company": {"cnpj": prest or cnpj("123456780001"), "municipality_code": MUN, "timezone": "America/Sao_Paulo",
                    "fiscal_profile": {"simples_option": "1", "special_regime": "0", "municipal_registration": "123456"}},
        "customer": {"document": cnpj("445556660001"), "name": "Tomador Teste", "municipality_code": MUN,
                     "postal_code": "68500000", "address": {"street": "Rua A", "number": "10", "district": "Centro"}},
        "competence": "2026-10", "service_date": "2026-10-09", "amount": "1000.00", "deductions": "0.00",
        "service": {"national_code": "071601", "municipal_code": "001", "description": "Servico de teste NT 009",
                    "location_code": MUN, "nbs_code": "101032000"},
        "tax_settings": {"issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED", "iss_rate": "2.00",
                         "approx_tax": APPROX, **({"ibs_cbs": ibs} if ibs else {})},
    }
    for k, v in over.items():
        if k == "tax":
            snap["tax_settings"].update(v)
        else:
            snap[k] = v
    return snap


def _montar(codigo: str, snap: dict, environment: str = "restricted", numero: int = 1):  # noqa: ANN202
    from nfse_api import dps

    return dps.montar(snap, environment=environment, serie="1", numero=numero, agora=AGORA, leiaute=_lt(codigo))


def _valida(xml: bytes, environment: str, codigo: str) -> bool:
    from nfse_api import dps

    try:
        dps.validar_xsd(xml, environment, _lt(codigo))
        return True
    except dps.DpsInvalidaXsd:
        return False


def _f(xml: bytes, caminho: str) -> str | None:
    inf = etree.fromstring(xml).find(f"{NS}infDPS")
    return inf.findtext("/".join(f"{NS}{p}" for p in caminho.split("/")))


def _tem(xml: bytes, caminho: str) -> bool:
    inf = etree.fromstring(xml).find(f"{NS}infDPS")
    return inf.find("/".join(f"{NS}{p}" for p in caminho.split("/"))) is not None


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# ---------------------------------------------------------------- contratos registrados (fonte, data, hash)
def test_contratos_oficiais_registrados_com_hash():
    m = json.loads((OFICIAL / "manifesto.json").read_text(encoding="utf-8"))
    assert m["obtido_em"] == "2026-12-03"
    arquivos = {Path(a["arquivo"]).name: a for a in m["arquivos"]}
    for a in m["arquivos"] + m["paginas"]:
        assert a["url"].startswith("https://www.gov.br/nfse/") and _sha(OFICIAL / a["arquivo"]) == a["sha256"], a
    na_pasta = {p.relative_to(OFICIAL).as_posix() for p in OFICIAL.rglob("*") if p.is_file()}
    extraidos = {"manifesto.json", "regras-dps-anexo-i-20261124.json"}  # derivados, com fonte_sha256 próprio
    assert na_pasta - extraidos == {a["arquivo"] for a in m["arquivos"] + m["paginas"]}  # nada sem fonte e hash
    # XSDs usados na validação local = os do pacote oficial 20261124, byte a byte.
    pacote = arquivos["esquemas-xsd-producao-restrita-20261124.zip"]["xsd_sha256"]
    assert set(pacote) == {p.name for p in (XSD / "prodrest-v1.01-20261124").glob("*.xsd")}
    for nome, h in pacote.items():
        assert _sha(XSD / "prodrest-v1.01-20261124" / nome) == h, nome
    somas = dict(reversed(linha.split(" *", 1)) for linha in (XSD / "SHA256SUMS.txt").read_text().splitlines() if " *" in linha)
    for p in sorted(XSD.glob("*/*.xsd")):
        assert somas[f"{p.parent.name}/{p.name}"] == _sha(p), p  # nenhum XSD oficial alterado
    # Tabelas derivadas apontam para o arquivo oficial de origem.
    cindop = json.loads((ROOT / "services/shared/ctrl_common/dominios/cindop_nt009.json").read_text(encoding="utf-8"))
    assert cindop["sha256"] == _sha(OFICIAL / "arquivos" / cindop["fonte"])
    regras = json.loads((ROOT / "services/shared/ctrl_common/dominios/regras_anexo_i_nt009.json")
                        .read_text(encoding="utf-8"))
    assert regras["fonte_sha256"] == arquivos[regras["fonte"]]["sha256"]
    # Release 3 sem XSD publicado: registrado como tal, não implementado.
    assert any("Release 3" in o and "sem XSD" in o for o in m["observacoes"])


# ---------------------------------------------------------------- seleção do leiaute
def test_selecao_do_leiaute_por_ambiente_e_instante_de_implantacao():
    from ctrl_common.config import ConfigError
    from nfse_api.leiaute import ANTIGO, NT009, SelecaoLeiaute, ler_instante

    dia = datetime(2026, 12, 7, 12, 0, tzinfo=SP)
    padrao = SelecaoLeiaute()
    padrao.validate()
    assert padrao.para("restricted", dia).codigo == NT009  # produção restrita já opera os releases 1 e 2
    assert padrao.para("production", datetime(2027, 6, 1, tzinfo=SP)).codigo == ANTIGO  # nunca muda sozinha
    virada = ler_instante("2026-12-07T00:00:00-03:00")
    s = SelecaoLeiaute(production_nt009_desde=virada)
    s.validate()
    assert s.para("production", virada - timedelta(seconds=1)).codigo == ANTIGO
    assert s.para("production", virada).codigo == NT009
    assert s.descrever(virada)["production"] == NT009 and s.descrever(virada)["production_configured"] == ANTIGO
    assert SelecaoLeiaute(production=NT009).para("production", datetime(2026, 1, 1, tzinfo=SP)).codigo == NT009
    assert SelecaoLeiaute(restricted=ANTIGO).para("restricted", dia).codigo == ANTIGO
    for ruim in (SelecaoLeiaute(production="NT010"), SelecaoLeiaute(restricted="nt9"),
                 SelecaoLeiaute(production_nt009_desde=datetime(2026, 12, 7)),  # sem fuso
                 SelecaoLeiaute(production=NT009, production_nt009_desde=virada)):
        with pytest.raises(ConfigError):
            ruim.validate()
    with pytest.raises(ConfigError):
        ler_instante("07/12/2026")
    assert ler_instante("") is None and ler_instante(None) is None
    with pytest.raises(ValueError):
        padrao.para("mock", dia)


def test_leiaute_nao_depende_da_dcompet_nem_do_atributo_versao():
    """Mesma DPS (mesma dCompet, mesmo versao=1.01): a estrutura muda só pelo leiaute escolhido."""
    a, n = _montar("ANTIGO", _snap()), _montar("NT009", _snap())
    for m in (a, n):
        assert etree.fromstring(m.xml).get("versao") == "1.01" and _f(m.xml, "dCompet") == "2026-10-09"
    assert a.leiaute == "ANTIGO" and n.leiaute == "NT009"
    assert a.dps_id == n.dps_id  # TSIdDPS não muda com a NT 009
    assert a.xml != n.xml


# ---------------------------------------------------------------- DPS antiga e nova contra os XSDs
CASOS = {
    "sem_ibscbs": {},
    "com_ibscbs": {"ibs": IBS},
    "deducao": {"ibs": IBS, "deductions": "100.00"},
    "retencao_iss": {"tax": {"iss_retention": "RETAINED_BY_TOMADOR"}},
    "destinatario": {"ibs": {**IBS, "recipient": DEST}},
    "imovel": {"ibs": {**IBS, "operation_indicator": "020101", "real_estate": IMOVEL}},
}


@pytest.mark.parametrize("caso", sorted(CASOS))
def test_dps_antiga_e_nova_validam_cada_uma_no_seu_xsd(caso):
    over = CASOS[caso]
    snap = _snap(**over)
    for env in ("restricted", "production"):
        a = _montar("ANTIGO", snap, env)
        n = _montar("NT009", snap, env)
        assert _valida(a.xml, env, "ANTIGO") and _valida(n.xml, env, "NT009")
        # Estruturas incompatíveis entre si (comprovado no XSD): a nova recusada no XSD antigo e vice-versa.
        assert not _valida(n.xml, env, "ANTIGO"), caso
        assert not _valida(a.xml, env, "NT009"), caso
    a, n = _montar("ANTIGO", snap), _montar("NT009", snap)
    # NT 009: finNFSe e indDest em infDPS; xDescServ no fim de cServ.
    assert _f(n.xml, "finNFSe") == "0" and _f(n.xml, "indDest") in ("0", "1")
    assert not _tem(a.xml, "finNFSe") and not _tem(a.xml, "indDest")
    cserv = etree.fromstring(n.xml).find(f"{NS}infDPS/{NS}serv/{NS}cServ")
    assert etree.QName(cserv[-1]).localname == "xDescServ"
    cserv_a = [etree.QName(e).localname for e in etree.fromstring(a.xml).find(f"{NS}infDPS/{NS}serv/{NS}cServ")]
    assert cserv_a.index("xDescServ") < cserv_a.index("cNBS")
    if "ibs" in over:
        assert _f(n.xml, "IBSCBS/valores/trib/CST") == "000" and _f(n.xml, "IBSCBS/valores/trib/cClassTrib") == "000001"
        assert not _tem(n.xml, "IBSCBS/valores/trib/gIBSCBS")  # sem cCredPres/gTribRegular/gDif: grupo omitido
        assert _f(a.xml, "IBSCBS/valores/trib/gIBSCBS/CST") == "000" and _f(a.xml, "IBSCBS/finNFSe") == "0"
        assert not _tem(n.xml, "IBSCBS/finNFSe") and not _tem(n.xml, "IBSCBS/indDest")
    else:
        assert not _tem(n.xml, "IBSCBS") and _f(n.xml, "indDest") == "0"  # indicador mesmo sem IBS/CBS
    if caso == "deducao":
        assert _f(n.xml, "valores/vAjusteBC/vAjusteBCISSQN") == "100.00" and not _tem(n.xml, "valores/vDedRed")
        assert _f(a.xml, "valores/vDedRed/vDR") == "100.00" and not _tem(a.xml, "valores/vAjusteBC")
    if caso == "retencao_iss":
        assert _f(n.xml, "valores/trib/tribMun/tpRetISSQN") == "2" == _f(a.xml, "valores/trib/tribMun/tpRetISSQN")
    if caso == "destinatario":
        assert _f(n.xml, "indDest") == "1" and _f(n.xml, "dest/CPF") == "52998224725"
        assert _f(a.xml, "IBSCBS/indDest") == "1" and _f(a.xml, "IBSCBS/dest/CPF") == "52998224725"
        assert not _tem(n.xml, "IBSCBS/dest")
    if caso == "imovel":
        assert _f(n.xml, "IBSCBS/imovel/cMun") == MUN and _tem(n.xml, "IBSCBS/imovel/gUnidImob/end")
        assert not _tem(a.xml, "IBSCBS/imovel/cMun") and _tem(a.xml, "IBSCBS/imovel/end")


def test_imovel_sem_municipio_so_bloqueia_na_nt009_e_nunca_e_deduzido():
    from nfse_api import dps

    snap = _snap(ibs={**IBS, "operation_indicator": "020101", "real_estate": {"address": IMOVEL["address"]}})
    assert _valida(_montar("ANTIGO", snap).xml, "restricted", "ANTIGO")
    with pytest.raises(dps.DpsIncompleta) as e:
        _montar("NT009", snap)
    assert {f["campo"] for f in e.value.faltas} == {"tax_settings.ibs_cbs.real_estate.municipality_code"}


def test_cindop_conforme_a_tabela_do_leiaute_em_uso():
    from ctrl_common import dominios
    from nfse_api import dps
    from nfse_api.leiaute import CINDOP_ANTIGO, CINDOP_NT009

    so_antigo, so_nova = sorted(CINDOP_ANTIGO - CINDOP_NT009), sorted(CINDOP_NT009 - CINDOP_ANTIGO)
    assert so_antigo and so_nova and "100301" in CINDOP_ANTIGO & CINDOP_NT009
    assert {"020202", "020401"} <= set(dominios.CINDOP_IMOVEL_NT009) - set(dominios.CINDOP_IMOVEL_ANTIGO)
    for codigo, aceita, recusa in ((so_antigo[0], "ANTIGO", "NT009"), (so_nova[0], "NT009", "ANTIGO")):
        snap = _snap(ibs={**IBS, "operation_indicator": codigo})
        assert _montar(aceita, snap).leiaute == aceita
        with pytest.raises(dps.DpsIncompleta) as e:
            _montar(recusa, snap)
        assert [f["codigo"] for f in e.value.faltas] == ["E0901"]
        # Fiscal-api não sabe a hora da virada: aceita o código de qualquer tabela e avisa a origem.
        assert dominios.cindop_valido(codigo) and dominios.cindop_leiautes(codigo) == (aceita,)
    assert not dominios.cindop_valido("999999")


# ---------------------------------------------------------------- fila atravessando a implantação
def _agendar_em(ostack, real, drafts, quando: datetime):  # noqa: ANN001, ANN202
    body = {"drafts": [{"id": d["id"], "expected_version": d["version"]} for d in drafts],
            "scheduled_at": quando.isoformat(), "timezone": "America/Sao_Paulo",
            "production_confirmation": _confirmacao(real, drafts)}
    r = ostack.fiscal.post(f"{F}/{real['id']}/batches", headers={**real["h"], "Idempotency-Key": uuid.uuid4().hex},
                           json=body)
    assert r.status_code == 202, r.text
    return r.json()


def _sefin_posts(gov) -> list:  # noqa: ANN001
    return [c for c in gov.posts() if c[3] == "/SefinNacional/nfse"]


def _tentativas(ostack, dps_id: str) -> list:  # noqa: ANN001
    from sqlalchemy import select

    from nfse_api.models import Submission, SubmissionAttempt

    with ostack.nfse_sessions() as s:
        sub = s.scalar(select(Submission).where(Submission.dps_id == dps_id))
        ts = list(s.scalars(select(SubmissionAttempt).where(SubmissionAttempt.submission_id == sub.id)
                            .order_by(SubmissionAttempt.attempt)))
        s.expunge_all()
        return [sub, *ts]


def test_agendamento_atravessa_a_implantacao_em_producao_com_competencia_anterior(ostack, real, gov):
    """Rascunhos e agendamentos criados ANTES da virada; o envio usa a estrutura vigente NO INSTANTE do envio. A DPS
    de competência anterior (dCompet 2026-10) enviada depois da virada sai na estrutura nova."""
    from nfse_api.leiaute import SelecaoLeiaute

    _producao(ostack, real)
    perfil = _perfil(ostack, real)
    virada = ostack.clock.now() + timedelta(hours=2)
    ostack.nfse_settings.leiaute = SelecaoLeiaute(production_nt009_desde=virada)
    antes, depois = _rascunho(ostack, real, perfil), _rascunho(ostack, real, perfil, amount="900.00")
    b1 = _agendar_em(ostack, real, [antes], ostack.clock.now() + timedelta(minutes=1))
    b2 = _agendar_em(ostack, real, [depois], virada + timedelta(minutes=30))  # agendado antes, vence depois
    w = ostack.worker()
    ostack.clock.advance(minutes=2)
    w.run_emissions()
    assert len(_sefin_posts(gov)) == 1
    ostack.clock.advance(hours=3)
    w.run_emissions()
    assert len(_sefin_posts(gov)) == 2
    velha, nova = gov.posted_dps
    assert _f(velha, "dCompet") == _f(nova, "dCompet") == "2026-10-01" and _f(nova, "tpAmb") == "1"
    assert _valida(velha, "production", "ANTIGO") and not _valida(velha, "production", "NT009")
    assert _valida(nova, "production", "NT009") and not _valida(nova, "production", "ANTIGO")
    for b in (b1, b2):
        it = batch_items(ostack, real, b["batch_id"])[0]
        assert it["status"] == "AUTHORIZED", it
    i1, i2 = (batch_items(ostack, real, b["batch_id"])[0] for b in (b1, b2))
    assert [t.leiaute for t in _tentativas(ostack, i1["dps_id"])[1:]] == ["ANTIGO"]
    assert [t.leiaute for t in _tentativas(ostack, i2["dps_id"])[1:]] == ["NT009"]


def test_resultado_incerto_nao_e_remontado_nem_reenviado_depois_da_troca(ostack, real, gov):
    """Envio com resultado incerto na estrutura antiga; a estrutura em uso muda; a DPS NÃO é remontada nem reenviada:
    só consulta. Identificador, XML assinado e histórico das tentativas preservados; aceite tardio vira AUTHORIZED."""
    from nfse_api.leiaute import ANTIGO, NT009, SelecaoLeiaute

    ostack.nfse_settings.leiaute = SelecaoLeiaute(restricted=ANTIGO)
    gov.sefin_plan = ["500_sem_aceite"]
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AWAITING_CONFIRMATION", item
    enviado = gov.posted_dps[0]
    ostack.nfse_settings.leiaute = SelecaoLeiaute(restricted=NT009)  # o órgão implantou a NT 009
    for _ in range(3):
        ostack.clock.advance(minutes=15)
        w.run_emissions()
    assert len(_sefin_posts(gov)) == 1  # nenhum reenvio
    consultas = [c for c in gov.calls if c[1] == "GET" and c[3] == f"/SefinNacional/dps/{item['dps_id']}"]
    assert len(consultas) >= 2  # a reconciliação continua por consulta
    sub, *tentativas = _tentativas(ostack, item["dps_id"])
    assert sub.state == "UNCERTAIN" and sub.last_error_code == "LEIAUTE_MUDOU_ENVIO_INCERTO"
    assert sub.transmissions == 1 and sub.dps_id == item["dps_id"]
    assert len(tentativas) == 1 and tentativas[0].leiaute == ANTIGO and tentativas[0].outcome == "UNCERTAIN"
    assert gzip.decompress(tentativas[0].xml_gz) == enviado  # XML assinado preservado como saiu
    assert tentativas[0].xml_sha256 == hashlib.sha256(enviado).hexdigest()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AWAITING_CONFIRMATION", item
    # A Sefin processou o envio antigo (aceite tardio): a consulta encontra e vincula, sem novo POST.
    gov.embed_posted_dps = True
    gov._post_nfse(httpx.Request("POST", "https://sefin.producaorestrita.nfse.gov.br/SefinNacional/nfse",
                                 json={"dpsXmlGZipB64": base64.b64encode(gzip.compress(enviado)).decode()}))
    gov.posted_dps.pop()
    ostack.clock.advance(minutes=15)
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AUTHORIZED" and len(_sefin_posts(gov)) == 1, item
    assert len(_tentativas(ostack, item["dps_id"])) == 2  # histórico intacto (1 tentativa)


def test_mesmo_leiaute_reenvia_com_o_mesmo_id_so_depois_da_consulta_confirmar_ausencia(ostack, real, gov):
    gov.sefin_plan = ["500_sem_aceite"]
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    ostack.clock.advance(minutes=15)
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    assert item["status"] == "AUTHORIZED", item
    p1, p2 = gov.posted_dps
    ids = {etree.fromstring(x).find(f"{NS}infDPS").get("Id") for x in (p1, p2)}
    assert ids == {item["dps_id"]}
    get_dps = [i for i, c in enumerate(gov.calls) if c[1] == "GET" and c[3].startswith("/SefinNacional/dps/")]
    posts = [i for i, c in enumerate(gov.calls) if c[1] == "POST" and c[3] == "/SefinNacional/nfse"]
    assert get_dps and get_dps[0] < posts[1]  # consulta antes do reenvio
    _, t1, t2 = _tentativas(ostack, item["dps_id"])
    assert (t1.leiaute, t1.outcome, t2.leiaute, t2.outcome) == ("NT009", "UNCERTAIN", "NT009", "AUTHORIZED")


def test_recusa_de_esquema_e1235_orienta_sobre_o_leiaute_e_nao_reenvia(ostack, real, gov):
    gov.sefin_plan = ["400_schema"]
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    codigos = [e["code"] for e in item["result"]["errors"]]
    assert item["status"] == "REJECTED" and codigos[:2] == ["E1235", "LOCAL_LEIAUTE"], item
    assert "NT009" in item["result"]["errors"][1]["message"]
    ostack.clock.advance(hours=2)
    w.run_emissions()
    assert len(_sefin_posts(gov)) == 1


# ---------------------------------------------------------------- leitura dos dois formatos
def _nfse(codigo: str, prest: str, numero: int, **over) -> tuple[str, bytes]:
    """NFS-e simulada com a DPS montada na estrutura pedida embutida (valores da nota calculados pelo FakeGov)."""
    m = _montar(codigo, _snap(prest, **over), numero=numero)
    g = FakeGov()
    g.embed_posted_dps = True
    g._post_nfse(httpx.Request("POST", "https://sefin.producaorestrita.nfse.gov.br/SefinNacional/nfse",
                               json={"dpsXmlGZipB64": base64.b64encode(gzip.compress(m.xml)).decode()}))
    return g.accepted[m.dps_id]


COMPLETA = {"ibs": {**IBS, "recipient": DEST}, "deductions": "100.00"}


@pytest.mark.parametrize("codigo,numero", [("ANTIGO", 41), ("NT009", 42)])
def test_leitores_dos_dois_formatos_preservam_valores_sem_transformar_ausente_em_zero(codigo, numero):
    from ctrl_fiscal import nfse_xml as nx
    from ctrl_fiscal.danfse import campos
    from ctrl_fiscal.domain import resumo_nfse
    from ctrl_fiscal.domain.referencia import ler_referencia

    prest = cnpj("123456780001")
    _, xml = _nfse(codigo, prest, numero, **COMPLETA)
    p = nx.parse_nfse(etree.fromstring(xml))
    assert p.dps_layout == codigo and p.amount == Decimal("1000.00") and p.deductions == Decimal("100.00")
    assert p.ibs_cbs["cst"] == "000" and p.ibs_cbs["class_code"] == "000001"
    assert p.ibs_cbs["operation_indicator"] == "100301" and p.ibs_cbs["recipient"]["document"] == "52998224725"
    d = campos.extrair(xml)
    assert d.issqn["deducoes"] == "R$ 100,00" and d.issqn["bc"] == "R$ 900,00"
    assert d.ibscbs["cst"].startswith("000") and d.destinatario is not None
    v = resumo_nfse.valores_do_xml(xml)
    assert v["deducoes"] == Decimal("100.00") and v["base_iss"] == Decimal("900.00") and v["bruto"] == Decimal("1000.00")
    assert v["ibscbs_base"] is None and v["ibs"] is None and v["cbs"] is None  # NFS-e sem IBSCBS calculado: ausente
    ref = ler_referencia(xml, prest, "2026-11")
    assert ref["dados"]["deductions"] == "100.00", ref
    assert ref["dados"]["tax_settings"]["ibs_cbs"]["cst"] == "000", ref
    # Sem dedução: ausente nos dois formatos (não vira zero).
    _, sem = _nfse(codigo, prest, numero + 10, ibs=IBS)
    assert nx.parse_nfse(etree.fromstring(sem)).deductions is None
    assert resumo_nfse.valores_do_xml(sem)["deducoes"] is None


def _pdf_texto(pdf: bytes) -> str:
    return "".join(pg.extract_text() for pg in PdfReader(io.BytesIO(pdf)).pages)


def test_importacao_pdf_planilha_e_rtc_dos_dois_formatos(stack, world):
    docs = {}
    for codigo, numero in (("ANTIGO", 51), ("NT009", 52)):
        _, xml = _nfse(codigo, world["a_cnpj"], numero, **COMPLETA)
        original = xml
        importar(stack, world, xml, f"n{numero}.xml")
        docs[codigo] = doc_por_numero(stack, world, str(numero))
        x = stack.fiscal.get(f"{F}/{world['a']}/documents/{docs[codigo]['id']}/xml", headers=world["ha"])
        assert x.status_code == 200 and x.content == original  # XML histórico nunca reescrito
    for codigo, doc in docs.items():
        assert Decimal(doc["amount"]) == Decimal("1000.00"), (codigo, doc)
        pdf = stack.fiscal.get(f"{F}/{world['a']}/documents/{doc['id']}/danfse", headers=world["ha"])
        assert pdf.status_code == 200, pdf.text
        texto = _pdf_texto(pdf.content)
        assert "R$ 100,00" in texto and "R$ 900,00" in texto and "000 / 000001" in texto, codigo
        r = stack.fiscal.get(f"{F}/{world['a']}/rtc/sources/documents/{doc['id']}", headers=world["ha"],
                             params={"environment": "mock"})
        assert r.status_code == 200, r.text
        c = {f["key"]: f for f in r.json()["fields"]}
        assert (c["cst"]["value"], c["cclasstrib"]["value"], c["cindop"]["value"]) == ("000", "000001", "100301")
        esperado = "IBSCBS/valores/trib/CST" if codigo == "NT009" else "IBSCBS/valores/trib/gIBSCBS/CST"
        assert esperado in c["cst"]["origin"]["detail"], c["cst"]
    job = _gerar(stack, world, "XLSX", [docs["ANTIGO"]["id"], docs["NT009"]["id"]])
    assert job["status"] == "SUCCEEDED", job
    _, notas, tot, _ = _planilha(_arquivo(stack, world, job["id"], XLSX))
    assert len(notas) == 2
    for n in notas:
        assert n["Valor bruto do serviço (vServ)"] == 1000 and n["Deduções/reduções"] == 100, n
    assert tot["Deduções/reduções"] == 200


# ---------------------------------------------------------------- chave da NFS-e (release 3) e chave da DPS
def test_chave_nfse_formatos_publicados_e_release3():
    from ctrl_common.chave_nfse import PADRAO_XSD, chave_valida, formato_release3, sem_prefixo

    assert len(CHAVE_R3) == 50
    # O padrão do XSD é exatamente o TSChaveNFSe publicado em 20261124; o de produção 20260209 é caso particular.
    for pacote, esperado in (("prodrest-v1.01-20261124", PADRAO_XSD), ("producao-v1.01-20260209", "[0-9]{50}")):
        tipos = etree.parse(str(XSD / pacote / "tiposSimples_v1.01.xsd"))
        padrao = tipos.find(".//{http://www.w3.org/2001/XMLSchema}simpleType[@name='TSChaveNFSe']//"
                            "{http://www.w3.org/2001/XMLSchema}pattern").get("value")
        assert padrao.replace("(", "").replace(")", "") == esperado
    numerica = "1505536" + "2" + "12345678000195" + "0000000000041" + "000000000000001"
    assert len(numerica) == 50 and chave_valida(numerica) and not formato_release3(numerica)
    alnum_cnpj = "150553" + "12ABC345000195" + "0" * 30  # CNPJ alfanumérico (XSD 20261124)
    assert chave_valida(alnum_cnpj) and not formato_release3(alnum_cnpj)
    assert chave_valida(CHAVE_R3) and formato_release3(CHAVE_R3)
    assert not re.fullmatch(PADRAO_XSD, CHAVE_R3)  # o XSD publicado ainda recusa a do release 3
    for ruim in ("", CHAVE_R3[:-1], CHAVE_R3 + "0", CHAVE_R3.lower(), "NFS" + CHAVE_R3[3:], CHAVE_R3[:-1] + "X"):
        assert not chave_valida(ruim), ruim
    assert sem_prefixo("NFS" + CHAVE_R3) == CHAVE_R3 and sem_prefixo(CHAVE_R3) == CHAVE_R3


def test_chave_release3_aceita_na_api_e_bloqueada_no_evento_sem_transmitir():
    from pydantic import ValidationError

    from ctrl_fiscal.api.schemas import CancellationConfirm
    from nfse_api import eventos

    ok = CancellationConfirm(access_key=CHAVE_R3, environment="restricted", company_cnpj=cnpj("123456780001"),
                             document_number="41")
    assert ok.access_key == CHAVE_R3  # nunca reescrita
    with pytest.raises(ValidationError):
        CancellationConfirm(access_key=CHAVE_R3.lower(), environment="restricted",
                            company_cnpj=cnpj("123456780001"), document_number="41")
    codigo = next(iter(eventos.EVENTOS_EMITENTE))
    motivo = sorted(eventos.EVENTOS_EMITENTE[codigo][2])[0]
    with pytest.raises(eventos.EventoInvalido) as e:
        eventos.montar(environment="restricted", access_key=CHAVE_R3, cnpj_autor=cnpj("123456780001"), codigo=codigo,
                       c_motivo=motivo, x_motivo="Erro de digitacao no valor do servico", agora=AGORA)
    assert any("release 3" in m for m in e.value.erros), e.value.erros


def test_nota_com_chave_release3_e_importada_lida_e_impressa_sem_alterar_a_chave(stack, world):
    from ctrl_fiscal import nfse_xml as nx
    from ctrl_fiscal.danfse import campos

    chave, xml = _nfse("NT009", world["a_cnpj"], 61, ibs=IBS)
    xml = xml.replace(chave.encode(), CHAVE_R3.encode())
    assert nx.parse_nfse(etree.fromstring(xml)).access_key == CHAVE_R3
    assert CHAVE_R3 in campos.extrair(xml).qr_url
    importar(stack, world, xml, "n61.xml")
    doc = doc_por_numero(stack, world, "61")
    assert doc["access_key"] == CHAVE_R3
    assert stack.fiscal.get(f"{F}/{world['a']}/documents/{doc['id']}/danfse", headers=world["ha"]).status_code == 200
    # A chave da DPS (Id "DPS" + 42) não muda com a NT 009.
    dps_id = etree.fromstring(xml).find(f".//{NS}infDPS").get("Id")
    assert re.fullmatch(r"DPS[0-9]{42}", dps_id)


# ---------------------------------------------------------------- regras da fiscal-api (sem saber a hora da virada)
def test_lista_de_deducao_do_simples_e_regras_renumeradas_conforme_os_dois_anexos():
    from ctrl_fiscal.domain import pendencias
    from ctrl_fiscal.domain.regras_dps import SN_DEDUCAO_PERMITIDA

    nova = pendencias.regras("NT009")["regras"]
    antiga = pendencias.regras("ANTIGO")["regras"]
    lista_nova = [c.strip() for c in re.findall(r"\b\d{6}\b", nova["E0455"]["regra"])]
    assert len(SN_DEDUCAO_PERMITIDA) == 49 and set(lista_nova) == SN_DEDUCAO_PERMITIDA
    # Texto do Anexo antigo truncado na extração (700 caracteres): o que veio é prefixo da mesma lista.
    lista_antiga = re.findall(r"\b\d{6}\b", antiga["E0441"]["regra"])
    assert lista_antiga and lista_antiga == lista_nova[:len(lista_antiga)]
    assert "E0596" in antiga and "E0596" not in nova  # retirada no Anexo I 20261124
    assert "E0234" in antiga and "E0234" not in nova and "E0241" in nova
    assert "homonimas" in nova["E0653"]  # o Anexo 20261124 repete o código para duas regras: nada descartado
    pares = pendencias.regras_oficiais("E0438/E0445")
    assert [(c, f.split(" ")[2]) for c, _, f in pares] == [("E0438", "20260209"), ("E0445", "20261124")]
    assert [c for c, _, _ in pendencias.regras_oficiais("E0234/E0241")] == ["E0234", "E0241"]


def test_rascunho_cindop_de_uma_tabela_avisa_e_imovel_exige_municipio(stack, world):
    from test_ibscbs import perfil, rascunho
    from test_ibscbs import issues as pend

    from nfse_api.leiaute import CINDOP_ANTIGO, CINDOP_NT009

    perfil(stack, world)
    so_nova = sorted(CINDOP_NT009 - CINDOP_ANTIGO)[0]
    p = pend(stack, world, rascunho(stack, world, ibs={**IBS, "operation_indicator": so_nova}))
    assert p["CINDOP_SINGLE_LAYOUT"]["severity"] == "warning" and "CINDOP_NOT_IN_LIST" not in p
    assert "Anexo VII" in p["CINDOP_SINGLE_LAYOUT"]["message"]
    p = pend(stack, world, rascunho(stack, world, ibs={**IBS, "operation_indicator": "999999"}))
    assert p["CINDOP_NOT_IN_LIST"]["severity"] == "error"


def test_imovel_exige_municipio_em_qualquer_leiaute_antes_de_agendar(ostack, real):
    """Exigido já no rascunho (mesmo com produção ainda no leiaute antigo): um agendamento feito antes da virada não
    falha depois dela por falta do cMun do imóvel, que nunca é deduzido de outro campo."""
    servico = {"national_code": "010101", "description": "Servico de teste", "location_code": MUN,
               "nbs_code": "101011100"}
    sem_mun = {**IBS, "operation_indicator": "020101", "real_estate": {"address": IMOVEL["address"]}}

    def pend(ibs: dict) -> dict:
        d = official_draft(ostack, real, service=servico, tax_settings={
            "issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED", "approx_tax": APPROX, "ibs_cbs": ibs})
        v = ostack.fiscal.post(f"{F}/{real['id']}/drafts/{d['id']}/validate", headers=real["h"]).json()
        return {i["code"]: i for i in v["issues"]}

    p = pend(sem_mun)
    assert p["REAL_ESTATE_MUNICIPALITY_REQUIRED"]["severity"] == "error", p
    assert "REAL_ESTATE_MUNICIPALITY_REQUIRED" not in pend({**sem_mun, "real_estate": IMOVEL})
    r = ostack.fiscal.post(f"{F}/{real['id']}/drafts", headers=real["h"], json={
        "customer_id": real["customer"], "competence": "2026-10", "amount": "10.00", "service_date": "2026-10-01",
        "service": servico, "tax_settings": {"issqn_taxation": "TAXABLE", "iss_retention": "NOT_RETAINED",
                                             "ibs_cbs": {**sem_mun, "real_estate": {**IMOVEL, "municipality_code": "15055"}}}})
    assert r.status_code == 422  # cMun com 7 dígitos (IBGE)


# ---------------------------------------------------------------- envios anteriores à migração 0005
def _migracao_0005():  # noqa: ANN202
    import importlib.util

    caminho = ROOT / "services/nfse-api/migrations/versions/20261203_0005_tentativas_de_envio.py"
    spec = importlib.util.spec_from_file_location("migracao_nfse_0005", caminho)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migracao_0005_registra_transmissoes_anteriores_sem_xml(tmp_path):
    """Banco na 0004 (versão anterior) com envios em vários estados; a 0005 registra só os pendentes já transmitidos,
    uma linha por transmissão, na estrutura ANTIGO, sem XML e com resultado desconhecido."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from nfse_api.models import Submission, SubmissionAttempt

    url = f"sqlite:///{(tmp_path / 'nfse.db').as_posix()}"
    cfg = Config(str(ROOT / "services/nfse-api/alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "services/nfse-api/migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "0004")
    agora = datetime(2026, 12, 4, 10, 0, tzinfo=SP)
    estados = {"incerto": ("UNCERTAIN", 2), "enviando": ("SENDING", 1), "ausente": ("NOT_FOUND", 1),
               "autorizado": ("AUTHORIZED", 1), "recusado": ("REJECTED", 1), "novo": ("RECEIVED", 0)}
    eng = create_engine(url)
    with Session(eng) as s, s.begin():
        for i, (nome, (estado, n)) in enumerate(estados.items()):
            s.add(Submission(id=nome, company_id="c" * 36, environment="production", company_cnpj="1" * 14,
                             dps_id=f"DPS{i:042d}", payload_hash="0" * 64, state=estado, transmissions=n,
                             certificate_fingerprint="f" * 64, created_at=agora, updated_at=agora))
    command.upgrade(cfg, "head")
    with Session(eng) as s:
        ts = s.scalars(select(SubmissionAttempt).order_by(SubmissionAttempt.submission_id,
                                                          SubmissionAttempt.attempt)).all()
        assert [(t.submission_id, t.attempt) for t in ts] == [("ausente", 1), ("enviando", 1), ("incerto", 1),
                                                              ("incerto", 2)]
        for t in ts:
            assert (t.leiaute, t.outcome, t.error_code, t.xml_gz, t.xml_sha256, t.dh_emi) == (
                "ANTIGO", None, "ANTERIOR_A_0005", None, None, None)
            assert t.certificate_fingerprint == "f" * 64 and t.finished_at is None
        assert s.get(Submission, "incerto").transmissions == 2  # tabela existente intacta
    eng.dispose()


def test_envio_incerto_anterior_a_0005_nao_e_reenviado_depois_da_troca(ostack, real, gov):
    """Transmissão feita pela versão anterior (sem XML guardado) com resultado incerto; a 0005 a registra; a produção
    passa manualmente para NT009: nada é remontado nem reenviado, só consultado; a nota aparece e é vinculada."""
    from sqlalchemy import delete

    from nfse_api.leiaute import ANTIGO, NT009, SelecaoLeiaute
    from nfse_api.models import SubmissionAttempt

    ostack.nfse_settings.leiaute = SelecaoLeiaute(restricted=ANTIGO)
    gov.sefin_plan = ["500_sem_aceite"]
    d = official_draft(ostack, real)
    b = schedule_now(ostack, real, [d])
    w = ostack.worker()
    w.run_emissions()
    item = batch_items(ostack, real, b["batch_id"])[0]
    enviado = gov.posted_dps[0]
    with ostack.nfse_sessions() as s, s.begin():  # estado de quem enviou com a versão anterior: sem tentativas
        s.execute(delete(SubmissionAttempt))
    with ostack.nfse_sessions() as s, s.begin():
        assert _migracao_0005().registrar_transmissoes_anteriores(s.connection()) == 1
    ostack.nfse_settings.leiaute = SelecaoLeiaute(restricted=NT009)  # ativação manual depois da instalação
    for _ in range(3):
        ostack.clock.advance(minutes=15)
        w.run_emissions()
    assert len(_sefin_posts(gov)) == 1  # nenhum reenvio
    sub, t = _tentativas(ostack, item["dps_id"])
    assert sub.state == "UNCERTAIN" and sub.last_error_code == "LEIAUTE_MUDOU_ENVIO_INCERTO"
    assert (t.leiaute, t.outcome, t.error_code, t.xml_gz) == (ANTIGO, None, "ANTERIOR_A_0005", None)
    assert batch_items(ostack, real, b["batch_id"])[0]["status"] == "AWAITING_CONFIRMATION"
    gov.embed_posted_dps = True  # a Sefin tinha processado: a consulta encontra e vincula, sem novo POST
    gov._post_nfse(httpx.Request("POST", "https://sefin.producaorestrita.nfse.gov.br/SefinNacional/nfse",
                                 json={"dpsXmlGZipB64": base64.b64encode(gzip.compress(enviado)).decode()}))
    gov.posted_dps.pop()
    ostack.clock.advance(minutes=15)
    w.run_emissions()
    assert batch_items(ostack, real, b["batch_id"])[0]["status"] == "AUTHORIZED" and len(_sefin_posts(gov)) == 1
