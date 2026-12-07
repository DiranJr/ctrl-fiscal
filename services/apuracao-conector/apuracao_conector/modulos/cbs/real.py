"""Provedor REAL da CBS (Receita Federal, APIs assíncronas v2 + Receita Integra).

Só o que o contrato publicado descreve (ver contrato.py), e só quando a instalação liberou o ambiente (produção) e
a saída de rede existe. Cada workspace ainda precisa ativar a conexão real no core: o conector só recebe pedidos
do core (teste de conexão) e do worker (consultas) quando isso já foi conferido lá.

Garantias deste módulo:
- hosts fixos (api.receitafederal.gov.br); a única URL que vem de fora é a urlAssinada do download, aceita só com
  https e host da lista da instalação; nada segue redirecionamento;
- token, credencial e urlAssinada nunca saem deste módulo nem vão para log, erro ou resposta (as exceções do httpx
  são trocadas por mensagens sem URL);
- o Bearer só vai para api.receitafederal.gov.br: o download pela urlAssinada é um GET sem Authorization e sem
  cabeçalhos de autenticação, num cliente HTTP separado;
- toda a saída passa pelo serviço apuracao-saida (proxy CONNECT com lista de hosts); o TLS é de ponta a ponta
  (verificação de certificado e de nome ativas);
- POST de solicitação: falha ANTES de enviar = NaoEnviado (cota intacta); sem resposta DEPOIS de enviar =
  ResultadoIncerto (a cota pode ter sido gasta e o cursor do servidor pode andar: nunca repetir às cegas).
"""
from __future__ import annotations

import logging
import ssl
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

from ..base import ErroOrgao, ModuloBloqueado, NaoEnviado, ResultadoIncerto
from . import contrato
from .token import CacheTokens

log = logging.getLogger("apuracao_conector.cbs")
# O httpx registra cada URL em INFO (e o httpcore detalha em DEBUG): a URL assinada do download é um segredo de 48 h.
# Fixado aqui, e não só em configure_logging, para valer com qualquer LOG_LEVEL e em qualquer forma de inicialização.
for _nome in ("httpx", "httpcore"):
    logging.getLogger(_nome).setLevel(logging.WARNING)
LIMITE_ARQUIVO_BYTES = 32 * 1024 * 1024
LIMITE_RESPOSTA_API_BYTES = 256 * 1024
TEMPOS = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
AGENTE = "CTRL-Fiscal-apuracao/1"
FALHA_ANTES_DE_ENVIAR = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError, httpx.UnsupportedProtocol,
                         httpx.PoolTimeout)


def host_na_lista(host: str, padroes: tuple[str, ...]) -> bool:
    """Igual a um host da lista, ou subdomínio de um padrão "*.dominio" (nunca o próprio domínio do curinga)."""
    h = (host or "").lower().rstrip(".")
    for p in padroes:
        p = p.lower().rstrip(".")
        if p.startswith("*."):
            if h.endswith(p[1:]) and len(h) > len(p) - 1:
                return True
        elif h == p:
            return True
    return False


def _sem_conexao(exc: BaseException, host: str, codigo: str, mensagem: str) -> tuple[str, str]:
    """Falha ANTES do envio: separa certificado não validado (TLS) e recusa do proxy de saída da simples falta de rota
    ou DNS, para o diagnóstico na tela. Nunca inclui URL, cabeçalhos ou o texto da exceção."""
    e: BaseException | None = exc
    for _ in range(10):
        if e is None:
            break
        if isinstance(e, ssl.SSLCertVerificationError):
            return "TLS_NAO_CONFIAVEL", (f"Certificado apresentado por {host} não validado (cadeia não confiável ou "
                                         "nome divergente): nada foi enviado. A verificação TLS nunca é desligada.")
        e = e.__cause__ or e.__context__
    if isinstance(exc, httpx.ProxyError):
        return "SAIDA_RECUSOU", (f"O proxy de saída (apuracao-saida) recusou ou não alcançou {host}: nada foi "
                                 "enviado. Confira a lista de hosts e os logs do apuracao-saida.")
    return codigo, mensagem


def _erro_do_corpo(r: httpx.Response) -> tuple[str, str]:
    """codigoErro/mensagemErro da API (ou error/error_description do OAuth). Nunca o corpo bruto (pode ser HTML)."""
    try:
        d = r.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        return f"HTTP_{r.status_code}", ""
    codigo = d.get("codigoErro") or d.get("error") or f"HTTP_{r.status_code}"
    msg = d.get("mensagemErro") or d.get("error_description") or ""
    return str(codigo)[:60], str(msg)[:300]


def _registrar(oque: str, r: httpx.Response, codigo: str | None = None) -> None:
    """Uma linha por resposta da Receita: operação, status HTTP e código do erro. Nunca URL, tíquete, token,
    credencial nem corpo (o diagnóstico de uma falha depende do status, que o worker também recebe em http_NNN)."""
    if r.status_code in (200, 201):
        log.info("cbs %s: HTTP %s", oque, r.status_code)
    else:
        log.warning("cbs %s: HTTP %s %s", oque, r.status_code, (codigo or "")[:60])


def _json(r: httpx.Response, oque: str) -> dict:
    if len(r.content) > LIMITE_RESPOSTA_API_BYTES:
        raise ErroOrgao(502, "RESPOSTA_GRANDE_DEMAIS", f"Resposta de {oque} acima do esperado.")
    try:
        d = r.json()
    except ValueError:
        d = None
    if not isinstance(d, dict):
        raise ErroOrgao(502, "RESPOSTA_INVALIDA", f"Resposta de {oque} não é o JSON documentado.")
    return d


class ProvedorCbsReal:
    simulado = False

    def __init__(self, ambiente: str, clock, *, habilitados: frozenset[str] = frozenset(),  # noqa: ANN001
                 saida_url: str | None = None, hosts_download: tuple[str, ...] = (),
                 transporte: httpx.BaseTransport | None = None) -> None:
        """transporte: só testes (servidor simulado da Receita). Em produção o tráfego sai pelo proxy saida_url."""
        self.ambiente = ambiente
        self.clock = clock
        self.hosts_download = tuple(hosts_download)
        self._motivos = contrato.bloqueios_reais(ambiente, None, habilitados, bool(saida_url or transporte))
        comum = {"timeout": TEMPOS, "follow_redirects": False, "trust_env": False}
        if transporte is not None:
            self._api = httpx.Client(transport=transporte, headers={"User-Agent": AGENTE}, **comum)
            self._arquivos = httpx.Client(transport=transporte, **comum)
        else:
            self._api = httpx.Client(proxy=saida_url, headers={"User-Agent": AGENTE}, **comum)
            self._arquivos = httpx.Client(proxy=saida_url, **comum)
        self._base = contrato.BASES.get(ambiente)
        self.tokens = CacheTokens(clock, self._pedir_token)

    # ------------------------------------------------------------------ liberação
    def motivos(self, api: str | None = None) -> list[tuple[str, str]]:
        extra = [m for m in contrato.bloqueios_reais(self.ambiente, api, frozenset({self.ambiente}), True)
                 if m[0] == "API_NAO_LIBERADA"]
        return [*self._motivos, *extra]

    def exigir_liberado(self, api: str | None = None) -> None:
        motivos = self.motivos(api)
        if motivos:
            raise ModuloBloqueado(motivos[0][0], [m for _, m in motivos])

    # ------------------------------------------------------------------ token (Receita Integra)
    def _pedir_token(self, cred) -> tuple[str, int]:  # noqa: ANN001
        """POST /token com HTTP Basic (client_id:client_secret) e grant_type=client_credentials, como o exemplo oficial."""
        try:
            r = self._api.post(contrato.TOKEN_URL, data={"grant_type": "client_credentials"},
                               auth=httpx.BasicAuth(cred.client_id, cred.client_secret),
                               headers={"Accept": "application/json"})
        except FALHA_ANTES_DE_ENVIAR as exc:
            raise NaoEnviado(*_sem_conexao(exc, contrato.HOST_API, "RECEITA_INALCANCAVEL", "Sem conexão com a Receita "
                                           "Federal (saída de rede ou DNS): o token não foi pedido.")) from None
        except httpx.HTTPError:
            raise ErroOrgao(504, "TOKEN_SEM_RESPOSTA", "O serviço de token não respondeu a tempo.") from None
        if r.status_code != 200:
            codigo, msg = _erro_do_corpo(r)
            _registrar("token", r, codigo)
            raise ErroOrgao(r.status_code, codigo, msg or "Pedido de token recusado.")
        _registrar("token", r)
        d = _json(r, "token")
        tok, tipo, expira = d.get("access_token"), d.get("token_type"), d.get("expires_in")
        if not isinstance(tok, str) or not tok or (tipo is not None and str(tipo).lower() != "bearer"):
            raise ErroOrgao(502, "TOKEN_RESPOSTA_INVALIDA", "Resposta do /token fora do formato documentado.")
        try:
            expira = int(expira) if expira is not None else contrato.TOKEN_VALIDADE_MIN * 60
        except (TypeError, ValueError):
            expira = contrato.TOKEN_VALIDADE_MIN * 60
        return tok, expira

    # ------------------------------------------------------------------ chamadas à API
    def _get(self, url: str, token: str, oque: str) -> httpx.Response:
        try:
            return self._api.get(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        except FALHA_ANTES_DE_ENVIAR as exc:
            raise ErroOrgao(503, *_sem_conexao(exc, contrato.HOST_API, "RECEITA_INALCANCAVEL",
                                               f"Sem conexão com a Receita Federal ({oque}).")) from None
        except httpx.HTTPError:
            raise ErroOrgao(504, "RECEITA_SEM_RESPOSTA", f"A Receita Federal não respondeu a tempo ({oque}).") from None

    def testar_autenticacao(self, cred) -> dict:  # noqa: ANN001
        """Só obtém (ou reaproveita) o token: não consulta nada e não consome a cota de solicitações."""
        self.exigir_liberado()
        try:
            tok, reaproveitado = self.tokens.obter(cred)
        except NaoEnviado as exc:
            raise ErroOrgao(503, exc.codigo, exc.mensagem) from None
        return {"autenticado": True, "token_reaproveitado": reaproveitado, "token_valido_ate": tok.ate.isoformat(),
                "token_obtido_em": tok.obtido.isoformat()}

    def solicitar(self, cred, api: str, cnpj_raiz: str) -> dict:  # noqa: ANN001
        self.exigir_liberado(api)
        if len(cnpj_raiz) != 8 or not cnpj_raiz.isdigit():
            raise NaoEnviado("RAIZ_INVALIDA", "Raiz do CNPJ inválida: nada foi enviado.")
        url = f"{self._base}/{api}/{cnpj_raiz}"

        def post(token: str) -> dict:
            try:
                r = self._api.post(url, json=contrato.CORPO_SOLICITACAO,
                                   headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
            except FALHA_ANTES_DE_ENVIAR as exc:
                raise NaoEnviado(*_sem_conexao(exc, contrato.HOST_API, "RECEITA_INALCANCAVEL", "Sem conexão com a "
                                               "Receita Federal: a solicitação não foi enviada.")) from None
            except httpx.HTTPError:
                raise ResultadoIncerto("sem resposta depois do envio") from None
            if r.status_code in (200, 201):
                _registrar(f"solicitação de {api}", r)
                try:
                    d = _json(r, "solicitação")
                except ErroOrgao:
                    raise ResultadoIncerto("resposta ilegível depois do envio") from None
                tiq = d.get("tiqueteSolicitacao")
                if not isinstance(tiq, str) or not tiq or len(tiq) > 120:
                    raise ResultadoIncerto("aceito sem tíquete legível")
                tea = d.get("tEASegundos")
                tea = tea if isinstance(tea, int) and tea >= 0 else None  # -1 = sem estimativa
                return {"tiqueteSolicitacao": tiq, "tEASegundos": tea}
            codigo, msg = _erro_do_corpo(r)
            _registrar(f"solicitação de {api}", r, codigo)
            raise ErroOrgao(r.status_code, codigo, msg)

        try:
            tok, reaproveitado = self.tokens.obter(cred)
        except ErroOrgao as exc:  # sem token, a solicitação nunca saiu: cota intacta
            raise NaoEnviado(exc.codigo, "Token não obtido: a solicitação não foi enviada. " + exc.mensagem,
                             exc.status) from None
        try:
            return post(tok.valor)
        except ErroOrgao as exc:
            if (exc.status != 401 or not reaproveitado
                    or (self.clock.now() - tok.obtido).total_seconds() < 300):
                raise
        try:
            tok, _ = self.tokens.obter(cred, renovar=True)
        except ErroOrgao as exc:
            raise NaoEnviado(exc.codigo, "Token não renovado: a solicitação não foi reenviada. " + exc.mensagem,
                             exc.status) from None
        return post(tok.valor)

    def situacao(self, cred, tiquete: str) -> dict:  # noqa: ANN001
        self.exigir_liberado()
        url = f"{self._base}/situacao/{quote(tiquete, safe='')}"

        def get(token: str) -> dict:
            r = self._get(url, token, "situação")
            if r.status_code != 200:
                codigo, msg = _erro_do_corpo(r)
                _registrar("situação", r, codigo)
                raise ErroOrgao(r.status_code, codigo, msg)
            _registrar("situação", r)
            d = _json(r, "situação")
            sit = d.get("situacao")
            if sit not in contrato.SITUACOES:
                raise ErroOrgao(502, "SITUACAO_DESCONHECIDA", "Situação fora das documentadas.")
            out = {"tiqueteSolicitacao": tiquete, "situacao": sit}
            if d.get("codigoErro") or d.get("mensagemErro"):
                out.update(codigoErro=str(d.get("codigoErro") or "")[:60] or None,
                           mensagemErro=str(d.get("mensagemErro") or "")[:300] or None)
            return out

        return self._com_token(cred, get)

    def baixar(self, cred, tiquete: str) -> bytes:  # noqa: ANN001
        """Pede o link (com Bearer) e baixa pela urlAssinada (SEM Bearer). A URL não sai deste método."""
        self.exigir_liberado()
        url = f"{self._base}/download/{quote(tiquete, safe='')}"

        def link(token: str) -> tuple[str, str | None]:
            r = self._get(url, token, "link de download")
            if r.status_code != 200:
                codigo, msg = _erro_do_corpo(r)
                _registrar("link de download", r, codigo)
                raise ErroOrgao(r.status_code, codigo, msg)
            _registrar("link de download", r)
            d = _json(r, "link de download")
            assinada = d.get("urlAssinada")
            if not isinstance(assinada, str) or not assinada:
                raise ErroOrgao(502, "LINK_INVALIDO", "Resposta do download sem urlAssinada.")
            return assinada, d.get("urlAssinadaExpiraEm")

        assinada, expira = self._com_token(cred, link)
        return self._buscar(assinada, expira)

    def _com_token(self, cred, fn):  # noqa: ANN001, ANN202
        try:
            return self.tokens.com_token(cred, fn)
        except NaoEnviado as exc:
            raise ErroOrgao(503, exc.codigo, exc.mensagem) from None

    def _buscar(self, assinada: str, expira: object) -> bytes:
        u = urlsplit(assinada)
        if u.scheme != "https" or not u.hostname or u.username or u.password or u.port not in (None, 443):
            raise ErroOrgao(502, "LINK_RECUSADO", "urlAssinada fora do padrão aceito (https, porta 443, sem "
                                                  "usuário): nada foi baixado.")
        if not host_na_lista(u.hostname, self.hosts_download):
            # O host não é segredo (a assinatura fica na query, que nunca é mostrada).
            raise ErroOrgao(502, "HOST_DOWNLOAD_FORA_DA_LISTA",
                            f"O arquivo está em {u.hostname}, fora da lista de hosts de download desta instalação. "
                            "Se for endereço oficial, inclua-o em APURACAO_CBS_HOSTS_DOWNLOAD (.env) e recrie "
                            "apuracao-saida e apuracao-conector: o worker tenta de novo dentro das 48 h.")
        if isinstance(expira, str) and expira:
            try:
                quando = datetime.fromisoformat(expira.replace("Z", "+00:00"))
                if quando.tzinfo is None:
                    quando = quando.replace(tzinfo=timezone.utc)
                if quando <= self.clock.now():
                    raise ErroOrgao(410, "LINK_EXPIRADO", "urlAssinada já expirada: nada foi baixado.")
            except ValueError:
                pass  # data ilegível: o storage recusa se tiver expirado
        try:
            with self._arquivos.stream("GET", assinada) as r:  # sem Authorization, sem cabeçalhos de autenticação
                _registrar("arquivo", r, f"ARQUIVO_HTTP_{r.status_code}")
                if r.status_code != 200:
                    raise ErroOrgao(r.status_code, f"ARQUIVO_HTTP_{r.status_code}",
                                    "O armazenamento recusou o download do arquivo.")
                partes, total = [], 0
                for parte in r.iter_bytes():
                    total += len(parte)
                    if total > LIMITE_ARQUIVO_BYTES:
                        raise ErroOrgao(502, "ARQUIVO_GRANDE_DEMAIS", "Arquivo de retorno acima de 32 MiB.")
                    partes.append(parte)
        except FALHA_ANTES_DE_ENVIAR as exc:
            raise ErroOrgao(503, *_sem_conexao(exc, u.hostname, "ARMAZENAMENTO_INALCANCAVEL",
                                               "Sem conexão com o armazenamento do arquivo.")) from None
        except httpx.HTTPError:
            raise ErroOrgao(504, "ARMAZENAMENTO_SEM_RESPOSTA", "O armazenamento não respondeu a tempo.") from None
        return b"".join(partes)

    def fechar(self) -> None:
        self._api.close()
        self._arquivos.close()
