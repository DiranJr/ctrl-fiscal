"""Saída de rede da apuração (serviço apuracao-saida): proxy HTTP CONNECT com lista de hosts.

O conector fica só em redes internas; para falar com a Receita Federal ele abre um túnel por aqui. Este serviço:
- aceita SÓ "CONNECT host:443" para hosts da lista (APURACAO_SAIDA_HOSTS: nomes exatos ou "*.dominio");
- recusa IP literal, outras portas, outros métodos e nomes que resolvam para endereço não público (rede interna,
  loopback, link-local...), exceto as redes de APURACAO_SAIDA_REDES_PERMITIDAS (só para ensaio);
- não vê o conteúdo (TLS de ponta a ponta entre o conector e o órgão): nem token, nem credencial, nem URL assinada;
- registra só host, resultado e bytes; sem portas publicadas (só a rede interna da apuração o alcança).
Uso: python -m apuracao_conector.saida  (porta 3128; GET /saude responde 200 para o healthcheck)
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket

log = logging.getLogger("apuracao_saida")
LIMITE_CABECALHO = 8192
TEMPO_CABECALHO = 10.0
TEMPO_CONEXAO = 10.0
OCIOSO = 120.0
MAX_CONEXOES = 32


_ROTULO = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_PADRAO_HOST = re.compile(rf"(?:\*\.{_ROTULO}(?:\.{_ROTULO})+|{_ROTULO}(?:\.{_ROTULO})*)")


def padrao_de_host_valido(h: str) -> bool:
    """Nome DNS exato ("api.receitafederal.gov.br") ou curinga só à esquerda com 2+ rótulos ("*.serpro.gov.br").
    Nunca IP, porta, caminho, esquema ou curinga solto ("*", "*.br", "a*.gov.br")."""
    return len(h) <= 253 and _PADRAO_HOST.fullmatch(h) is not None and not h.rsplit(".", 1)[-1].isdigit()


def _lista(nome: str, padrao: str = "") -> tuple[str, ...]:
    return tuple(x.strip().lower() for x in (os.environ.get(nome) or padrao).split(",") if x.strip())


class Politica:
    def __init__(self, hosts: tuple[str, ...], redes: tuple[str, ...] = (), portas: tuple[int, ...] = (443,)) -> None:
        for h in hosts:
            if not padrao_de_host_valido(h):
                raise ValueError(f"host inválido na lista de saída: {h!r}")
        self.hosts = hosts
        self.redes = tuple(ipaddress.ip_network(r, strict=False) for r in redes)
        self.portas = portas

    @staticmethod
    def do_ambiente() -> "Politica":
        portas = tuple(int(p) for p in _lista("APURACAO_SAIDA_PORTAS", "443"))
        return Politica(_lista("APURACAO_SAIDA_HOSTS"), _lista("APURACAO_SAIDA_REDES_PERMITIDAS"), portas)

    def host_permitido(self, host: str) -> bool:
        h = host.lower().rstrip(".")
        try:
            ipaddress.ip_address(h.strip("[]"))
            return False  # só nomes: a lista é de hosts, nunca de IPs
        except ValueError:
            pass
        for p in self.hosts:
            if p.startswith("*."):
                if h.endswith(p[1:]) and len(h) > len(p) - 1:
                    return True
            elif h == p:
                return True
        return False

    def endereco_permitido(self, ip: str) -> bool:
        a = ipaddress.ip_address(ip)
        if any(a in r for r in self.redes):
            return True
        return a.is_global and not a.is_multicast


async def _responder(w: asyncio.StreamWriter, status: str, corpo: bytes = b"") -> None:
    w.write(f"HTTP/1.1 {status}\r\nContent-Length: {len(corpo)}\r\nConnection: close\r\n\r\n".encode() + corpo)
    try:
        await w.drain()
    except ConnectionError:
        pass


async def _bombear(r: asyncio.StreamReader, w: asyncio.StreamWriter, cont: list[int]) -> None:
    try:
        while True:
            dados = await asyncio.wait_for(r.read(65536), OCIOSO)
            if not dados:
                break
            cont[0] += len(dados)
            w.write(dados)
            await w.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        try:
            w.close()
        except Exception:  # noqa: BLE001
            pass


class Saida:
    def __init__(self, politica: Politica) -> None:
        self.politica = politica
        self._vagas = asyncio.Semaphore(MAX_CONEXOES)

    async def tratar(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        async with self._vagas:
            try:
                await self._tratar(r, w)
            except Exception:  # noqa: BLE001 - nunca derruba o serviço; nada sensível passa por aqui
                log.warning("saida: erro inesperado ao tratar conexão")
            finally:
                try:
                    w.close()
                except Exception:  # noqa: BLE001
                    pass

    async def _tratar(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            cab = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), TEMPO_CABECALHO)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            return
        linha = cab.split(b"\r\n", 1)[0].decode("latin-1")
        partes = linha.split(" ")
        if len(partes) != 3:
            await _responder(w, "400 Bad Request")
            return
        metodo, alvo, _ = partes
        if metodo == "GET" and alvo == "/saude":
            await _responder(w, "200 OK", b"ok")
            return
        if metodo != "CONNECT":
            await _responder(w, "405 Method Not Allowed")
            return
        host, _, porta_txt = alvo.rpartition(":")
        if not host or not porta_txt.isdigit() or int(porta_txt) not in self.politica.portas \
                or not self.politica.host_permitido(host):
            log.warning("saida: RECUSADO destino fora da lista (%s)", alvo[:120])
            await _responder(w, "403 Forbidden")
            return
        porta = int(porta_txt)
        loop = asyncio.get_running_loop()
        try:
            infos = await asyncio.wait_for(loop.getaddrinfo(host, porta, type=socket.SOCK_STREAM), TEMPO_CONEXAO)
        except (OSError, asyncio.TimeoutError):
            log.warning("saida: DNS sem resposta para %s", host)
            await _responder(w, "502 Bad Gateway")
            return
        enderecos = list(dict.fromkeys(i[4][0] for i in infos))
        if not enderecos or not all(self.politica.endereco_permitido(a) for a in enderecos):
            log.warning("saida: RECUSADO %s resolve para endereço não público", host)
            await _responder(w, "403 Forbidden")
            return
        destino = None
        for a in enderecos:
            try:
                destino = await asyncio.wait_for(asyncio.open_connection(a, porta), TEMPO_CONEXAO)
                break
            except (OSError, asyncio.TimeoutError):
                continue
        if destino is None:
            log.warning("saida: sem conexão com %s", host)
            await _responder(w, "502 Bad Gateway")
            return
        dr, dw = destino
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
        ida, volta = [0], [0]
        await asyncio.gather(_bombear(r, dw, ida), _bombear(dr, w, volta))
        log.info("saida: túnel %s:%s encerrado (enviados %d B, recebidos %d B)", host, porta, ida[0], volta[0])


async def servir(politica: Politica, endereco: str = "0.0.0.0", porta: int = 3128) -> asyncio.base_events.Server:
    saida = Saida(politica)
    return await asyncio.start_server(saida.tratar, endereco, porta, limit=LIMITE_CABECALHO)


def main() -> None:
    from ctrl_common.logs import configure_logging  # noqa: PLC0415

    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    politica = Politica.do_ambiente()
    if not politica.hosts:
        raise SystemExit("APURACAO_SAIDA_HOSTS vazio: nenhum destino permitido")
    log.info("saida: destinos permitidos: %s (portas %s)", ", ".join(politica.hosts),
             ", ".join(map(str, politica.portas)))

    async def rodar() -> None:
        srv = await servir(politica, porta=int(os.environ.get("APURACAO_SAIDA_PORTA", "3128")))
        async with srv:
            await srv.serve_forever()

    asyncio.run(rodar())


if __name__ == "__main__":
    main()
