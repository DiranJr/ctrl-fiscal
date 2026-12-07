"""Governo SIMULADO da CBS (só ambiente "mock": testes e desenvolvimento) e o provedor que o usa.

Reproduz o comportamento PUBLICADO da API v2 (ver contrato.py), com dados fictícios fornecidos pelo teste:
- token por credencial, no máximo 2 por hora; tíquete por solicitação; cota de 4 chamadas por API/dia/credencial;
- o tíquete conclui sozinho com o tempo, mesmo que ninguém consulte a situação (um tíquete "desconhecido", de um
  POST que estourou o tempo, também avança o cursor do servidor — é o risco que o cliente precisa sinalizar);
- recorte incremental: desde a atualização da última solicitação concluída, limitado aos últimos 8 dias (o exemplo
  oficial de 29/09 10:00 começa em 22/09 00:00); sem consulta concluída em 3 meses, desde o dia 1º do mês corrente;
- arquivo por URL assinada válida por 48 h após o aviso de pronto; a URL nunca sai do conector.
Não é o governo: nada aqui prova o comportamento real, só o que os documentos descrevem.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..base import ErroOrgao, ResultadoIncerto
from . import contrato

SP = ZoneInfo("America/Sao_Paulo")
RENOVA_APOS_SEGUNDOS = 300
GRUPO = {"debitos": ("pa", "debitos"), "creditos": ("pa", "creditos"),
         "pagamentos": ("dataArrecadacao", "pagamentos"), "recolhimentos": ("dataArrecadacao", "pagamentos")}


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class GovernoCbsSimulado:
    def __init__(self, clock, tea_segundos: int = 60, consumidor: str = "90909090000120") -> None:  # noqa: ANN001
        self.clock = clock
        self.tea = tea_segundos
        self.consumidor = consumidor
        self._lock = threading.RLock()
        self._credenciais: dict[str, tuple[str, set[str]]] = {}
        self._registros: dict[tuple[str, str], list[tuple[str, dict, datetime]]] = {}
        self._cota: Counter = Counter()
        self._tokens_emitidos: list[tuple[str, datetime]] = []
        self._tokens: dict[str, tuple[str, datetime]] = {}
        self._tiquetes: dict[str, dict] = {}
        self._cursor: dict[tuple[str, str], datetime] = {}
        self._urls: dict[str, tuple[str, datetime]] = {}
        self._falhas: list[tuple[str, ErroOrgao]] = []
        self._timeouts_post = 0
        self.chamadas: Counter = Counter()
        self.host_arquivos = "arquivos.simulado.invalid"  # host da URL assinada (o servidor HTTP simulado troca)

    # ------------------------------------------------------------------ preparação (testes)
    def registrar_credencial(self, client_id: str, client_secret: str, raizes: set[str]) -> None:
        with self._lock:
            self._credenciais[client_id] = (client_secret, set(raizes))

    def incluir(self, raiz: str, api: str, grupo: str, registro: dict, registrado_em: datetime | None = None) -> None:
        """grupo = pa (débitos/créditos) ou dataArrecadacao (pagamentos/recolhimentos)."""
        quando = registrado_em or _dt(registro["atualizacao"])
        with self._lock:
            self._registros.setdefault((raiz, api), []).append((grupo, registro, quando))

    def revogar_credencial(self, client_id: str) -> None:
        """Revogação no PORTAL (fora do CTRL): a credencial deixa de gerar token e os tokens emitidos param de valer."""
        with self._lock:
            self._credenciais.pop(client_id, None)
            for tok in [t for t, (c, _) in self._tokens.items() if c == client_id]:
                del self._tokens[tok]

    def invalidar_tokens(self) -> None:
        """Tokens emitidos deixam de valer antes da hora (ex.: troca de chaves no órgão); a credencial continua."""
        with self._lock:
            self._tokens.clear()

    def falhar(self, operacao: str, status: int, codigo: str, mensagem: str = "falha simulada") -> None:
        with self._lock:
            self._falhas.append((operacao, ErroOrgao(status, codigo, mensagem)))

    def timeout_no_proximo_post(self) -> None:
        with self._lock:
            self._timeouts_post += 1

    def forcar_situacao(self, tiquete: str, situacao: str, codigo: str | None = None, mensagem: str | None = None) -> None:
        with self._lock:
            self._tiquetes[tiquete].update(forcada=situacao, codigo=codigo, mensagem=mensagem)

    def tiquetes(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._tiquetes.items()}

    # ------------------------------------------------------------------ API simulada
    def _falha(self, operacao: str) -> None:
        for i, (op, erro) in enumerate(self._falhas):
            if op == operacao:
                del self._falhas[i]
                raise erro

    def token(self, client_id: str, client_secret: str) -> dict:
        with self._lock:
            self.chamadas["token"] += 1
            self._falha("token")
            cred = self._credenciais.get(client_id)
            if cred is None or not secrets.compare_digest(cred[0], client_secret):
                raise ErroOrgao(401, "NAO_AUTORIZADO", "Credencial inválida.")
            agora = self.clock.now()
            recentes = [t for c, t in self._tokens_emitidos if c == client_id and t > agora - timedelta(hours=1)]
            if len(recentes) >= contrato.TOKENS_POR_HORA:
                raise ErroOrgao(429, "LIMITE_TOKEN", "Limite de tokens por hora excedido.")
            self._tokens_emitidos.append((client_id, agora))
            tok = secrets.token_urlsafe(24)
            self._tokens[tok] = (client_id, agora + timedelta(minutes=contrato.TOKEN_VALIDADE_MIN))
            return {"access_token": tok, "expires_in": contrato.TOKEN_VALIDADE_MIN * 60}

    def _autorizar(self, token: str, raiz: str | None = None) -> str:
        info = self._tokens.get(token)
        if info is None or info[1] <= self.clock.now():
            raise ErroOrgao(401, "NAO_AUTORIZADO", "Token inválido ou expirado.")
        if info[0] not in self._credenciais:
            raise ErroOrgao(401, "NAO_AUTORIZADO", "Token inválido ou expirado.")
        if raiz is not None and raiz not in self._credenciais[info[0]][1]:
            raise ErroOrgao(401, "NAO_AUTORIZADO", "consumidor não autorizado para este NI")
        return info[0]

    def _janela(self, raiz: str, api: str, agora: datetime) -> tuple[datetime, datetime]:
        ultima = self._cursor.get((raiz, api))
        local = agora.astimezone(SP)
        if ultima is not None and ultima >= agora - timedelta(days=31 * contrato.HISTORICO_MESES):
            limite = (local - timedelta(days=contrato.JANELA_INCREMENTAL_DIAS - 1)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            return max(ultima, limite), agora
        return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0), agora

    def _avancar(self) -> None:
        """Conclui os tíquetes vencidos (com ou sem consulta) e avança o cursor do servidor."""
        agora = self.clock.now()
        for t in self._tiquetes.values():
            if t["situacao"] in ("PENDENTE", "EM_PROCESSAMENTO") and t.get("forcada") is None:
                if agora >= t["criado"] + timedelta(seconds=self.tea):
                    t.update(situacao="CONCLUIDA", concluido=agora)
                    chave = (t["raiz"], t["api"])
                    if self._cursor.get(chave) is None or self._cursor[chave] < t["fim"]:
                        self._cursor[chave] = t["fim"]
                elif agora > t["criado"]:
                    t["situacao"] = "EM_PROCESSAMENTO"

    def solicitar(self, token: str, api: str, raiz: str) -> dict:
        with self._lock:
            self.chamadas["solicitar"] += 1
            self._avancar()
            self._falha("solicitar")
            client_id = self._autorizar(token, raiz)
            if api not in contrato.APIS or len(raiz) != 8 or not raiz.isdigit():
                raise ErroOrgao(400, "REQUISICAO_INVALIDA", "Requisição inválida.")
            agora = self.clock.now()
            dia = (client_id, api, agora.astimezone(SP).date())
            if self._cota[dia] >= contrato.COTA_POR_API_DIA:
                raise ErroOrgao(429, "LIMITE_EXCEDIDO", "Limite diário de chamadas excedido.")
            self._cota[dia] += 1
            ini, fim = self._janela(raiz, api, agora)
            tiq = f"{secrets.token_hex(16)}.{secrets.token_hex(4).upper()}"
            self._tiquetes[tiq] = {"client_id": client_id, "raiz": raiz, "api": api, "criado": agora,
                                   "situacao": "PENDENTE", "ini": ini, "fim": fim, "forcada": None}
            if self._timeouts_post:
                self._timeouts_post -= 1
                raise ResultadoIncerto("tempo esgotado depois do envio")
            return {"tiqueteSolicitacao": tiq, "tEASegundos": self.tea}

    def situacao(self, token: str, tiquete: str) -> dict:
        with self._lock:
            self.chamadas["situacao"] += 1
            self._avancar()
            self._falha("situacao")
            client_id = self._autorizar(token)
            t = self._tiquetes.get(tiquete)
            if t is None or t["client_id"] != client_id:
                raise ErroOrgao(404, "TIQUETE_NAO_ENCONTRADO", "Tíquete não encontrado.")
            sit = t.get("forcada") or t["situacao"]
            out = {"tiqueteSolicitacao": tiquete, "situacao": sit}
            if sit in ("ERRO", "EXPIRADA"):
                out.update(codigoErro=t.get("codigo") or sit, mensagemErro=t.get("mensagem") or "Erro simulado.")
            return out

    def link(self, token: str, tiquete: str) -> dict:
        with self._lock:
            self.chamadas["download"] += 1
            self._avancar()
            self._falha("download")
            client_id = self._autorizar(token)
            t = self._tiquetes.get(tiquete)
            agora = self.clock.now()
            if (t is None or t["client_id"] != client_id or t.get("forcada") or t["situacao"] != "CONCLUIDA"
                    or agora > t["concluido"] + timedelta(hours=contrato.VALIDADE_ARQUIVO_HORAS)):
                raise ErroOrgao(404, "ARQUIVO_INDISPONIVEL", "Arquivo indisponível.")
            url = (f"https://{self.host_arquivos}/retorno/{secrets.token_hex(12)}.json"
                   f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature={secrets.token_hex(16)}")
            expira = t["concluido"] + timedelta(hours=contrato.VALIDADE_ARQUIVO_HORAS)
            self._urls[url] = (tiquete, expira)
            return {"urlAssinada": url, "urlAssinadaExpiraEm": expira.isoformat()}

    def buscar_url(self, url: str) -> bytes:
        with self._lock:
            self.chamadas["arquivo"] += 1
            self._falha("arquivo")
            info = self._urls.get(url)
            if info is None or self.clock.now() > info[1]:
                raise ErroOrgao(403, "URL_EXPIRADA", "Acesso negado.")
            return self._arquivo(self._tiquetes[info[0]], info[0])

    def _arquivo(self, t: dict, tiquete: str) -> bytes:
        chave_grupo, chave_lista = GRUPO[t["api"]]
        grupos: dict[str, list] = {}
        for grupo, reg, quando in self._registros.get((t["raiz"], t["api"]), []):
            if t["ini"] <= quando <= t["fim"]:
                grupos.setdefault(grupo, []).append(reg)
        corpo = {"tiqueteSolicitacao": tiquete, "ni": t["raiz"], "niConsumidor": self.consumidor,
                 "geradoEm": t["concluido"].isoformat(),
                 "apuracao": [{chave_grupo: g, chave_lista: regs} for g, regs in grupos.items()]}
        return json.dumps(corpo, ensure_ascii=False).encode()


class ProvedorCbsSimulado:
    """Provedor do ambiente "mock": fala com o governo simulado como o real falaria com a RFB.

    Token só no servidor: obtido e renovado aqui, nunca devolvido a quem chama. Cache por credencial (client_id + hash
    do segredo: trocar o segredo nunca reaproveita o token da credencial anterior), até 5 min antes de expirar, para
    não passar do limite de 2 tokens por hora. Token recusado (401) numa chamada: descarta e renova UMA vez."""

    simulado = True

    def __init__(self, governo: GovernoCbsSimulado) -> None:
        self.governo = governo
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, str], tuple[str, datetime, datetime]] = {}  # chave -> (token, válido até, obtido)

    @staticmethod
    def _chave(cred) -> tuple[str, str]:  # noqa: ANN001
        return cred.client_id, hashlib.sha256(cred.client_secret.encode()).hexdigest()

    def _token(self, cred, renovar: bool = False) -> tuple[str, bool, datetime, datetime]:  # noqa: ANN001
        """(token, reaproveitado, válido até, obtido em)."""
        with self._lock:
            agora = self.governo.clock.now()
            chave = self._chave(cred)
            atual = self._tokens.get(chave)
            if not renovar and atual is not None and atual[1] > agora:
                return atual[0], True, atual[1], atual[2]
            self._tokens.pop(chave, None)
            r = self.governo.token(cred.client_id, cred.client_secret)
            ate = agora + timedelta(seconds=r["expires_in"] - 300)
            self._tokens[chave] = (r["access_token"], ate, agora)
            return r["access_token"], False, ate, agora

    def _com_token(self, cred, fn):  # noqa: ANN001, ANN202
        tok, reaproveitado, _, obtido = self._token(cred)
        try:
            return fn(tok)
        except ErroOrgao as exc:
            # Só renova se o token do cache já tinha mais de 5 min: um token novo recusado não é expiração (pode ser
            # raiz não autorizada) e renovar gastaria o limite de 2 tokens por hora à toa.
            if (exc.status != 401 or not reaproveitado
                    or self.governo.clock.now() - obtido < timedelta(seconds=RENOVA_APOS_SEGUNDOS)):
                raise
        tok, _, _, _ = self._token(cred, renovar=True)
        return fn(tok)

    def testar_autenticacao(self, cred) -> dict:  # noqa: ANN001
        """Teste de conexão: só obtém (ou reaproveita) o token. Não consulta nada e não consome cota de consulta."""
        _, reaproveitado, ate, obtido = self._token(cred)
        return {"autenticado": True, "token_reaproveitado": reaproveitado, "token_valido_ate": ate.isoformat(),
                "token_obtido_em": obtido.isoformat()}

    def solicitar(self, cred, api: str, cnpj_raiz: str) -> dict:  # noqa: ANN001
        return self._com_token(cred, lambda t: self.governo.solicitar(t, api, cnpj_raiz))

    def situacao(self, cred, tiquete: str) -> dict:  # noqa: ANN001
        return self._com_token(cred, lambda t: self.governo.situacao(t, tiquete))

    def baixar(self, cred, tiquete: str) -> bytes:  # noqa: ANN001
        def fn(tok: str) -> bytes:
            link = self.governo.link(tok, tiquete)
            return self.governo.buscar_url(link["urlAssinada"])  # a URL assinada não sai deste método
        return self._com_token(cred, fn)
