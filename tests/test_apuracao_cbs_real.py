"""Conector REAL da CBS contra a Receita Federal SIMULADA por HTTP (tests/rfb_simulada.py).

Nada sai da máquina: o transporte HTTP do provedor real é trocado pelo servidor simulado (mesmos caminhos, cabeçalhos,
corpos e códigos publicados). Credenciais, empresas e registros FICTÍCIOS.
Cobre: formato do /token (Receita Integra), cache e renovação do token, concorrência (um único /token), limite local de
2 tokens por hora, solicitação/situação/download, erros documentados, envio incerto x nada enviado, proteções do
download (sem Bearer, host da lista, https, sem redirecionamento, tamanho, expiração), segredos fora de logs e
respostas, operações não liberadas, trava da instalação e o fluxo completo pelo worker com ativação do workspace.
"""
from __future__ import annotations

import base64
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from apuracao_conector.app import create_app
from apuracao_conector.credencial import Credencial
from apuracao_conector.modulos.base import ErroOrgao
from apuracao_conector.modulos.cbs import real as real_mod
from apuracao_conector.modulos.cbs.simulado import GovernoCbsSimulado
from rfb_simulada import ReceitaSimulada
from test_apuracao import ap, clock  # noqa: F401  (fixtures do stack completo)
from test_apuracao_conector import CID, CORE, RAIZ, SEGREDO, WORKER, _dono, _envelope, _settings, relogio  # noqa: F401

PROD = {"cbs_real_ambientes": frozenset({"production"}), "saida_url": "http://apuracao-saida:3128"}
URL_TOKEN = "https://api.receitafederal.gov.br/token"


@pytest.fixture()
def gov(relogio) -> GovernoCbsSimulado:  # noqa: ANN001
    g = GovernoCbsSimulado(relogio, tea_segundos=60)
    g.registrar_credencial(CID, SEGREDO, {RAIZ})
    g.incluir(RAIZ, "debitos", "12/2026", {
        "origem": 0, "documento": 91, "chave": "K-REAL-1", "emissao": "2027-01-05T10:00:00Z",
        "registro": "2027-01-06T10:00:00Z", "atualizacao": "2027-01-11T10:00:00Z",
        "cbs": {"apurado": 70, "saldoDevedor": 40, "extinto": 30}})
    return g


@pytest.fixture()
def rfb(gov) -> ReceitaSimulada:  # noqa: ANN001
    return ReceitaSimulada(gov)


@pytest.fixture()
def cli(relogio, rfb) -> TestClient:  # noqa: ANN001
    return TestClient(create_app(_settings(**PROD), clock=relogio, transporte_rfb=rfb.transporte()))


def _corpo(cli, ambiente="production", **extra):  # noqa: ANN001, ANN003, ANN202
    dono = _dono(ambiente=ambiente)
    return {**dono, "envelope": _envelope(cli, dono), **extra}


def _req(rfb, caminho_ou_host: str) -> list[dict]:  # noqa: ANN001
    return [r for r in rfb.requisicoes if r["caminho"] == caminho_ou_host or r["host"] == caminho_ou_host]


# ------------------------------------------------------------------------------------------- autenticação
def test_token_no_formato_oficial_do_receita_integra(cli, rfb):
    r = cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["autenticado"] and d["simulado"] is False and not d["token_reaproveitado"]
    (t,) = _req(rfb, "/token")
    assert t["metodo"] == "POST" and t["host"] == "api.receitafederal.gov.br" and not t["query"]
    assert t["cabecalhos"]["content-type"].startswith("application/x-www-form-urlencoded")
    assert t["cabecalhos"]["authorization"] == "Basic " + base64.b64encode(f"{CID}:{SEGREDO}".encode()).decode()
    assert parse_qs(t["corpo"].decode()) == {"grant_type": ["client_credentials"]}  # credencial só no Basic
    assert rfb.tokens_emitidos[0] not in r.text and SEGREDO not in r.text and CID not in r.text
    # nenhuma consulta (cota intacta)
    assert rfb.gov.chamadas["solicitar"] == 0


def test_token_reaproveitado_renovado_e_limite_local_de_2_por_hora(cli, rfb, relogio):
    for _ in range(3):
        assert cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli)).status_code == 200
    assert len(_req(rfb, "/token")) == 1  # cache: um token para três testes
    relogio.advance(minutes=56)  # renova 5 min antes de expirar (token de 60 min)
    r = cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli))
    assert r.status_code == 200 and not r.json()["token_reaproveitado"]
    assert len(_req(rfb, "/token")) == 2
    prov = cli.app.state.reais_cbs["production"]
    with pytest.raises(ErroOrgao) as e:  # o 3º pedido na mesma hora NÃO sai
        prov.tokens.obter(Credencial(CID, SEGREDO), renovar=True)
    assert e.value.status == 429 and e.value.codigo == "LIMITE_TOKEN_LOCAL"
    assert len(_req(rfb, "/token")) == 2
    relogio.advance(minutes=5)  # a primeira saiu da janela de 1 hora
    prov.tokens.obter(Credencial(CID, SEGREDO), renovar=True)
    assert len(_req(rfb, "/token")) == 3


def test_concorrencia_um_unico_pedido_de_token(cli, rfb):
    rfb.atraso_token = 0.2
    prov = cli.app.state.reais_cbs["production"]
    erros, barreira = [], threading.Barrier(8)

    def um() -> None:
        try:
            barreira.wait()
            prov.testar_autenticacao(Credencial(CID, SEGREDO))
        except Exception as exc:  # noqa: BLE001
            erros.append(exc)

    ts = [threading.Thread(target=um) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not erros and len(_req(rfb, "/token")) == 1


def test_credencial_recusada_no_token(cli, rfb):
    rfb.gov.revogar_credencial(CID)
    r = cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli))
    assert r.status_code == 424 and r.json()["errors"][0]["field"] == "http_401"
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 503 and r.json()["code"] == "NAO_ENVIADO"  # sem token, a solicitação não saiu
    assert r.json()["errors"][0]["field"] == "http_401" and rfb.gov.chamadas["solicitar"] == 0


# ------------------------------------------------------------------------------------------- consulta
def test_solicitar_acompanhar_e_baixar_sem_bearer_no_arquivo(cli, rfb, relogio):
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["simulado"] is False and d["tea_segundos"] == 60 and d["tiquete"]
    (p,) = [x for x in rfb.requisicoes if x["caminho"] == f"/apuracao-cbs/v2/debitos/{RAIZ}"]
    assert p["metodo"] == "POST" and json.loads(p["corpo"]) == {"urlRetorno": ""}
    assert p["cabecalhos"]["authorization"] == "Bearer " + rfb.tokens_emitidos[0]
    s = cli.post("/internal/v1/cbs/situacao", headers=WORKER, json=_corpo(cli, tiquete=d["tiquete"]))
    assert s.json()["situacao"] in ("PENDENTE", "EM_PROCESSAMENTO")
    relogio.advance(seconds=61)
    s = cli.post("/internal/v1/cbs/situacao", headers=WORKER, json=_corpo(cli, tiquete=d["tiquete"]))
    assert s.json()["situacao"] == "CONCLUIDA"
    a = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=d["tiquete"]))
    assert a.status_code == 200 and a.headers["x-simulado"] == "false"
    arq = json.loads(a.content)
    assert arq["ni"] == RAIZ and arq["apuracao"][0]["debitos"][0]["chave"] == "K-REAL-1"
    (link,) = [x for x in rfb.requisicoes if x["caminho"].startswith("/apuracao-cbs/v2/download/")]
    assert link["cabecalhos"]["authorization"].startswith("Bearer ")
    (baixa,) = _req(rfb, rfb.host_arquivos)
    assert "authorization" not in baixa["cabecalhos"] and "cookie" not in baixa["cabecalhos"]
    assert "X-Amz-Signature" in baixa["query"]  # a URL assinada foi usada... e não aparece em lugar nenhum:
    assert baixa["query"] not in a.text + json.dumps(dict(a.headers))
    assert len(_req(rfb, "/token")) == 1  # um token para toda a consulta


def test_tea_menos_um_vira_sem_estimativa(cli, rfb):
    rfb.tea = -1
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="creditos"))
    assert r.status_code == 200 and r.json()["tea_segundos"] is None


@pytest.mark.parametrize("falha, status, codigo", [
    ((401, "NAO_AUTORIZADO", "consumidor não autorizado para este NI"), 424, "NAO_AUTORIZADO"),
    ((400, "REQUISICAO_INVALIDA", "corpo da requisição inválido"), 424, "REQUISICAO_INVALIDA"),
    ((429, "LIMITE_EXCEDIDO", "Limite diário de chamadas excedido."), 429, "LIMITE_EXCEDIDO"),
    ((500, "ERRO_INTERNO", "erro interno ao processar solicitação"), 502, "ERRO_INTERNO"),
])
def test_erros_documentados_da_solicitacao(cli, rfb, falha, status, codigo):
    rfb.gov.falhar("solicitar", *falha)
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == status and r.json()["code"] == "ORGAO_ERRO"
    assert r.json()["errors"][0]["code"] == codigo and r.json()["errors"][0]["field"] == f"http_{falha[0]}"


def test_cota_da_receita_por_api_e_dia(cli, rfb):
    for _ in range(4):
        assert cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos")).status_code == 200
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 429 and r.json()["errors"][0]["code"] == "LIMITE_EXCEDIDO"
    assert cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="creditos")).status_code == 200


def test_sem_resposta_depois_do_envio_e_incerto_e_sem_conexao_e_nada_enviado(cli, rfb):
    rfb.gov.timeout_no_proximo_post()
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 504 and r.json()["code"] == "RESULTADO_INCERTO"
    assert len(rfb.gov.tiquetes()) == 1  # a Receita recebeu (e gastou a cota) sem responder
    rfb.inalcancavel = True
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="creditos"))
    assert r.status_code == 503 and r.json()["code"] == "NAO_ENVIADO"
    assert len(rfb.gov.tiquetes()) == 1


def test_401_com_token_antigo_renova_uma_vez(cli, rfb, relogio):
    assert cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli)).status_code == 200
    relogio.advance(minutes=10)
    rfb.gov.invalidar_tokens()  # ex.: troca de chaves no órgão
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 200 and len(_req(rfb, "/token")) == 2
    rfb.gov.invalidar_tokens()  # token NOVO recusado: não é expiração, não renova de novo
    r = cli.post("/internal/v1/cbs/situacao", headers=WORKER, json=_corpo(cli, tiquete=r.json()["tiquete"]))
    assert r.status_code == 424 and len(_req(rfb, "/token")) == 2


# ------------------------------------------------------------------------------------------- download
def _concluida(cli, rfb, relogio) -> str:  # noqa: ANN001
    t = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos")).json()["tiquete"]
    relogio.advance(seconds=61)
    assert cli.post("/internal/v1/cbs/situacao", headers=WORKER, json=_corpo(cli, tiquete=t)).json()["situacao"] == "CONCLUIDA"
    return t


def test_download_host_fora_da_lista_nao_e_acessado(cli, rfb, relogio):
    t = _concluida(cli, rfb, relogio)
    rfb.gov.host_arquivos = "bucket-desconhecido.s3.amazonaws.com"
    r = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=t))
    assert r.status_code == 502 and r.json()["errors"][0]["code"] == "HOST_DOWNLOAD_FORA_DA_LISTA"
    assert "bucket-desconhecido.s3.amazonaws.com" in r.text and "X-Amz-Signature" not in r.text
    assert not _req(rfb, "bucket-desconhecido.s3.amazonaws.com")


@pytest.mark.parametrize("extra, codigo, status", [
    ({"urlAssinada": "http://arquivos.receitafederal.gov.br/x?X-Amz-Signature=abc"}, "LINK_RECUSADO", 502),
    ({"urlAssinada": "https://u:p@arquivos.receitafederal.gov.br/x"}, "LINK_RECUSADO", 502),
    ({"urlAssinadaExpiraEm": "2020-01-01T00:00:00Z"}, "LINK_EXPIRADO", 410),
])
def test_download_link_recusado_sem_baixar(cli, rfb, relogio, extra, codigo, status):
    t = _concluida(cli, rfb, relogio)
    rfb.link_extra = extra
    r = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=t))
    assert r.status_code == (502 if status >= 500 else 424) and r.json()["errors"][0]["code"] == codigo
    assert not _req(rfb, rfb.host_arquivos)


def test_download_nao_segue_redirecionamento_e_tem_limite(cli, rfb, relogio, monkeypatch):
    t = _concluida(cli, rfb, relogio)
    rfb.redirecionar_arquivo = True
    r = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=t))
    assert r.json()["errors"][0]["code"] == "ARQUIVO_HTTP_302" and not _req(rfb, "outro.exemplo.invalid")
    rfb.redirecionar_arquivo = False
    monkeypatch.setattr(real_mod, "LIMITE_ARQUIVO_BYTES", 10)
    r = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=t))
    assert r.status_code == 502 and r.json()["errors"][0]["code"] == "ARQUIVO_GRANDE_DEMAIS"


def test_host_na_lista():
    lista = ("*.receitafederal.gov.br", "storage.exemplo.gov.br")
    assert real_mod.host_na_lista("arquivos.receitafederal.gov.br", lista)
    assert real_mod.host_na_lista("STORAGE.exemplo.gov.br.", lista)
    for ruim in ("receitafederal.gov.br", "xreceitafederal.gov.br", "receitafederal.gov.br.evil.com", "", "exemplo.gov.br"):
        assert not real_mod.host_na_lista(ruim, lista), ruim


# ------------------------------------------------------------------------------------------- travas e segredos
def test_operacoes_nao_liberadas_e_trava_da_instalacao(relogio, rfb):
    cli = TestClient(create_app(_settings(**PROD), clock=relogio, transporte_rfb=rfb.transporte()))
    for api in ("pagamentos", "recolhimentos"):
        r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api=api))
        assert r.status_code == 503 and r.json()["errors"][0]["code"] == "API_NAO_LIBERADA"
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, "restricted", api="debitos"))
    assert r.status_code == 503 and r.json()["errors"][0]["code"] == "CONTRATO_NAO_CONFIRMADO"
    sem = TestClient(create_app(_settings(), clock=relogio, transporte_rfb=rfb.transporte()))  # instalação não liberou
    for rota, extra in (("autenticacao/testar", {}), ("solicitacoes", {"api": "debitos"})):
        r = sem.post(f"/internal/v1/cbs/{rota}", headers=CORE if "testar" in rota else WORKER,
                     json=_corpo(sem, **extra))
        assert r.status_code == 503 and r.json()["errors"][0]["code"] == "REAL_DESLIGADO_NA_INSTALACAO"
    assert rfb.requisicoes == []  # nada saiu
    m = {o["orgao"]: o for o in cli.get("/internal/v1/modulos", headers=CORE).json()["orgaos"]}
    assert m["CBS"]["ambientes"]["production"]["real_bloqueado"] is False
    assert m["CBS"]["ambientes"]["production"]["apis_reais"] == ["debitos", "creditos"]
    assert m["IBS"]["ambientes"]["production"]["real_bloqueado"] is True


def test_segredos_fora_de_logs_e_respostas(cli, rfb, relogio, caplog):
    caplog.set_level(logging.DEBUG)
    respostas = [cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli)).text]
    t = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    respostas.append(t.text)
    relogio.advance(seconds=61)
    respostas.append(cli.post("/internal/v1/cbs/situacao", headers=WORKER,
                              json=_corpo(cli, tiquete=t.json()["tiquete"])).text)
    a = cli.post("/internal/v1/cbs/arquivo", headers=WORKER, json=_corpo(cli, tiquete=t.json()["tiquete"]))
    respostas.append(json.dumps(dict(a.headers)))
    rfb.gov.revogar_credencial(CID)
    respostas.append(cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli)).text)
    texto = caplog.text + "".join(respostas)
    (baixa,) = _req(rfb, rfb.host_arquivos)
    for segredo in (SEGREDO, CID, *rfb.tokens_emitidos, baixa["query"], "Bearer ", "Basic "):
        assert segredo not in texto, segredo
    assert "Credencial(client_id=***" in repr(Credencial(CID, SEGREDO))


def test_configuracao_da_instalacao():
    from ctrl_common.config import ConfigError

    with pytest.raises(ConfigError):
        _settings(cbs_real_ambientes=frozenset({"restricted"})).validate()
    with pytest.raises(ConfigError):
        _settings(saida_url="https://proxy.externo:443").validate()
    with pytest.raises(ConfigError):
        _settings(hosts_download=("*",)).validate()
    s = _settings(**PROD)
    s.validate()
    assert s.hosts_download == ("*.receitafederal.gov.br", "*.serpro.gov.br")


# ------------------------------------------------------------------------------------------- fluxo completo (worker)
@pytest.fixture()
def apr(ap):  # noqa: ANN001
    """O stack da apuração com o conector REAL ligado à Receita simulada por HTTP (ambiente production)."""
    from ctrl_fiscal.clients import ApuracaoClient
    from test_apuracao import K_CORE, K_WORKER
    from apuracao_conector.settings import ESCOPOS_CORE, ESCOPOS_WORKER, ConectorSettings
    import os

    st = ap["stack"]
    gov = GovernoCbsSimulado(st.clock, tea_segundos=60)
    gov.registrar_credencial(CID, SEGREDO, {ap["raiz"]})
    receita = ReceitaSimulada(gov)
    app = create_app(ConectorSettings(
        chaves_cofre={"k1": os.urandom(32)}, chave_atual="k1", app_env="test", simulado_habilitado=True,
        internal_clients={"core-api": (K_CORE, set(ESCOPOS_CORE)), "fiscal-worker": (K_WORKER, set(ESCOPOS_WORKER))},
        **PROD), clock=st.clock, transporte_rfb=receita.transporte())
    st.core_app.state.ctx.apuracao_http = TestClient(app)

    def worker(wid: str = "w1"):  # noqa: ANN202
        w = st.worker(wid)
        w.apuracao = ApuracaoClient(TestClient(app), K_WORKER)
        return w

    return {**ap, "gov": gov, "rfb": receita, "worker": worker}


def test_fluxo_real_completo_com_ativacao_explicita(apr):
    from test_apuracao import _ativar_real, _cfg, _consultar, _credencial, _deb, _estado, _habilitar, _mod, _vinculo, F, P

    st, rfb = apr["stack"], apr["rfb"]
    apr["gov"].incluir(apr["raiz"], "debitos", "12/2026", _deb("K-FLUXO", "2027-01-08T10:00:00Z", 70, 40, extinto=30))
    _habilitar(apr, amb="production")
    _vinculo(apr, "production")
    _credencial(apr, "production")
    m = _mod(_cfg(apr), "CBS", "production")
    assert [b["code"] for b in m["bloqueios"]] == ["CONEXAO_REAL_DESATIVADA"] and m["conexao_real"]["ativa"] is False
    testar = f"{P}/companies/{apr['a']}/apuracao/modulos/CBS/production/credencial/testar"
    assert st.core.post(testar, headers=apr["ha"]).json()["code"] == "CONEXAO_REAL_DESATIVADA"
    assert _consultar(apr, amb="production").status_code == 409
    assert rfb.requisicoes == []  # nada saiu antes da ativação
    # ativação: leitor não pode; confirmação errada recusa; certo ativa (sem consultar nada)
    assert _ativar_real(apr, h=apr["hl"]).status_code == 403
    v = m["version"]
    r = st.core.put(f"{P}/companies/{apr['a']}/apuracao/modulos/CBS/production/conexao-real", headers=apr["ha"],
                    json={"ativar": True, "version": v, "confirmation_cnpj_raiz": "00000000",
                          "confirmation_ambiente": "production"})
    assert r.status_code == 409 and r.json()["code"] == "CONFIRMACAO_DIVERGENTE"
    r = _ativar_real(apr)
    assert r.status_code == 200, r.text
    m = _mod(r.json(), "CBS", "production")
    assert m["conexao_real"]["ativa"] and m["pronto_para_consultar"] and rfb.requisicoes == []
    # 1. autenticar
    t = st.core.post(testar, headers=apr["ha"])
    assert t.status_code == 200 and t.json()["resultado"] == "VALIDADA" and "SIMULADO" not in t.json()["mensagem"]
    # 2-3. solicitar, acompanhar e baixar (worker)
    assert _consultar(apr, amb="production").status_code == 202
    w = apr["worker"]()
    for _ in range(4):
        w.run_apuracao()
        st.clock.advance(seconds=61)
    e = _estado(apr, "production")
    sol = e["ultimas_solicitacoes"][0]
    assert sol["status"] == "CONCLUIDA" and sol["simulado"] is False and sol["arquivo_id"], sol
    assert e["cota"]["usadas"]["debitos"] == 1
    # 4. persistência e apresentação
    r = st.fiscal.get(f"{F}/companies/{apr['a']}/apuracao/cbs/registros", params={"ambiente": "production",
                                                                                  "api": "debitos"},
                      headers=apr["ha"])
    assert r.status_code == 200, r.text
    assert "K-FLUXO" in r.text
    assert len(_req(rfb, "/token")) == 1 and len(_req(rfb, rfb.host_arquivos)) == 1
    # desativar vale na hora: nova consulta nem é agendada
    assert _ativar_real(apr, ativar=False).status_code == 200
    assert _consultar(apr, amb="production").status_code == 409
    from core_api.models import AuditEvent

    with st.core_sessions() as s:
        acoes = [ev.action for ev in s.query(AuditEvent).all()]
        detalhes = json.dumps([ev.details for ev in s.query(AuditEvent).all()], default=str)
    assert "apuracao.conexao_real_ativada" in acoes and "apuracao.conexao_real_desativada" in acoes
    for segredo in (SEGREDO, CID, *rfb.tokens_emitidos):
        assert segredo not in detalhes


def test_ativar_exige_consulta_automatica_desligada(apr):
    from test_apuracao import _ativar_real, _habilitar

    _habilitar(apr, amb="production", auto=True)
    r = _ativar_real(apr)
    assert r.status_code == 409 and r.json()["code"] == "CONSULTA_AUTOMATICA_LIGADA"
    _habilitar(apr, amb="production", auto=False)
    assert _ativar_real(apr).status_code == 200
    # mock não tem "conexão real"
    r = apr["stack"].core.put(f"/api/core/v1/companies/{apr['a']}/apuracao/modulos/CBS/mock/conexao-real",
                              headers=apr["ha"], json={"ativar": True, "version": 0})
    assert r.status_code == 422


def test_desativar_no_meio_de_uma_consulta(apr):
    from test_apuracao import _ativar_real, _consultar, _credencial, _deb, _estado, _habilitar, _vinculo

    st, rfb = apr["stack"], apr["rfb"]
    apr["gov"].incluir(apr["raiz"], "debitos", "12/2026", _deb("K-MEIO", "2027-01-08T10:00:00Z", 70, 40))
    _habilitar(apr, amb="production")
    _vinculo(apr, "production")
    _credencial(apr, "production")
    assert _ativar_real(apr).status_code == 200
    assert _consultar(apr, amb="production").status_code == 202
    w = apr["worker"]()
    w.run_apuracao()  # a solicitação sai (tíquete emitido, cota gasta)
    assert apr["gov"].chamadas["solicitar"] == 1
    assert _ativar_real(apr, ativar=False).status_code == 200
    antes = len(rfb.requisicoes)
    for _ in range(4):
        st.clock.advance(seconds=61)
        w.run_apuracao()
    sol = _estado(apr, "production")["ultimas_solicitacoes"][0]
    # desativada: nem o acompanhamento sai (situação/download); o tíquete fica aguardando, sem nova solicitação
    assert sol["status"] == "AGUARDANDO" and rfb.requisicoes[antes:] == []
    assert _ativar_real(apr).status_code == 200  # reativada dentro das 48 h: o mesmo tíquete conclui
    st.clock.advance(minutes=16)  # o worker reconfere um tíquete bloqueado a cada 15 min
    for _ in range(3):
        w.run_apuracao()
        st.clock.advance(seconds=61)
    sol = _estado(apr, "production")["ultimas_solicitacoes"][0]
    assert sol["status"] == "CONCLUIDA" and apr["gov"].chamadas["solicitar"] == 1


def test_host_de_download_fora_da_lista_espera_a_inclusao_dentro_das_48h(apr):
    """O host da urlAssinada não é publicado: se vier outro, nada é baixado, o motivo mostra o host e, incluído o host
    na lista (recriação do conector), o MESMO tíquete conclui, sem nova solicitação (cota preservada)."""
    from test_apuracao import _ativar_real, _consultar, _credencial, _deb, _estado, _habilitar, _vinculo

    st, rfb = apr["stack"], apr["rfb"]
    apr["gov"].incluir(apr["raiz"], "debitos", "12/2026", _deb("K-HOST", "2027-01-08T10:00:00Z", 70, 40))
    rfb.gov.host_arquivos = rfb.host_arquivos = "bucket-rfb.s3.sa-east-1.amazonaws.com"
    _habilitar(apr, amb="production")
    _vinculo(apr, "production")
    _credencial(apr, "production")
    assert _ativar_real(apr).status_code == 200
    assert _consultar(apr, amb="production").status_code == 202
    w = apr["worker"]()
    for _ in range(4):
        w.run_apuracao()
        st.clock.advance(seconds=61)
    sol = _estado(apr, "production")["ultimas_solicitacoes"][0]
    assert sol["status"] == "BAIXANDO" and not _req(rfb, rfb.host_arquivos)
    assert "bucket-rfb.s3.sa-east-1.amazonaws.com" in (sol.get("mensagem") or "")
    # o administrador inclui o host (na instalação: .env + recriar conector e saída)
    conector = st.core_app.state.ctx.apuracao_http.app
    conector.state.reais_cbs["production"].hosts_download += ("*.s3.sa-east-1.amazonaws.com",)
    for _ in range(40):
        w.run_apuracao()
        st.clock.advance(minutes=5)
        sol = _estado(apr, "production")["ultimas_solicitacoes"][0]
        if sol["status"] == "CONCLUIDA":
            break
    assert sol["status"] == "CONCLUIDA" and apr["gov"].chamadas["solicitar"] == 1
    assert len(_req(rfb, rfb.host_arquivos)) == 1


@pytest.mark.parametrize("falha, codigo", [("tls", "TLS_NAO_CONFIAVEL"), ("proxy", "SAIDA_RECUSOU")])
def test_certificado_nao_validado_e_proxy_recusando_sao_nada_enviado(relogio, falha, codigo):
    """Diagnóstico separado de "sem rota": cadeia TLS não confiável (a verificação nunca é desligada) ou proxy de saída
    recusando o destino. Nos dois casos nada chegou ao órgão: teste e solicitação viram NAO_ENVIADO (cota intacta)."""
    import ssl

    import httpx

    def h(req: httpx.Request) -> httpx.Response:
        if falha == "proxy":
            raise httpx.ProxyError("403 Forbidden", request=req)
        try:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate")
        except ssl.SSLCertVerificationError as e:
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]", request=req) from e

    cli = TestClient(create_app(_settings(**PROD), clock=relogio, transporte_rfb=httpx.MockTransport(h)))
    r = cli.post("/internal/v1/cbs/autenticacao/testar", headers=CORE, json=_corpo(cli))
    assert r.status_code == 502 and r.json()["errors"][0]["code"] == codigo, r.text  # teste: não realizado
    assert "api.receitafederal.gov.br" in r.text and "CERTIFICATE_VERIFY_FAILED" not in r.text
    r = cli.post("/internal/v1/cbs/solicitacoes", headers=WORKER, json=_corpo(cli, api="debitos"))
    assert r.status_code == 503 and r.json()["code"] == "NAO_ENVIADO" and r.json()["errors"][0]["code"] == codigo


def test_certificado_nao_validado_chega_a_tela_e_a_sincronizacao(ap):
    """Do conector à tela: o "Testar conexão" mostra TLS_NAO_CONFIAVEL com o host (não o genérico), a validação anterior
    não muda; a consulta termina NAO_ENVIADA com o mesmo motivo e devolve a cota."""
    import os
    import ssl

    import httpx
    from ctrl_fiscal.clients import ApuracaoClient
    from test_apuracao import K_CORE, K_WORKER, _ativar_real, _consultar, _credencial, _estado, _habilitar, _rodar, _vinculo, P
    from apuracao_conector.settings import ESCOPOS_CORE, ESCOPOS_WORKER, ConectorSettings

    def h(req: httpx.Request) -> httpx.Response:
        try:
            raise ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate in chain")
        except ssl.SSLCertVerificationError as e:
            raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]", request=req) from e

    st = ap["stack"]
    app = create_app(ConectorSettings(
        chaves_cofre={"k1": os.urandom(32)}, chave_atual="k1", app_env="test", simulado_habilitado=True,
        internal_clients={"core-api": (K_CORE, set(ESCOPOS_CORE)), "fiscal-worker": (K_WORKER, set(ESCOPOS_WORKER))},
        **PROD), clock=st.clock, transporte_rfb=httpx.MockTransport(h))
    st.core_app.state.ctx.apuracao_http = TestClient(app)
    _habilitar(ap, amb="production")
    _vinculo(ap, "production")
    _credencial(ap, "production")
    assert _ativar_real(ap).status_code == 200
    t = st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/production/credencial/testar", headers=ap["ha"])
    assert t.status_code == 503 and t.json()["code"] == "TLS_NAO_CONFIAVEL", t.text
    assert "api.receitafederal.gov.br" in t.json()["detail"] and "nada foi enviado" in t.json()["detail"]
    assert "CERTIFICATE_VERIFY_FAILED" not in t.text
    assert _consultar(ap, amb="production").status_code == 202

    def worker(wid: str = "w1"):  # noqa: ANN202
        w = st.worker(wid)
        w.apuracao = ApuracaoClient(TestClient(app), K_WORKER)
        return w

    _rodar({**ap, "worker": worker}, vezes=2)
    e = _estado(ap, "production")
    sol = e["ultimas_solicitacoes"][0]
    assert sol["status"] == "NAO_ENVIADA" and "Certificado apresentado por api.receitafederal.gov.br" in sol["mensagem"]
    assert e["cota"]["usadas"]["debitos"] == 0
