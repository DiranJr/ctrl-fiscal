"""Conector da apuração DENTRO da instalação oficial: compose, scripts de implantação, cofre (verificação, troca de
chave, chave ausente) e convivência (conector parado ou sem chave não derruba o core e preserva o cadastro).

Credenciais FICTÍCIAS e governo SIMULADO só em memória: nada sai da máquina e nenhuma chamada oficial é feita."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from test_apuracao import (  # noqa: F401  (fixtures)
    CID,
    K_CORE,
    K_WORKER,
    P,
    SEGREDO,
    _cfg,
    _ativar_real,
    _credencial,
    _mod,
    _pronto,
    ap,
    clock,
)

RAIZ_REPO = Path(__file__).resolve().parents[1]
SEGREDOS_APURACAO = ("apuracao_cofre_chaves", "internal_core_to_apuracao", "internal_fiscal_worker_to_apuracao")


def _ler(rel: str) -> str:
    return (RAIZ_REPO / rel).read_text(encoding="utf-8")


def _yaml(rel: str) -> dict:
    return yaml.safe_load(_ler(rel))


# ------------------------------------------------------------------------------------------- instalação (arquivos)
def test_compose_inclui_o_conector_isolado_e_sem_dependentes():
    c = _yaml("compose.yaml")
    svc = c["services"]["apuracao-conector"]
    assert svc["image"].startswith("ctrlfiscal/apuracao-conector:")
    assert svc["networks"] == ["backend", "apuracao-interna"]  # só redes internas: sem rota para a internet
    assert all(c["networks"][n]["internal"] is True for n in svc["networks"])
    assert svc["environment"]["APURACAO_SAIDA_URL"] == "http://apuracao-saida:3128"
    assert svc["environment"]["APURACAO_CBS_REAL_AMBIENTES"] == "${APURACAO_CBS_REAL_AMBIENTES:-}"  # padrão: desligada
    assert "ports" not in svc and svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    assert svc["environment"]["APURACAO_SIMULADO_ENABLED"] == "${APURACAO_SIMULADO_ENABLED:-false}"
    assert set(svc["secrets"]) == set(SEGREDOS_APURACAO)
    assert all(n in c["secrets"] for n in SEGREDOS_APURACAO)
    # Ninguém depende do conector para subir: parado ou sem chave, o resto da instalação continua.
    for nome, s in c["services"].items():
        assert "apuracao-conector" not in (s.get("depends_on") or {}), nome
    for nome in ("core-api", "fiscal-worker"):
        assert c["services"][nome]["environment"]["APURACAO_CONECTOR_URL"] == "http://apuracao-conector:8000"
    assert "internal_core_to_apuracao" in c["services"]["core-api"]["secrets"]
    assert "internal_fiscal_worker_to_apuracao" in c["services"]["fiscal-worker"]["secrets"]
    # O healthcheck vem da imagem: /ready falha sem chave no cofre.
    assert "/ready" in _ler("services/apuracao-conector/Dockerfile").split("HEALTHCHECK", 1)[1]
    assert not (RAIZ_REPO / "deploy/compose.apuracao.yaml").exists()  # a sobreposição opcional deixou de existir


def test_saida_da_apuracao_e_o_unico_caminho_para_a_receita():
    c = _yaml("compose.yaml")
    svc = c["services"]["apuracao-saida"]
    assert svc["image"].startswith("ctrlfiscal/apuracao-saida:")
    assert svc["build"]["dockerfile"] == "apuracao-conector/Dockerfile"
    assert svc["command"] == ["python", "-m", "apuracao_conector.saida"]
    assert svc["networks"] == ["apuracao-interna", "egress-apuracao"]
    assert "ports" not in svc and "secrets" not in svc and svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    assert "/saude" in " ".join(svc["healthcheck"]["test"])
    hosts = svc["environment"]["APURACAO_SAIDA_HOSTS"]
    assert hosts.startswith("api.receitafederal.gov.br,${APURACAO_CBS_HOSTS_DOWNLOAD:-")
    assert c["networks"]["apuracao-interna"]["internal"] is True
    assert c["networks"]["egress-apuracao"].get("internal") is not True
    na_rede = {r: sorted(n for n, s in c["services"].items() if r in (s.get("networks") or [])) for r in
               ("apuracao-interna", "egress-apuracao")}
    assert na_rede == {"apuracao-interna": ["apuracao-conector", "apuracao-saida"], "egress-apuracao": ["apuracao-saida"]}
    for nome, s in c["services"].items():
        assert "apuracao-saida" not in (s.get("depends_on") or {}), nome
    prod = _yaml("deploy/compose.prod.yaml")["services"]["apuracao-saida"]
    assert "${VERSAO_APURACAO_SAIDA:-${VERSAO" in prod["image"] and prod["deploy"]["resources"]["limits"]["memory"] == "64m"
    assert re.search(r"^SERVICOS_IMAGEM=\([^)]*\bapuracao-saida\b", _ler("deploy/comum.sh"), re.M)
    impl = _ler("deploy/implantar.sh")
    assert re.search(r"servicos=\([^)]*apuracao-saida", impl) and "APURACAO_CBS_REAL_AMBIENTES aceita só" in impl
    env = _ler("deploy/env.producao.exemplo")
    assert re.search(r"^APURACAO_CBS_REAL_AMBIENTES=$", env, re.M)  # instalação nasce sem conexão real


def test_producao_nunca_liga_o_governo_simulado_e_versiona_o_conector():
    prod = _yaml("deploy/compose.prod.yaml")["services"]["apuracao-conector"]
    assert prod["environment"]["APURACAO_SIMULADO_ENABLED"] == "false"  # literal: o .env não altera
    assert prod["environment"]["APP_ENV"] == "production"
    assert "${VERSAO_APURACAO_CONECTOR:-${VERSAO" in prod["image"]
    assert prod["deploy"]["resources"]["limits"]["memory"] == "192m"
    # Mesmo healthcheck em Python do nfse-api: com menos CPU que ele, passou de 3 s no ensaio (ficou unhealthy).
    nfse = _yaml("deploy/compose.prod.yaml")["services"]["nfse-api"]
    assert float(prod["deploy"]["resources"]["limits"]["cpus"]) >= float(nfse["deploy"]["resources"]["limits"]["cpus"])
    impl = _ler("deploy/implantar.sh")
    assert "APURACAO_SIMULADO_ENABLED precisa ser false" in impl
    for s in SEGREDOS_APURACAO:
        assert f"{s}.txt" in impl and f"{s}.txt" in _ler("deploy/gerar-segredos.sh")
    assert re.search(r"servicos=\([^)]*apuracao-conector", impl)  # saúde conferida na implantação


def test_scripts_oficiais_empacotam_e_implantam_o_conector():
    comum = _ler("deploy/comum.sh")
    assert re.search(r"^SERVICOS_IMAGEM=\([^)]*\bapuracao-conector\b", comum, re.M)
    assert '"${SERVICOS_IMAGEM[@]}"' in _ler("deploy/empacotar-imagens.sh")
    arquivos = _ler("deploy/empacotar-arquivos.sh")
    assert "deploy/gerar-segredos.sh" in arquivos and "deploy/apuracao-cofre.sh" in arquivos
    cofre = _ler("deploy/apuracao-cofre.sh")
    for cmd in ("estado)", "verificar)", "recarregar)", "nova-chave)", "aposentar)"):
        assert cmd in cofre
    assert "--force-recreate apuracao-conector" in cofre and "--no-deps" in cofre  # só o conector é recriado
    gerar = _ler("deploy/gerar-segredos.sh")
    assert "--nova-chave-apuracao" in gerar and "credencial_envelope IS NOT NULL" in gerar  # não troca chave em uso


def _bash() -> str | None:
    import shutil
    import sys

    if sys.platform == "win32":  # o bash.exe do System32 é o WSL: usa o do Git for Windows, se houver
        git = shutil.which("git")
        cands = [p / "bin" / "bash.exe" for p in Path(git).resolve().parents] if git else []  # cmd/ ou mingw64/bin/
        cands.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe")
        return next((str(c) for c in cands if c.exists()), None)
    return shutil.which("bash")


def test_instalador_aceita_todos_os_arquivos_do_pacote_e_recusa_segredos():
    """O instalar-arquivos.sh recusa caminhos de segredo: todo arquivo empacotado precisa passar na MESMA função
    (ensaio de 04/12: o gerar-segredos.sh novo no pacote era recusado e nada era instalado)."""
    import subprocess

    bash = _bash()
    if bash is None:
        pytest.skip("bash indisponível")
    lista = re.search(r"^ARQUIVOS=\((.*?)^\)", _ler("deploy/empacotar-arquivos.sh"), re.M | re.S).group(1).split()
    assert "deploy/gerar-segredos.sh" in lista and "deploy/apuracao-cofre.sh" in lista
    funcao = re.search(r"^caminho_permitido\(\) \{.*?^\}", _ler("deploy/instalar-arquivos.sh"), re.M | re.S).group(0)
    script = funcao + '\nwhile read -r f; do if caminho_permitido "$f"; then echo "ACEITO $f"; else echo "RECUSADO $f"; fi; done\n'
    recusar = ["segredos/apuracao_cofre_chaves.txt", "deploy/segredos.txt", "deploy/secret.pem", ".env",
               "deploy/.env.bak", "deploy/../.env", "/etc/passwd", "deploy/gerar-segredos.sh.bak", "outro/arquivo"]
    # bytes, não texto: no Windows o modo texto trocaria \n por \r\n na entrada do bash
    r = subprocess.run([bash, "-c", script], input=("\n".join(lista + recusar) + "\n").encode(), capture_output=True,
                       check=True)
    res = {f: acao for acao, f in (linha.split(" ", 1) for linha in r.stdout.decode().splitlines())}
    assert {f for f in lista if res[f] != "ACEITO"} == set()
    assert {f for f in recusar if res[f] != "RECUSADO"} == set()


# ------------------------------------------------------------------------------------------- implantação: saúde
def _rodar_bash(script: str, env: dict | None = None):  # noqa: ANN202
    import subprocess

    bash = _bash()
    if bash is None:
        pytest.skip("bash indisponível")
    # bytes, não texto: no Windows o modo texto trocaria \n por \r\n
    return subprocess.run([bash, "-c", script], capture_output=True, env={**os.environ, **(env or {})})


def test_producao_da_folga_ao_healthcheck_das_apis_python():
    """Ensaio de 04/12: com 0,20 vCPU o Python da checagem levava 1,4–2,2 s em repouso; na partida passou de 3 s
    cinco vezes e o nfse-api ficou "unhealthy". Produção mantém o comando da imagem e amplia prazo e carência."""
    prod = _yaml("deploy/compose.prod.yaml")["services"]
    for svc in ("core-api", "fiscal-api", "nfse-api", "apuracao-conector"):
        hc = prod[svc]["healthcheck"]
        assert "test" not in hc and "disable" not in hc, svc  # o comando continua o HEALTHCHECK da imagem
        assert "HEALTHCHECK" in _ler(f"services/{svc}/Dockerfile"), svc
        assert hc["timeout"] == "10s" and hc["start_period"] == "60s", svc


def test_esperar_saudavel_aguarda_unhealthy_passageiro_e_desiste_no_prazo(tmp_path):
    funcao = re.search(r"^esperar_saudavel\(\) \{.*?^\}", _ler("deploy/comum.sh"), re.M | re.S).group(0)
    seq = tmp_path / "estados"
    # Cada "docker inspect" devolve o próximo estado da sequência (o último se repete).
    script = ('erro() { echo "ERRO $*" >&2; }\nsleep() { :; }\n'
              'docker() { head -n 1 "$SEQ"; if [[ $(wc -l < "$SEQ") -gt 1 ]]; then sed -i 1d "$SEQ"; fi; }\n'
              + funcao + '\nesperar_saudavel c "$LIMITE"\n')

    def rodar(estados: str, limite: int = 30):  # noqa: ANN202
        seq.write_bytes((estados.replace(" ", "\n") + "\n").encode())
        return _rodar_bash(script, {"SEQ": seq.as_posix(), "LIMITE": str(limite)})

    assert rodar("starting unhealthy unhealthy healthy").returncode == 0  # voltou a responder: segue
    r = rodar("starting exited")
    assert r.returncode == 1 and b"estado exited" in r.stderr  # parado é definitivo
    r = rodar("unhealthy", limite=9)
    assert r.returncode == 1 and b"(estado: unhealthy)" in r.stderr


def test_implantar_grava_o_historico_mesmo_interrompida_e_o_rollback_o_segue(tmp_path):
    """Ensaio de 04/12: o "compose up" falhou (nfse-api "unhealthy"), o set -e encerrou o implantar.sh antes do
    histórico, e o rollback.sh sem --registro apontou o registro de uma implantação ANTERIOR."""
    impl = _ler("deploy/implantar.sh")
    i_trap, i_up = impl.index("trap interrompida EXIT"), impl.index("if ! dc up -d --no-build; then")
    assert impl.index('install -d -m 700 "$ESTADO_DIR"') < i_trap < impl.index("dc run --rm --no-deps") < i_up
    assert not re.search(r"^\s*dc up -d --no-build\s*$", impl, re.M)  # falha do up não encerra sem saúde e histórico
    assert impl.count("historico-implantacoes.tsv") == 1  # só pelo gravar_historico
    assert impl.index("HISTORICO_GRAVADO=false") < i_trap
    funcs = "\n".join(re.search(rf"^{f}\(\) \{{.*?^\}}", impl, re.M | re.S).group(0)
                      for f in ("gravar_historico", "interrompida"))
    hist = tmp_path / "historico-implantacoes.tsv"
    hist.write_bytes(b"2026-12-01T10:00:00+00:00\tnenhuma\tvelha\tok\t20261201T100000Z-antes-velha.tsv\n")
    r = _rodar_bash("set -euo pipefail\nerro() { echo \"ERRO $*\" >&2; }\n"
                    "VERSAO_ATUAL=velha; VERSAO_NOVA=nova; REGISTRO_ANTES=/x/20261204T120000Z-antes-nova.tsv\n"
                    "HISTORICO_GRAVADO=false\n"
                    + funcs + "\ntrap interrompida EXIT\nfalse\necho NAO_CHEGA\n",
                    {"ESTADO_DIR": tmp_path.as_posix()})
    assert r.returncode == 1 and b"NAO_CHEGA" not in r.stdout and b"INTERROMPIDA" in r.stderr
    ultima = hist.read_bytes().decode().splitlines()[-1].split("\t")
    assert ultima[1:] == ["velha", "nova", "INTERROMPIDA", "20261204T120000Z-antes-nova.tsv"]
    linha = re.search(r'^\s*(REG="\$\(awk .*historico-implantacoes\.tsv"\)")$', _ler("deploy/rollback.sh"), re.M).group(1)
    r = _rodar_bash(linha + '\necho "$REG"\n', {"ESTADO_DIR": tmp_path.as_posix()})
    assert r.stdout.decode().strip() == "20261204T120000Z-antes-nova.tsv"  # o "antes" DESTA implantação


def test_restaurar_recusa_com_clareza_registro_sem_servicos():
    """Registro "antes" da primeira instalação: recusa explícita, não "bad array subscript" (ensaio de 04/12)."""
    v = _ler("deploy/versoes.sh")
    guarda = v.index('[[ ${#ID[@]} -gt 0 ]] || morrer "o registro')
    assert v.index("done < \"$reg\"") < guarda < v.index('mapfile -t escolhidos < <(printf')


# ------------------------------------------------------------------------------------------- conector: chave atual
def test_chave_atual_padrao_e_a_primeira_do_arquivo(monkeypatch):
    import base64

    from apuracao_conector.settings import ConectorSettings

    k = lambda b: base64.b64encode(bytes([b]) * 32).decode()  # noqa: E731
    monkeypatch.delenv("APURACAO_COFRE_CHAVE_ATUAL", raising=False)
    monkeypatch.setenv("APURACAO_COFRE_CHAVES", f"k2:{k(2)},k1:{k(1)}")
    monkeypatch.setenv("INTERNAL_KEY_CORE_TO_APURACAO", K_CORE)
    monkeypatch.setenv("APP_ENV", "production")
    assert ConectorSettings.from_env().chave_atual == "k2"
    monkeypatch.setenv("APURACAO_COFRE_CHAVE_ATUAL", "k1")  # variável explícita continua valendo
    assert ConectorSettings.from_env().chave_atual == "k1"


def _conector(chaves: dict, gov=None, atual: str | None = None) -> TestClient:  # noqa: ANN001
    from apuracao_conector.app import create_app
    from apuracao_conector.settings import ESCOPOS_CORE, ESCOPOS_WORKER, ConectorSettings

    return TestClient(create_app(ConectorSettings(
        chaves_cofre=chaves, chave_atual=atual or next(iter(chaves), None), app_env="test", simulado_habilitado=True,
        internal_clients={"core-api": (K_CORE, set(ESCOPOS_CORE)), "fiscal-worker": (K_WORKER, set(ESCOPOS_WORKER))}),
        governo_cbs=gov))


def test_rota_verificar_so_abre_o_envelope_e_exige_o_core():
    from ctrl_common.service_auth import service_headers

    k1, k2 = os.urandom(32), os.urandom(32)
    velho = _conector({"k1": k1})
    dono = {"company_id": "00000000-0000-4000-8000-0000000000a1", "orgao": "CBS", "ambiente": "production",
            "cnpj_raiz": "11222333"}
    core, worker = service_headers("core-api", K_CORE), service_headers("fiscal-worker", K_WORKER)
    env = velho.post("/internal/v1/credenciais/cifrar", headers=core,
                     json={**dono, "client_id": CID, "client_secret": SEGREDO}).json()
    r = velho.post("/internal/v1/credenciais/verificar", headers=core, json={**dono, "envelope": env["envelope"]})
    assert r.status_code == 200 and r.json() == {"abre": True, "kid": "k1", "chave_atual": "k1",
                                                 "precisa_recifrar": False, "impressao": env["impressao"]}
    assert CID not in r.text and SEGREDO not in r.text
    assert velho.post("/internal/v1/credenciais/verificar", headers=worker,
                      json={**dono, "envelope": env["envelope"]}).status_code == 403
    novo = _conector({"k2": k2, "k1": k1})  # chave nova na frente: abre e pede recifrar
    d = novo.post("/internal/v1/credenciais/verificar", headers=core, json={**dono, "envelope": env["envelope"]}).json()
    assert d["precisa_recifrar"] is True and d["chave_atual"] == "k2"
    outro_dono = {**dono, "cnpj_raiz": "44555666"}
    assert novo.post("/internal/v1/credenciais/verificar", headers=core,
                     json={**outro_dono, "envelope": env["envelope"]}).status_code == 422
    assert _conector({"k2": k2}).post("/internal/v1/credenciais/verificar", headers=core,
                                      json={**dono, "envelope": env["envelope"]}).status_code == 422
    sem = _conector({})
    assert sem.post("/internal/v1/credenciais/verificar", headers=core,
                    json={**dono, "envelope": env["envelope"]}).status_code == 503
    # produção: verificar não depende do provedor real (que segue bloqueado) e não chama órgão nenhum
    assert sem.get("/ready").status_code == 503 and sem.get("/health").status_code == 200


# ------------------------------------------------------------------------------------------- core: verificar/recifrar
def test_verificar_e_recifrar_trocam_a_chave_sem_perder_credencial_nem_validacao(ap, caplog):
    from core_api import apuracao_cofre
    from core_api.models import ApuracaoModulo, AuditEvent
    from ctrl_common.service_auth import service_headers

    st = ap["stack"]
    k1 = os.urandom(32)
    st.core_app.state.ctx.apuracao_http = _conector({"k1": k1}, gov=ap["gov"])  # chave conhecida pelo teste
    _pronto(ap)
    teste = st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial/testar", headers=ap["ha"])
    assert teste.status_code == 200 and teste.json()["resultado"] == "VALIDADA", teste.text
    h = service_headers("core-api", K_CORE)
    with st.core_sessions() as s:
        linhas = apuracao_cofre.verificar(s, st.core_app.state.ctx.apuracao_http, h)
    assert [(x.orgao, x.ambiente, x.kid, x.resultado) for x in linhas] == [("CBS", "mock", "k1", "OK")]

    # troca de chave: nova na frente, antiga ainda no arquivo
    k2 = os.urandom(32)
    novo = _conector({"k2": k2, "k1": k1}, gov=ap["gov"])
    st.core_app.state.ctx.apuracao_http = novo
    with st.core_sessions() as s:
        assert [x.resultado for x in apuracao_cofre.verificar(s, novo, h)] == ["RECIFRAR"]
        feitas = apuracao_cofre.recifrar(s, novo, h, st.clock.now)
    assert [(x.kid, x.resultado) for x in feitas] == [("k2", "OK")]
    with st.core_sessions() as s:
        m = s.query(ApuracaoModulo).filter_by(company_id=ap["a"], orgao="CBS", ambiente="mock").one()
        assert m.credencial_kid == "k2"
        aud = [(e.action, e.actor_type, e.details) for e in s.query(AuditEvent).all()
               if e.action == "apuracao.credencial_recifrada"]
    assert len(aud) == 1 and aud[0][1] == "system" and aud[0][2]["kid_de"] == "k1" and aud[0][2]["kid_para"] == "k2"
    cred = _mod(_cfg(ap), "CBS", "mock")["credencial"]
    assert cred["kid"] == "k2" and cred["validacao"]["resultado"] == "VALIDADA"  # mesma credencial: validação mantida

    # chave antiga aposentada: tudo continua abrindo (e o teste de conexão continua funcionando)
    so_nova = _conector({"k2": k2}, gov=ap["gov"])
    st.core_app.state.ctx.apuracao_http = so_nova
    with st.core_sessions() as s:
        assert [x.resultado for x in apuracao_cofre.verificar(s, so_nova, h)] == ["OK"]
    assert st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial/testar",
                        headers=ap["ha"]).json()["resultado"] == "VALIDADA"

    # chave perdida (conector com outra chave): não abre, nada é alterado e nada vaza
    perdida = _conector({"k9": os.urandom(32)})
    with st.core_sessions() as s:
        linhas = apuracao_cofre.verificar(s, perdida, h)
        assert [x.resultado for x in linhas] == ["NAO_ABRE"]
        assert [x.resultado for x in apuracao_cofre.recifrar(s, perdida, h, st.clock.now)] == ["NAO_ABRE"]
    texto = " ".join(x.texto() for x in linhas) + caplog.text
    assert CID not in texto and SEGREDO not in texto


def test_cofre_sem_chave_bloqueia_so_o_que_precisa_e_preserva_o_cadastro(ap):
    st = ap["stack"]
    _pronto(ap)
    url = f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial"
    antes = _mod(_cfg(ap), "CBS", "mock")["credencial"]
    st.core_app.state.ctx.apuracao_http = _conector({})  # conector no ar, cofre sem chave
    cfg = _cfg(ap)
    assert cfg["conector"] == {"configurado": True, "disponivel": True, "cofre_disponivel": False}
    m = _mod(cfg, "CBS", "mock")
    assert {"code": "COFRE_INDISPONIVEL", "escopo": "instalacao"}.items() <= next(
        b for b in m["bloqueios"] if b["code"] == "COFRE_INDISPONIVEL").items()
    assert m["credencial"]["impressao"] == antes["impressao"]  # cadastro preservado
    r = st.core.put(url, headers=ap["ha"], json={"client_id": "x", "client_secret": "y",
                                                 "confirmation_cnpj_raiz": ap["raiz"]})
    assert r.status_code == 503 and r.json()["code"] == "APURACAO_COFRE_INDISPONIVEL"
    assert _mod(_cfg(ap), "CBS", "mock")["credencial"]["impressao"] == antes["impressao"]
    # nome/validade e remoção não dependem do conector
    v = _mod(_cfg(ap), "CBS", "mock")["version"]
    assert st.core.patch(url, headers=ap["ha"], json={"nome": "Renomeada", "version": v}).status_code == 200
    assert _mod(_cfg(ap), "CBS", "mock")["credencial"]["nome"] == "Renomeada"
    assert st.core.delete(url, headers=ap["ha"]).status_code == 200


def test_conector_fora_do_ar_nao_derruba_o_core(ap):
    st = ap["stack"]
    _credencial(ap)
    st.core_app.state.ctx.apuracao_http = httpx.Client(base_url="http://127.0.0.1:9", timeout=0.5)
    cfg = _cfg(ap)
    assert cfg["conector"]["disponivel"] is False
    m = _mod(cfg, "CBS", "mock")
    assert [b for b in m["bloqueios"] if b["code"] == "CONECTOR_INDISPONIVEL"][0]["escopo"] == "instalacao"
    assert m["credencial"]["presente"] is True
    r = st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial/testar", headers=ap["ha"])
    assert r.status_code == 503 and r.json()["code"] == "APURACAO_CONECTOR_INDISPONIVEL"
    assert st.core.get(f"{P}/auth/me", headers=ap["ha"]).status_code == 200  # o resto do core segue normal
    assert json.dumps(cfg).count(SEGREDO) == 0


@pytest.mark.parametrize("ambiente", ["restricted", "production"])
def test_real_bloqueado_nao_testa_mas_guarda_a_credencial(ap, ambiente):
    """Salvar só cifra e guarda (sem chamar o órgão); testar mostra o motivo; o cadastro continua."""
    st, gov = ap["stack"], ap["gov"]
    m = _mod(_credencial(ap, ambiente), "CBS", ambiente)
    assert m["credencial"]["presente"] is True
    assert any(b["code"] == "CONEXAO_REAL_DESATIVADA" and b["escopo"] == "workspace" for b in m["bloqueios"])
    t = st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/{ambiente}/credencial/testar", headers=ap["ha"])
    assert t.status_code == 409 and t.json()["code"] == "CONEXAO_REAL_DESATIVADA"
    assert _ativar_real(ap, ambiente).status_code == 200
    m = _mod(_cfg(ap), "CBS", ambiente)
    esperado = ("CONTRATO_NAO_CONFIRMADO", "orgao") if ambiente == "restricted" else \
        ("REAL_DESLIGADO_NA_INSTALACAO", "instalacao")
    assert any((b["code"], b["escopo"]) == esperado for b in m["bloqueios"])
    t = st.core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/{ambiente}/credencial/testar", headers=ap["ha"])
    assert t.status_code == 409 and t.json()["code"] == "TESTE_BLOQUEADO" and t.json()["errors"]
    assert gov.chamadas["token"] == 0 and gov.chamadas["solicitar"] == 0
    assert _mod(_cfg(ap), "CBS", ambiente)["credencial"]["presente"] is True
