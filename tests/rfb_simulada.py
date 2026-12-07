"""Receita Federal SIMULADA por HTTP (só testes e ensaio): o contrato PUBLICADO da Apuração CBS v2 + Receita Integra.

Fala HTTP de verdade (mesmos métodos, caminhos, cabeçalhos, corpos e códigos dos documentos), sobre o governo
simulado do conector (cota de 4 por API/dia, 2 tokens por hora, tíquetes que concluem sozinhos, cursor do servidor,
URL assinada de 48 h). Confere o que o cliente envia, como o servidor real recusaria:
- POST /token: x-www-form-urlencoded, HTTP Basic (client_id:client_secret), grant_type=client_credentials e nada
  mais no corpo (credencial no corpo ou na URL = 400);
- POST /apuracao-cbs/v2/{api}/{cnpj}: Bearer, JSON {"urlRetorno": ""};
- GET /apuracao-cbs/v2/situacao/{tiquete} e /download/{tiquete}: Bearer;
- GET na URL assinada: SEM Authorization (como o S3, que recusa dois mecanismos de autenticação).
Não é o governo: nada aqui prova o comportamento real, só o que os documentos descrevem.

Dois usos:
- testes: ReceitaSimulada(governo).transporte() -> httpx.MockTransport;
- ensaio (container): python rfb_simulada.py --porta 8443 --cert c.pem --chave k.pem --credencial ID:SEGREDO:RAIZ
  (dados FICTÍCIOS; registros de débitos e créditos de exemplo incluídos).
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from apuracao_conector.modulos.base import ErroOrgao, ResultadoIncerto

HOST_API = "api.receitafederal.gov.br"
BASE = "/apuracao-cbs/v2"


class ReceitaSimulada:
    def __init__(self, governo, host_arquivos: str = "arquivos.receitafederal.gov.br") -> None:  # noqa: ANN001
        self.gov = governo
        self.gov.host_arquivos = host_arquivos
        self.host_arquivos = host_arquivos
        self.requisicoes: list[dict] = []  # método, host, caminho, cabeçalhos (minúsculos), corpo
        self.tokens_emitidos: list[str] = []
        self.inalcancavel = False  # simula falha de conexão (nada chega)
        self.atraso_token = 0.0  # segundos (testes de concorrência)
        self.redirecionar_arquivo = False
        self.link_extra: dict = {}  # sobrescreve campos da resposta do /download (testes)
        self.tea: int | None = None  # sobrescreve tEASegundos
        # respostas forçadas da situação, na ordem: (status, dict JSON | bytes sem JSON, como um gateway)
        self.situacao_forcada: list[tuple[int, dict | bytes]] = []
        self.transformar_arquivo = None  # função dict -> dict aplicada ao JSON do arquivo baixado
        self._trava = threading.Lock()

    # ------------------------------------------------------------------ HTTP genérico
    def tratar(self, metodo: str, url: str, cab: dict[str, str], corpo: bytes) -> tuple[int, dict, bytes]:
        u = urlsplit(url)
        with self._trava:
            self.requisicoes.append({"metodo": metodo, "host": u.hostname, "caminho": u.path, "query": u.query,
                                     "cabecalhos": dict(cab), "corpo": corpo})
        if u.hostname == HOST_API and u.path == "/token":
            return self._token(metodo, cab, corpo, u.query)
        if u.hostname == HOST_API and u.path.startswith(BASE + "/"):
            return self._api(metodo, u.path[len(BASE) + 1:], cab, corpo)
        if u.hostname == self.host_arquivos:
            return self._arquivo(metodo, url, cab)
        return _json(404, {"codigoErro": "NAO_ENCONTRADO", "mensagemErro": "recurso inexistente"})

    def _token(self, metodo: str, cab: dict, corpo: bytes, query: str) -> tuple[int, dict, bytes]:
        if self.atraso_token:
            time.sleep(self.atraso_token)
        if metodo != "POST":
            return _json(405, {"error": "invalid_request", "error_description": "use POST"})
        if not cab.get("content-type", "").startswith("application/x-www-form-urlencoded") or query:
            return _json(400, {"error": "invalid_request", "error_description": "formato do pedido"})
        campos = parse_qs(corpo.decode("ascii", "replace"), keep_blank_values=True)
        if campos != {"grant_type": ["client_credentials"]}:
            return _json(400, {"error": "unsupported_grant_type" if "grant_type" in campos and len(campos) == 1
                               else "invalid_request", "error_description": "corpo do pedido"})
        auth = cab.get("authorization", "")
        if not auth.startswith("Basic "):
            return _json(401, {"error": "invalid_client", "error_description": "autenticação do cliente ausente"})
        try:
            cid, _, segredo = base64.b64decode(auth[6:], validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return _json(401, {"error": "invalid_client", "error_description": "autenticação do cliente inválida"})
        try:
            r = self.gov.token(cid, segredo)
        except ErroOrgao as e:
            return _json(e.status, {"error": "invalid_client" if e.status == 401 else e.codigo.lower(),
                                    "error_description": e.mensagem})
        with self._trava:
            self.tokens_emitidos.append(r["access_token"])
        return _json(200, {"expires_in": r["expires_in"], "token_type": "bearer", "access_token": r["access_token"]})

    def _api(self, metodo: str, resto: str, cab: dict, corpo: bytes) -> tuple[int, dict, bytes]:
        auth = cab.get("authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        try:
            m = re.fullmatch(r"(debitos|creditos|pagamentos|recolhimentos)/([0-9]{8})", resto)
            if m and metodo == "POST":
                try:
                    d = json.loads(corpo or b"null")
                except ValueError:
                    d = None
                if d != {"urlRetorno": ""} or not cab.get("content-type", "").startswith("application/json"):
                    return _json(400, {"codigoErro": "REQUISICAO_INVALIDA", "mensagemErro": "corpo da requisição inválido"})
                r = self.gov.solicitar(token, m.group(1), m.group(2))
                if self.tea is not None:
                    r["tEASegundos"] = self.tea
                return _json(201, r)
            m = re.fullmatch(r"situacao/([A-Za-z0-9._-]+)", resto)
            if m and metodo == "GET" and self.situacao_forcada:
                st, corpo_forcado = self.situacao_forcada.pop(0)
                if isinstance(corpo_forcado, bytes):
                    return st, {"content-type": "text/html"}, corpo_forcado
                return _json(st, corpo_forcado)
            if m and metodo == "GET":
                r = self.gov.situacao(token, m.group(1))
                r.pop("tiqueteSolicitacao", None)
                return _json(200, r)
            m = re.fullmatch(r"download/([A-Za-z0-9._-]+)", resto)
            if m and metodo == "GET":
                return _json(200, {**self.gov.link(token, m.group(1)), **self.link_extra})
        except ResultadoIncerto:
            raise TimeoutError("a Receita simulada recebeu o pedido e não respondeu") from None
        except ErroOrgao as e:
            return _json(e.status, {"codigoErro": e.codigo, "mensagemErro": e.mensagem})
        return _json(404, {"codigoErro": "NAO_ENCONTRADO", "mensagemErro": "recurso inexistente"})

    def _arquivo(self, metodo: str, url: str, cab: dict) -> tuple[int, dict, bytes]:
        if metodo != "GET":
            return 405, {}, b""
        if "authorization" in cab:
            return 400, {"content-type": "application/xml"}, b"<Error><Code>InvalidArgument</Code></Error>"
        if self.redirecionar_arquivo:
            return 302, {"location": "https://outro.exemplo.invalid/roubado"}, b""
        try:
            dados = self.gov.buscar_url(url)
            if self.transformar_arquivo is not None:
                dados = json.dumps(self.transformar_arquivo(json.loads(dados))).encode()
            return 200, {"content-type": "application/json"}, dados
        except ErroOrgao:
            return 403, {"content-type": "application/xml"}, b"<Error><Code>AccessDenied</Code></Error>"

    # ------------------------------------------------------------------ adaptadores
    def transporte(self) -> httpx.MockTransport:
        def h(req: httpx.Request) -> httpx.Response:
            if self.inalcancavel:
                raise httpx.ConnectError("sem rota", request=req)
            try:
                st, cab, corpo = self.tratar(req.method, str(req.url), {k.lower(): v for k, v in req.headers.items()},
                                             req.read())
            except TimeoutError:
                raise httpx.ReadTimeout("sem resposta", request=req) from None
            return httpx.Response(st, headers=cab, content=corpo)

        return httpx.MockTransport(h)


def _json(status: int, d: dict) -> tuple[int, dict, bytes]:
    return status, {"content-type": "application/json"}, json.dumps(d, ensure_ascii=False).encode()


# ---------------------------------------------------------------------------------------------- ensaio (HTTPS)
def servir(porta: int, cert: str, chave: str, credenciais: list[str], tea: int) -> None:  # pragma: no cover
    import ssl
    from datetime import datetime, timezone
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from apuracao_conector.modulos.cbs.simulado import GovernoCbsSimulado
    from ctrl_common.clock import SystemClock

    gov = GovernoCbsSimulado(SystemClock(), tea_segundos=tea)
    for c in credenciais:
        cid, segredo, raiz = c.split(":")
        gov.registrar_credencial(cid, segredo, {raiz})
        agora = datetime.now(timezone.utc).isoformat()
        mes = datetime.now(timezone.utc).strftime("%m/%Y")
        gov.incluir(raiz, "debitos", mes, {
            "origem": 0, "documento": 91, "chave": "CHAVE-FICTICIA-ENSAIO-0001", "emissao": agora,
            "registro": agora, "atualizacao": agora, "cbs": {"apurado": 123.45, "saldoDevedor": 23.45,
                                                             "extinto": 100}})
        gov.incluir(raiz, "creditos", mes, {
            "origem": 0, "documento": 91, "chave": "CHAVE-FICTICIA-ENSAIO-0002", "emissao": agora,
            "registro": agora, "atualizacao": agora,
            "cbs": {"apurado": 50, "apropriacao": {"apropriado": 50, "utilizacao": {"utilizado": 10,
                                                                                    "naoUtilizado": {"saldoCredor": 40}}}}})
    rfb = ReceitaSimulada(gov)

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):  # noqa: ANN001, ANN002
            print("rfb-simulada:", self.command, self.path.split("?")[0], flush=True)

        def _tratar(self) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            corpo = self.rfile.read(n) if n else b""
            host = (self.headers.get("Host") or "").split(":")[0]
            try:
                st, cab, saida = rfb.tratar(self.command, f"https://{host}{self.path}",
                                            {k.lower(): v for k, v in self.headers.items()}, corpo)
            except TimeoutError:
                self.close_connection = True
                return
            self.send_response(st)
            for k, v in cab.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(saida)))
            self.end_headers()
            self.wfile.write(saida)

        do_GET = do_POST = do_HEAD = _tratar  # noqa: N815

    srv = ThreadingHTTPServer(("0.0.0.0", porta), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, chave)
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    print(f"rfb-simulada: ouvindo em {porta} (FICTÍCIA)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":  # pragma: no cover
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--porta", type=int, default=8443)
    ap.add_argument("--cert", required=True)
    ap.add_argument("--chave", required=True)
    ap.add_argument("--credencial", action="append", default=[], help="ID:SEGREDO:RAIZ (fictícios)")
    ap.add_argument("--tea", type=int, default=30)
    a = ap.parse_args()
    servir(a.porta, a.cert, a.chave, a.credencial, a.tea)
