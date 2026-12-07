"""Conector da apuração assistida (E2 + contratos da E3): cofre, credencial, identidade de serviço, bloqueio do conector
real e fluxo CBS contra o GOVERNO SIMULADO. Dados fictícios; nenhuma chamada sai da máquina."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from apuracao_conector import credencial as cred_mod
from apuracao_conector.app import create_app
from apuracao_conector.modulos.base import ModuloBloqueado
from apuracao_conector.modulos.cbs import contrato as cbs_contrato
from apuracao_conector.modulos.cbs.real import ProvedorCbsReal
from apuracao_conector.modulos.cbs.simulado import GovernoCbsSimulado, ProvedorCbsSimulado
from apuracao_conector.modulos.ibs import contrato as ibs_contrato
from apuracao_conector.settings import ESCOPOS_CORE, ESCOPOS_WORKER, ConectorSettings
from ctrl_common.clock import FakeClock
from ctrl_common.cofre import Cofre, CofreIndisponivel, EnvelopeInvalido, ler_chaves
from ctrl_common.config import ConfigError
from ctrl_common.service_auth import service_headers

SP = timezone(timedelta(hours=-3))
RAIZ = "11222333"          # raiz fictícia
OUTRA_RAIZ = "44555666"
CID, SEGREDO = "cliente-ficticio-01", "segredo-ficticio-nao-real-9f3a"
K_CORE, K_WORKER = uuid.uuid4().hex * 2, uuid.uuid4().hex * 2


def _chave() -> bytes:
    return os.urandom(32)


def _settings(**kw) -> ConectorSettings:  # noqa: ANN003
    base = dict(chaves_cofre={"k1": _chave()}, chave_atual="k1", app_env="test",
                internal_clients={"core-api": (K_CORE, set(ESCOPOS_CORE)),
                                  "fiscal-worker": (K_WORKER, set(ESCOPOS_WORKER))},
                simulado_habilitado=True)
    base.update(kw)
    return ConectorSettings(**base)


CORE = service_headers("core-api", K_CORE)
WORKER = service_headers("fiscal-worker", K_WORKER)


@pytest.fixture()
def relogio() -> FakeClock:
    return FakeClock(datetime(2027, 1, 12, 10, 0, tzinfo=SP))


@pytest.fixture()
def governo(relogio) -> GovernoCbsSimulado:  # noqa: ANN001
    g = GovernoCbsSimulado(relogio, tea_segundos=60)
    g.registrar_credencial(CID, SEGREDO, {RAIZ})
    return g


@pytest.fixture()
def conector(relogio, governo) -> TestClient:  # noqa: ANN001
    return TestClient(create_app(_settings(), clock=relogio, governo_cbs=governo))


def _dono(company_id: str | None = None, ambiente: str = "mock", raiz: str = RAIZ, orgao: str = "CBS") -> dict:
    return {"company_id": company_id or str(uuid.uuid4()), "orgao": orgao, "ambiente": ambiente, "cnpj_raiz": raiz}


def _envelope(cli: TestClient, dono: dict, cid: str = CID, segredo: str = SEGREDO) -> str:
    r = cli.post("/internal/v1/credenciais/cifrar", headers=CORE, json={**dono, "client_id": cid, "client_secret": segredo})
    assert r.status_code == 200, r.text
    return r.json()["envelope"]


def _debito(chave: str, atualizacao: str, cbs: str = "12.34") -> dict:
    return {"origem": "NFSE", "documento": "NFSE", "chave": chave, "emissao": "2027-01-05T09:00:00-03:00",
            "registro": "2027-01-05T09:05:00-03:00", "atualizacao": atualizacao, "cbs": {"apurado": cbs}}


# --------------------------------------------------------------------------------------------- cofre
def test_cofre_aad_obrigatoria_e_vinculada_ao_dono():
    cofre = Cofre({"k1": _chave()})
    env = cofre.cifrar(b"segredo", b"dono-a")
    assert cofre.decifrar(env, b"dono-a") == b"segredo"
    with pytest.raises(EnvelopeInvalido):
        cofre.decifrar(env, b"dono-b")
    with pytest.raises(EnvelopeInvalido):
        cofre.decifrar(env[:-1] + bytes([env[-1] ^ 1]), b"dono-a")  # tag adulterada
    with pytest.raises(EnvelopeInvalido):
        cofre.decifrar(env[:10], b"dono-a")  # truncado
    with pytest.raises((ValueError, EnvelopeInvalido)):
        cofre.cifrar(b"x", b"")


def test_cofre_rotacao_de_chave_mantem_leitura_e_pede_recifrar():
    k1, k2 = _chave(), _chave()
    antigo = Cofre({"k1": k1}).cifrar(b"s", b"aad")
    novo = Cofre({"k1": k1, "k2": k2}, atual="k2")
    assert novo.decifrar(antigo, b"aad") == b"s"
    assert novo.precisa_recifrar(antigo)
    assert not novo.precisa_recifrar(novo.cifrar(b"s", b"aad"))
    with pytest.raises(EnvelopeInvalido):  # chave aposentada e removida: não abre, não adivinha
        Cofre({"k2": k2}).decifrar(antigo, b"aad")


def test_cofre_sem_chave_fica_indisponivel_e_config_invalida_e_recusada():
    with pytest.raises(CofreIndisponivel):
        Cofre({}).cifrar(b"s", b"aad")
    assert ler_chaves("k1:" + base64.b64encode(b"\x01" * 32).decode()) == {"k1": b"\x01" * 32}
    with pytest.raises(ValueError):
        ler_chaves("k1:" + base64.b64encode(b"curta").decode())
    with pytest.raises(ValueError):
        Cofre({"a": _chave(), "b": _chave()})  # várias chaves sem a atual


def test_credencial_nunca_aparece_em_repr_nem_log(caplog):
    c = cred_mod.Credencial(CID, SEGREDO)
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("teste").info("credencial %s %r", c, c)
    assert SEGREDO not in caplog.text and SEGREDO not in repr(c) and SEGREDO not in str(c)
    assert len(c.impressao()) == 12 and CID not in c.impressao()


# --------------------------------------------------------------------------------------------- configuração
def test_simulado_e_recusado_em_producao_e_exige_clientes():
    with pytest.raises(ConfigError):
        _settings(app_env="production").validate()
    with pytest.raises(ConfigError):
        _settings(internal_clients={}).validate()
    _settings(app_env="production", simulado_habilitado=False).validate()


def test_from_env_comeca_sem_simulado(monkeypatch):
    for n in ("APURACAO_SIMULADO_ENABLED", "APURACAO_COFRE_CHAVES", "APURACAO_COFRE_CHAVE_ATUAL"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("INTERNAL_KEY_CORE_TO_APURACAO", K_CORE)
    monkeypatch.setenv("APP_ENV", "production")
    s = ConectorSettings.from_env()
    assert s.simulado_habilitado is False and s.chaves_cofre == {} and set(s.internal_clients) == {"core-api"}


# --------------------------------------------------------------------------------------------- identidade de serviço
def test_rotas_internas_exigem_servico_e_escopo(conector):
    dono = _dono()
    corpo = {**dono, "client_id": CID, "client_secret": SEGREDO}
    assert conector.post("/internal/v1/credenciais/cifrar", json=corpo).status_code == 401
    assert conector.post("/internal/v1/credenciais/cifrar", headers=WORKER, json=corpo).status_code == 403
    assert conector.post("/internal/v1/cbs/solicitacoes", headers=CORE,
                         json={**dono, "envelope": "x" * 20, "api": "debitos"}).status_code == 403
    assert conector.get("/internal/v1/modulos", headers=service_headers("core-api", "chave-errada" * 6)).status_code == 401
    assert conector.get("/health").status_code == 200 and conector.get("/ready").status_code == 200


def test_ready_falha_sem_chave_no_cofre(relogio):
    cli = TestClient(create_app(_settings(chaves_cofre={}, chave_atual=None), clock=relogio))
    assert cli.get("/ready").status_code == 503
    r = cli.post("/internal/v1/credenciais/cifrar", headers=CORE,
                 json={**_dono(), "client_id": CID, "client_secret": SEGREDO})
    assert r.status_code == 503 and r.json()["code"] == "COFRE_INDISPONIVEL"


# --------------------------------------------------------------------------------------------- real bloqueado
def test_modulos_reais_bloqueados_em_todos_os_ambientes(conector):
    r = conector.get("/internal/v1/modulos", headers=CORE).json()
    por = {o["orgao"]: o for o in r["orgaos"]}
    for orgao in ("CBS", "IBS"):
        for amb, info in por[orgao]["ambientes"].items():
            assert info["real_bloqueado"] is True and info["motivos"], (orgao, amb)
    # sem liberação da instalação (APURACAO_CBS_REAL_AMBIENTES) e sem saída de rede, a produção não opera
    codigos = {b["code"] for b in por["CBS"]["ambientes"]["production"]["bloqueios"]}
    assert codigos == {"REAL_DESLIGADO_NA_INSTALACAO", "SAIDA_NAO_CONFIGURADA"}
    assert {b["code"] for b in por["CBS"]["ambientes"]["restricted"]["bloqueios"]} == {"CONTRATO_NAO_CONFIRMADO"}
    assert por["CBS"]["ambientes"]["mock"]["simulado"] is True
    assert por["CBS"]["ambientes"]["restricted"]["simulado"] is False
    # autenticação confirmada (Receita Integra v1.4 + exemplo oficial); produção restrita continua sem endereço
    assert cbs_contrato.TOKEN_FORMATO_CONFIRMADO is True and cbs_contrato.BASE_PRODUCAO_RESTRITA is None
    assert ibs_contrato.BASE_URL is None and ibs_contrato.OBTER_ARQUIVO_ESPECIFICADO is False


@pytest.mark.parametrize("ambiente", ["restricted", "production"])
def test_conector_real_bloqueia_antes_de_abrir_credencial(conector, governo, ambiente):
    dono = _dono(ambiente=ambiente)
    env = _envelope(conector, dono)
    for rota, extra in (("solicitacoes", {"api": "debitos"}), ("situacao", {"tiquete": "abcdef12.ABCD"}),
                        ("arquivo", {"tiquete": "abcdef12.ABCD"})):
        for envelope in (env, "lixo-que-nao-abre-" * 2):
            r = conector.post(f"/internal/v1/cbs/{rota}", headers=WORKER, json={**dono, "envelope": envelope, **extra})
            assert r.status_code == 503, r.text
            assert r.json()["code"] == "CONECTOR_BLOQUEADO"
            esperado = "CONTRATO_NAO_CONFIRMADO" if ambiente == "restricted" else "REAL_DESLIGADO_NA_INSTALACAO"
            assert r.json()["errors"][0]["code"] == esperado
    assert sum(governo.chamadas.values()) == 0


def test_provedor_real_sem_liberacao_da_instalacao_nao_sai(relogio):
    import httpx

    def proibido(req):  # noqa: ANN001, ANN202
        raise AssertionError(f"tentou sair para a rede: {req.url.host}")

    for hab in (frozenset(), frozenset({"production"})):
        prov = ProvedorCbsReal("production", relogio, habilitados=hab, saida_url=None)
        prov._api = prov._arquivos = httpx.Client(transport=httpx.MockTransport(proibido))
        for metodo, args in (("solicitar", (None, "debitos", RAIZ)), ("situacao", (None, "t")),
                             ("baixar", (None, "t")), ("testar_autenticacao", (None,))):
            with pytest.raises(ModuloBloqueado):
                getattr(prov, metodo)(*args)
    assert cbs_contrato.bloqueios_reais("mock")  # nem o "mock" libera o real


def test_mock_sem_simulado_fica_bloqueado(relogio):
    cli = TestClient(create_app(_settings(simulado_habilitado=False), clock=relogio))
    dono = _dono()
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER,
                 json={**dono, "envelope": _envelope(cli, dono), "api": "debitos"})
    assert r.status_code == 503 and r.json()["errors"][0]["code"] == "SIMULACAO_DESLIGADA"


# --------------------------------------------------------------------------------------------- envelope por dono
def test_envelope_so_abre_para_o_mesmo_dono(conector):
    dono = _dono()
    r = conector.post("/internal/v1/credenciais/cifrar", headers=CORE, json={**dono, "client_id": CID, "client_secret": SEGREDO})
    corpo = r.json()
    assert set(corpo) == {"envelope", "kid", "impressao"} and SEGREDO not in r.text and CID not in r.text
    env = corpo["envelope"]
    for outro in (_dono(), {**dono, "ambiente": "restricted"}, {**dono, "cnpj_raiz": OUTRA_RAIZ}):
        if outro["ambiente"] != "mock":
            continue  # ambientes reais bloqueiam antes; o vínculo é coberto no nível do cofre abaixo
        x = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**outro, "envelope": env, "api": "debitos"})
        assert x.status_code == 422 and x.json()["code"] == "CREDENCIAL_INVALIDA"
    cofre = Cofre({"k1": _chave()})
    d = cred_mod.Dono(dono["company_id"], "CBS", "mock", RAIZ)
    e = cred_mod.cifrar(cofre, d, cred_mod.Credencial(CID, SEGREDO))["envelope"]
    for outro in (cred_mod.Dono(dono["company_id"], "IBS", "mock", RAIZ),
                  cred_mod.Dono(dono["company_id"], "CBS", "restricted", RAIZ),
                  cred_mod.Dono(dono["company_id"], "CBS", "mock", OUTRA_RAIZ),
                  cred_mod.Dono(str(uuid.uuid4()), "CBS", "mock", RAIZ)):
        with pytest.raises(EnvelopeInvalido):
            cred_mod.abrir(cofre, outro, e)
    assert cred_mod.abrir(cofre, d, e).client_secret == SEGREDO


def test_recifrar_troca_a_chave_sem_expor_a_credencial(relogio, governo):
    k1, k2 = _chave(), _chave()
    velho = TestClient(create_app(_settings(chaves_cofre={"k1": k1}, chave_atual="k1"), clock=relogio, governo_cbs=governo))
    dono = _dono()
    env1 = _envelope(velho, dono)
    novo = TestClient(create_app(_settings(chaves_cofre={"k1": k1, "k2": k2}, chave_atual="k2"),
                                 clock=relogio, governo_cbs=governo))
    r = novo.post("/internal/v1/credenciais/recifrar", headers=CORE, json={**dono, "envelope": env1})
    assert r.status_code == 200 and r.json()["kid"] == "k2" and SEGREDO not in r.text
    so_k2 = TestClient(create_app(_settings(chaves_cofre={"k2": k2}, chave_atual="k2"), clock=relogio, governo_cbs=governo))
    ok = so_k2.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": r.json()["envelope"], "api": "debitos"})
    assert ok.status_code == 200, ok.text
    velho_falha = so_k2.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": env1, "api": "debitos"})
    assert velho_falha.status_code == 422


def test_rota_cbs_recusa_dono_ibs(conector):
    dono = _dono(orgao="IBS")
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": "x" * 20, "api": "debitos"})
    assert r.status_code == 422 and r.json()["code"] == "ORGAO_INVALIDO"


# --------------------------------------------------------------------------------------------- fluxo CBS simulado
def _fluxo(cli: TestClient, relogio: FakeClock, dono: dict, env: str, api: str = "debitos") -> tuple[str, bytes, dict]:
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": env, "api": api})
    assert r.status_code == 200, r.text
    tiq = r.json()["tiquete"]
    assert r.json()["simulado"] is True
    s = cli.post("/internal/v1/cbs/situacao", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq}).json()
    assert s["situacao"] in ("PENDENTE", "EM_PROCESSAMENTO")
    relogio.advance(seconds=61)
    s = cli.post("/internal/v1/cbs/situacao", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq}).json()
    assert s["situacao"] == "CONCLUIDA"
    a = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq})
    assert a.status_code == 200, a.text
    return tiq, a.content, dict(a.headers)


def test_fluxo_completo_sem_vazar_url_token_ou_segredo(conector, relogio, governo, caplog):
    governo.incluir(RAIZ, "debitos", "2027-01", _debito("CHAVE-FICTICIA-1", "2027-01-10T08:00:00-03:00"))
    dono = _dono()
    env = _envelope(conector, dono)
    with caplog.at_level(logging.DEBUG):
        tiq, dados, cab = _fluxo(conector, relogio, dono, env)
    assert cab["x-arquivo-sha256"] == hashlib.sha256(dados).hexdigest() and cab["cache-control"] == "no-store"
    doc = json.loads(dados)
    assert doc["tiqueteSolicitacao"] == tiq and doc["ni"] == RAIZ
    assert doc["apuracao"][0]["debitos"][0]["chave"] == "CHAVE-FICTICIA-1"
    tudo = dados.decode() + json.dumps(cab) + caplog.text
    assert "simulado.invalid" not in json.dumps(cab) and "assinatura" not in json.dumps(cab)
    assert SEGREDO not in tudo and CID not in caplog.text
    assert governo.chamadas["token"] == 1  # token reaproveitado entre solicitar/situação/arquivo


def test_cota_diaria_de_quatro_por_api(conector, governo):
    dono = _dono()
    env = _envelope(conector, dono)
    corpo = {**dono, "envelope": env, "api": "debitos"}
    for _ in range(cbs_contrato.COTA_POR_API_DIA):
        assert conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=corpo).status_code == 200
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=corpo)
    assert r.status_code == 429 and r.json()["errors"][0]["code"] == "LIMITE_EXCEDIDO"
    # cota é por API: créditos ainda podem ser pedidos
    assert conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**corpo, "api": "creditos"}).status_code == 200


def test_cota_renova_na_virada_do_dia_em_sao_paulo(conector, relogio, governo):
    relogio.set(datetime(2027, 1, 12, 23, 50, tzinfo=SP))
    dono = _dono()
    env = _envelope(conector, dono)
    corpo = {**dono, "envelope": env, "api": "debitos"}
    for _ in range(4):
        conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=corpo)
    assert conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=corpo).status_code == 429
    relogio.set(datetime(2027, 1, 13, 0, 1, tzinfo=SP))  # 03:01 UTC: novo dia em SP
    assert conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=corpo).status_code == 200


def test_limite_de_tokens_por_hora_no_governo(relogio, governo):
    for _ in range(cbs_contrato.TOKENS_POR_HORA):
        governo.token(CID, SEGREDO)
    from apuracao_conector.modulos.base import ErroOrgao
    with pytest.raises(ErroOrgao) as e:
        governo.token(CID, SEGREDO)
    assert e.value.status == 429 and e.value.codigo == "LIMITE_TOKEN"
    relogio.advance(hours=1, seconds=1)
    assert governo.token(CID, SEGREDO)["expires_in"] == 3600


def test_token_unico_sob_concorrencia(relogio, governo):
    prov = ProvedorCbsSimulado(governo)
    cred = cred_mod.Credencial(CID, SEGREDO)
    erros: list[Exception] = []
    barreira = threading.Barrier(8)

    def pedir() -> None:
        try:
            barreira.wait()
            prov.situacao(cred, "inexistente.0000")
        except Exception as exc:  # noqa: BLE001
            erros.append(exc)

    ts = [threading.Thread(target=pedir) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert governo.chamadas["token"] == 1
    assert all(getattr(e, "codigo", "") == "TIQUETE_NAO_ENCONTRADO" for e in erros) and len(erros) == 8


def test_credencial_invalida_e_raiz_nao_autorizada(conector, governo):
    dono = _dono()
    env_ruim = _envelope(conector, dono, segredo="outro-segredo-ficticio")
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": env_ruim, "api": "debitos"})
    assert r.status_code == 424 and r.json()["errors"][0]["code"] == "NAO_AUTORIZADO"
    outro = _dono(raiz=OUTRA_RAIZ)
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER,
                      json={**outro, "envelope": _envelope(conector, outro), "api": "debitos"})
    assert r.status_code == 424 and "não autorizado" in r.json()["errors"][0]["message"]


def test_falha_500_do_orgao_vira_502_e_nao_consome_cota(conector, governo):
    dono = _dono()
    env = _envelope(conector, dono)
    governo.falhar("solicitar", 500, "ERRO_INTERNO")
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": env, "api": "debitos"})
    assert r.status_code == 502 and r.json()["code"] == "ORGAO_ERRO"
    assert governo.tiquetes() == {}


def test_timeout_depois_do_envio_e_resultado_incerto(conector, governo):
    dono = _dono()
    env = _envelope(conector, dono)
    governo.timeout_no_proximo_post()
    r = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json={**dono, "envelope": env, "api": "debitos"})
    assert r.status_code == 504 and r.json()["code"] == "RESULTADO_INCERTO"
    assert len(governo.tiquetes()) == 1  # o órgão registrou: cota gasta e cursor pode andar sem o cliente saber


def test_erro_forcado_no_processamento(conector, relogio, governo):
    dono = _dono()
    env = _envelope(conector, dono)
    tiq = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER,
                        json={**dono, "envelope": env, "api": "creditos"}).json()["tiquete"]
    governo.forcar_situacao(tiq, "ERRO", "FALHA_PROCESSAMENTO", "Falha simulada")
    s = conector.post("/internal/v1/cbs/situacao", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq}).json()
    assert s["situacao"] == "ERRO" and s["codigo_erro"] == "FALHA_PROCESSAMENTO"
    a = conector.post("/internal/v1/cbs/arquivo", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq})
    assert a.status_code == 424


def test_arquivo_expira_em_48_horas(conector, relogio, governo):
    dono = _dono()
    env = _envelope(conector, dono)
    tiq, _, _ = _fluxo(conector, relogio, dono, env)
    relogio.advance(hours=48, minutes=1)
    a = conector.post("/internal/v1/cbs/arquivo", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq})
    assert a.status_code == 424 and a.json()["errors"][0]["code"] == "ARQUIVO_INDISPONIVEL"


def test_tiquete_de_outra_credencial_nao_e_visivel(conector, governo):
    governo.registrar_credencial("cliente-ficticio-02", "segredo-ficticio-02", {RAIZ})
    a, b = _dono(), _dono()
    env_a, env_b = _envelope(conector, a), _envelope(conector, b, "cliente-ficticio-02", "segredo-ficticio-02")
    tiq = conector.post("/internal/v1/cbs/solicitacoes", headers=WORKER,
                        json={**a, "envelope": env_a, "api": "debitos"}).json()["tiquete"]
    r = conector.post("/internal/v1/cbs/situacao", headers=WORKER, json={**b, "envelope": env_b, "tiquete": tiq})
    assert r.status_code == 424 and r.json()["errors"][0]["code"] == "TIQUETE_NAO_ENCONTRADO"


def test_janela_incremental_limita_a_oito_dias_e_deixa_lacuna(conector, relogio, governo):
    """Pedido concluído em 01/01; o próximo só em 12/01: o órgão começa em 05/01 00:00, e 02..04/01 ficam fora.
    O conector devolve o arquivo como veio; a lacuna é detectada pela conciliação (E3), nunca preenchida em silêncio."""
    relogio.set(datetime(2027, 1, 1, 10, 0, tzinfo=SP))
    dono = _dono()
    env = _envelope(conector, dono)
    _fluxo(conector, relogio, dono, env)
    governo.incluir(RAIZ, "debitos", "2027-01", _debito("NA-LACUNA", "2027-01-03T12:00:00-03:00"))
    governo.incluir(RAIZ, "debitos", "2027-01", _debito("NA-JANELA", "2027-01-06T12:00:00-03:00"))
    relogio.set(datetime(2027, 1, 12, 10, 0, tzinfo=SP))
    _, dados, _ = _fluxo(conector, relogio, dono, env)
    chaves = [d["chave"] for g in json.loads(dados)["apuracao"] for d in g["debitos"]]
    assert chaves == ["NA-JANELA"]


def test_reprocessar_mesmo_tiquete_devolve_os_mesmos_bytes(conector, relogio, governo):
    governo.incluir(RAIZ, "creditos", "2027-01", _debito("CRED-1", "2027-01-11T08:00:00-03:00"))
    dono = _dono()
    env = _envelope(conector, dono)
    tiq, dados, cab = _fluxo(conector, relogio, dono, env, api="creditos")
    de_novo = conector.post("/internal/v1/cbs/arquivo", headers=WORKER, json={**dono, "envelope": env, "tiquete": tiq})
    assert de_novo.content == dados and de_novo.headers["x-arquivo-sha256"] == cab["x-arquivo-sha256"]
