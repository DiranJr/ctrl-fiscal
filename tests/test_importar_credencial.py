"""Importador local da credencial CBS (scripts/importar_credencial_cbs.py).

Credenciais e empresas FICTÍCIAS. O fluxo completo roda contra o core e o conector REAIS em processo (mesma rota de
cadastro da tela) com o governo SIMULADO contando chamadas: cadastrar não pode autenticar nem consultar o órgão.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from conftest import ORIGIN, cnpj
from test_apuracao import (  # noqa: F401  (fixtures)
    CID,
    SEGREDO,
    P,
    _cfg,
    _mod,
    ap,
    clock,
)

RAIZ_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "importar_credencial_cbs.py"
_spec = importlib.util.spec_from_file_location("importar_credencial_cbs", RAIZ_SCRIPT)
imp = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = imp
_spec.loader.exec_module(imp)

SENHA = "senha-forte-123"


def _arquivo(tmp_path: Path, **troca: str) -> Path:
    valores = {"FORMATO": imp.FORMATO, "WORKSPACE_CNPJ": cnpj("334445550001"), "WORKSPACE_NOME": "Matriz Fictícia",
               "CNPJ_RAIZ": "33444555", "AMBIENTE": "mock", "CREDENCIAL_NOME": "Integração CTRL (fictícia)",
               "CREDENCIAL_VALIDADE": "", "CLIENT_ID": CID, "CLIENT_SECRET": SEGREDO}
    valores.update(troca)
    texto = "﻿# modelo preenchido (fictício)\r\n" + "".join(
        f"{k}={v}\r\n" for k, v in valores.items() if v is not None)
    p = tmp_path / "credencial-cbs.txt"
    p.write_bytes(texto.encode("utf-8"))
    return p


class _Http:
    """Adaptador: o importador fala com o core REAL pelo TestClient (cookies da sessão incluídos)."""

    def __init__(self, stack) -> None:  # noqa: ANN001
        self.stack, self.chamadas = stack, []

    def __call__(self, metodo, caminho, corpo=None, token=None, cabecalhos=None):  # noqa: ANN001, ANN204
        h = {"Origin": ORIGIN, **(cabecalhos or {})}
        if token:
            h["Authorization"] = "Bearer " + token
        self.chamadas.append((metodo, caminho))
        r = self.stack.core.request(metodo, caminho, json=corpo, headers=h)
        try:
            d = r.json()
        except ValueError:
            d = {}
        return r.status_code, d if isinstance(d, dict) else {}


def _importar(ap, tmp_path, email="adm@ex.com", aplicar=True, substituir=False, confirmacao=None, **troca):  # noqa: ANN001, ANN003, ANN202
    pedido = imp.ler_arquivo(_arquivo(tmp_path, **troca))
    http, linhas = _Http(ap["stack"]), []
    try:
        r = imp.importar(http, pedido, email, SENHA, aplicar=aplicar, substituir=substituir,
                         confirmar=lambda _: confirmacao or pedido.cnpj_raiz, saida=linhas.append)
        return r, http, "\n".join(linhas), None
    except imp.Falha as f:
        return None, http, "\n".join(linhas), f


def _sem_segredo(*textos: str) -> None:
    for t in textos:
        assert CID not in t and SEGREDO not in t and SENHA not in t and "envelope" not in t.lower()


# ------------------------------------------------------------------------------------------- arquivo
def test_modelo_tem_exatamente_os_campos_do_importador(tmp_path):
    destino = tmp_path / "pasta" / "credencial-cbs.txt"
    imp.criar_modelo(destino)
    chaves = [ln.split("=", 1)[0] for ln in destino.read_text(encoding="utf-8").splitlines()
              if ln.strip() and not ln.startswith("#")]
    assert tuple(chaves) == imp.CAMPOS
    texto = destino.read_text(encoding="utf-8")
    assert all(f"{c}=\n" in texto or f"{c}=\r\n" in texto for c in imp.CAMPOS if c != "FORMATO")  # tudo vazio
    with pytest.raises(imp.Falha):  # nunca sobrescreve (pode já estar preenchido)
        imp.criar_modelo(destino)
    with pytest.raises(imp.Falha) as e:  # modelo vazio não passa na leitura
        imp.ler_arquivo(destino)
    assert e.value.saida == 2 and "CLIENT_ID" in str(e.value)


@pytest.mark.parametrize("troca, trecho", [
    ({"FORMATO": "outro/1"}, "FORMATO"),
    ({"WORKSPACE_CNPJ": "33.444.555/0001-00"}, "WORKSPACE_CNPJ"),
    ({"CNPJ_RAIZ": "99999999"}, "raiz"),
    ({"AMBIENTE": "producao"}, "AMBIENTE"),
    ({"CREDENCIAL_VALIDADE": "31/12/2027"}, "AAAA-MM-DD"),
    ({"CLIENT_ID": "x" * 201}, "CLIENT_ID"),
    ({"CLIENT_SECRET": "abc def"}, "CLIENT_SECRET"),
    ({"CLIENT_SECRET": CID}, "iguais"),
    ({"CLIENT_SECRET": None}, "ausentes"),
])
def test_arquivo_invalido_recusa_sem_repetir_valores(tmp_path, troca, trecho):
    with pytest.raises(imp.Falha) as e:
        imp.ler_arquivo(_arquivo(tmp_path, **troca))
    assert e.value.saida == 2 and trecho in str(e.value)
    _sem_segredo(str(e.value))


def test_arquivo_chave_desconhecida_ou_repetida(tmp_path):
    p = _arquivo(tmp_path)
    p.write_bytes(p.read_bytes() + b"SENHA_EXTRA=nao\r\n")
    with pytest.raises(imp.Falha, match="desconhecida"):
        imp.ler_arquivo(p)
    p = _arquivo(tmp_path)
    p.write_bytes(p.read_bytes() + f"CLIENT_SECRET={SEGREDO}\r\n".encode())
    with pytest.raises(imp.Falha, match="mais de uma vez") as e:
        imp.ler_arquivo(p)
    _sem_segredo(str(e.value))


def test_valor_com_igual_e_espacos_nas_pontas(tmp_path):
    p = imp.ler_arquivo(_arquivo(tmp_path, CLIENT_SECRET="  abc=def==  "))
    assert p.client_secret == "abc=def==" and "abc" not in repr(p)


def test_arquivo_dentro_de_repositorio_ou_pacotes_e_recusado(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "x").mkdir()
    alvo = _arquivo(repo / "x")
    with pytest.raises(imp.Falha, match="repositório Git"):
        imp.ler_arquivo(alvo)
    with pytest.raises(imp.Falha, match="repositório Git"):
        imp.criar_modelo(repo / "novo.txt")
    pac = tmp_path / "pacotes"
    pac.mkdir()
    with pytest.raises(imp.Falha, match="pacotes"):
        imp.ler_arquivo(_arquivo(pac))


# ------------------------------------------------------------------------------------------- fluxo completo
def test_previa_confere_tudo_e_nao_envia_a_credencial(ap, tmp_path):
    r, http, saida, falha = _importar(ap, tmp_path, aplicar=False)
    assert falha is None and r["previa"] and "PRÉVIA" in saida
    assert not any(m == "PUT" for m, _ in http.chamadas)
    assert not _mod(_cfg(ap), "CBS", "mock")["credencial"]["presente"]
    _sem_segredo(saida)


def test_importa_pela_rota_da_tela_sem_chamar_o_orgao(ap, tmp_path):
    from core_api.models import AuditEvent, RefreshSession

    gov = ap["gov"]
    validade = (ap["stack"].clock.now().date() + timedelta(days=300)).isoformat()
    r, http, saida, falha = _importar(ap, tmp_path, CREDENCIAL_VALIDADE=validade)
    assert falha is None, falha
    cred = _mod(_cfg(ap), "CBS", "mock")["credencial"]
    assert cred["presente"] and cred["raiz"] == ap["raiz"] and cred["validacao"] is None  # cadastrada, não validada
    assert cred["nome"] == "Integração CTRL (fictícia)" and cred["validade"]["validade"] == validade
    assert r["impressao"] == cred["impressao"] == hashlib.sha256(CID.encode()).hexdigest()[:12]
    # cadastrar não autentica nem consulta: zero chamadas ao governo (simulado)
    assert gov.chamadas["token"] == 0 and gov.chamadas["solicitar"] == 0
    assert ("PUT", f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial") in http.chamadas
    with ap["stack"].core_sessions() as s:
        acoes = [e.action for e in s.query(AuditEvent).all()]
        assert "apuracao.credencial_cadastrada" in acoes
        detalhes = json.dumps([e.details for e in s.query(AuditEvent).all()], default=str)
        # a sessão aberta pelo importador foi encerrada no fim
        assert s.query(RefreshSession).filter(RefreshSession.revoked_at.isnot(None)).count() >= 1
    _sem_segredo(saida, detalhes)
    # o envelope guardado abre no conector: o teste de conexão (ação separada, governo simulado) autentica
    t = ap["stack"].core.post(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/mock/credencial/testar",
                              headers=ap["ha"])
    assert t.status_code == 200, t.text
    assert gov.chamadas["token"] == 1


@pytest.mark.parametrize("email, troca, trecho", [
    ("adm@ex.com", {"WORKSPACE_NOME": "Outra Fictícia"}, "WORKSPACE_NOME não confere"),
    ("adm@ex.com", {"WORKSPACE_CNPJ": cnpj("667778880001"), "CNPJ_RAIZ": "66777888"}, "não tem acesso"),
    ("leitor@ex.com", {}, "admin e apuracao_config"),
])
def test_conferencia_recusa_antes_de_enviar(ap, tmp_path, email, troca, trecho):
    r, http, saida, falha = _importar(ap, tmp_path, email=email, **troca)
    assert r is None and falha.saida == 3 and trecho in str(falha)
    assert not any(m == "PUT" for m, _ in http.chamadas)
    assert not _mod(_cfg(ap), "CBS", "mock")["credencial"]["presente"]


def test_confirmacao_errada_nao_envia(ap, tmp_path):
    r, http, _, falha = _importar(ap, tmp_path, confirmacao="00000000")
    assert falha.saida == 3 and not any(m == "PUT" for m, _ in http.chamadas)


def test_login_errado_e_cofre_sem_chave(ap, tmp_path):
    pedido = imp.ler_arquivo(_arquivo(tmp_path))
    with pytest.raises(imp.Falha, match="Login recusado"):
        imp.importar(_Http(ap["stack"]), pedido, "adm@ex.com", "senha-errada", aplicar=True, substituir=False,
                     confirmar=lambda _: "33444555", saida=lambda _: None)
    ap["stack"].core_app.state.ctx.apuracao_http = None  # conector não configurado nesta instalação
    r, http, _, falha = _importar(ap, tmp_path)
    assert falha.saida == 3 and "Conector" in str(falha) and not any(m == "PUT" for m, _ in http.chamadas)


def test_substituir_exige_opcao_explicita(ap, tmp_path):
    assert _importar(ap, tmp_path)[3] is None
    antes = _mod(_cfg(ap), "CBS", "mock")["credencial"]
    r, http, saida, falha = _importar(ap, tmp_path, CLIENT_ID="cliente-ficticio-02",
                                      CLIENT_SECRET="segredo-ficticio-nao-real-77b1")
    assert falha.saida == 3 and "--substituir" in str(falha) and "CADASTRADA" in saida
    assert _mod(_cfg(ap), "CBS", "mock")["credencial"]["impressao"] == antes["impressao"]
    r, _, _, falha = _importar(ap, tmp_path, substituir=True, CLIENT_ID="cliente-ficticio-02",
                               CLIENT_SECRET="segredo-ficticio-nao-real-77b1")
    assert falha is None and r["impressao"] == hashlib.sha256(b"cliente-ficticio-02").hexdigest()[:12]


def test_main_completo_apaga_o_arquivo_e_nao_imprime_segredos(ap, tmp_path, monkeypatch, capsys):
    arq = _arquivo(tmp_path)
    monkeypatch.setattr(imp, "Http", lambda url, ca=None: _Http(ap["stack"]))
    monkeypatch.setattr(imp.getpass, "getpass", lambda _: SENHA)
    monkeypatch.setattr("builtins.input", lambda _: "33444555")
    rc = imp.main([str(arq), "--url", "https://fiscal.exemplo.com.br", "--email", "adm@ex.com", "--aplicar",
                   "--apagar-ao-concluir"])
    out = capsys.readouterr()
    assert rc == 0, out.err
    assert not arq.exists() and "Arquivo apagado" in out.out and "CADASTRADA" in out.out
    _sem_segredo(out.out, out.err)


# ------------------------------------------------------------------------------------------- HTTP real (urllib)
class _Servidor(BaseHTTPRequestHandler):
    recebidos: list = []

    def log_message(self, *a):  # noqa: ANN002
        pass

    def do_POST(self):  # noqa: N802
        corpo = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _Servidor.recebidos.append((self.path, dict(self.headers), corpo))
        if self.path.endswith("/desvio"):
            self.send_response(307)
            self.send_header("Location", "http://127.0.0.1:1/roubar")
            self.end_headers()
            return
        d = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(d)))
        self.end_headers()
        self.wfile.write(d)


def test_http_urllib_origem_bearer_e_sem_redirecionamento():
    srv = HTTPServer(("127.0.0.1", 0), _Servidor)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        h = imp.Http(url)
        assert h("POST", "/api/x", {"a": 1}, token="tok-ficticio") == (200, {"ok": True})
        caminho, cab, corpo = _Servidor.recebidos[-1]
        assert cab["Origin"] == url and cab["Authorization"] == "Bearer tok-ficticio" and json.loads(corpo) == {"a": 1}
        st, _ = h("POST", "/api/desvio", {"segredo": "nao-segue"})
        assert st == 307 and all(not p.endswith("/roubar") for p, _, _ in _Servidor.recebidos)  # 3xx nunca é seguido
    finally:
        srv.shutdown()
    for ruim in ("http://fiscal.exemplo.com.br", "https://fiscal.exemplo.com.br/api", "https://u:s@fiscal.exemplo.com.br"):
        with pytest.raises(imp.Falha):
            imp.Http(ruim)
