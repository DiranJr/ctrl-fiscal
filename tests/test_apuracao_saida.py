"""Saída de rede da apuração (apuracao_conector.saida): proxy CONNECT com lista de hosts, tudo em 127.0.0.1.

Prova que só os destinos da lista passam (nome exato ou *.dominio, só portas permitidas), que IP literal e nomes que
resolvem para rede interna são recusados (salvo a rede liberada de propósito para ensaio), que o túnel transporta os
bytes sem interpretá-los e que /saude responde para o healthcheck. Nenhuma conexão externa.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from apuracao_conector.saida import Politica, servir


async def _eco() -> asyncio.base_events.Server:
    async def tratar(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        while dados := await r.read(1024):
            w.write(b"eco:" + dados)
            await w.drain()
        w.close()

    return await asyncio.start_server(tratar, "127.0.0.1", 0)


async def _pedir(porta_proxy: int, linha: bytes, depois: bytes = b"") -> tuple[bytes, bytes]:
    r, w = await asyncio.open_connection("127.0.0.1", porta_proxy)
    w.write(linha)
    await w.drain()
    status = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    extra = b""
    if depois and status.startswith(b"HTTP/1.1 200 Connection"):
        w.write(depois)
        await w.drain()
        extra = await asyncio.wait_for(r.read(1024), 5)
    w.close()
    return status, extra


def _cenario(politica_de, pedidos):  # noqa: ANN001, ANN202
    """Sobe o eco e o proxy em portas livres, roda os pedidos e devolve as respostas."""
    async def rodar():  # noqa: ANN202
        eco = await _eco()
        porta_eco = eco.sockets[0].getsockname()[1]
        proxy = await servir(politica_de(porta_eco), endereco="127.0.0.1", porta=0)
        porta = proxy.sockets[0].getsockname()[1]
        try:
            return [await _pedir(porta, *(p(porta_eco) if callable(p) else p)) for p in pedidos]
        finally:
            proxy.close()
            eco.close()

    return asyncio.run(rodar())


def test_saude_metodos_e_lixo():
    res = _cenario(lambda pe: Politica(("localhost",), portas=(pe,)), [
        (b"GET /saude HTTP/1.1\r\nHost: x\r\n\r\n",),
        (b"GET http://localhost/ HTTP/1.1\r\nHost: localhost\r\n\r\n",),
        (b"lixo\r\n\r\n",),
    ])
    assert res[0][0].startswith(b"HTTP/1.1 200 OK")
    assert res[1][0].startswith(b"HTTP/1.1 405")  # proxy HTTP em claro não existe: só CONNECT (TLS de ponta a ponta)
    assert res[2][0].startswith(b"HTTP/1.1 400")


def test_tunel_so_para_host_da_lista_na_porta_permitida(caplog):
    caplog.set_level(logging.INFO)
    res = _cenario(lambda pe: Politica(("localhost",), redes=("127.0.0.0/8", "::1/128"), portas=(pe,)), [
        lambda pe: (f"CONNECT localhost:{pe} HTTP/1.1\r\nHost: localhost:{pe}\r\n\r\n".encode(), b"segredo-tls"),
        lambda pe: (f"CONNECT outro.invalid:{pe} HTTP/1.1\r\n\r\n".encode(),),
        lambda pe: (f"CONNECT localhost:{pe + 1} HTTP/1.1\r\n\r\n".encode(),),
        lambda pe: (f"CONNECT 127.0.0.1:{pe} HTTP/1.1\r\n\r\n".encode(),),  # IP literal: nunca
        lambda pe: (f"CONNECT [::1]:{pe} HTTP/1.1\r\n\r\n".encode(),),
    ])
    assert res[0] == (b"HTTP/1.1 200 Connection established\r\n\r\n", b"eco:segredo-tls")
    assert all(s.startswith(b"HTTP/1.1 403") for s, _ in res[1:])
    assert "segredo-tls" not in caplog.text  # o proxy registra host e bytes, nunca conteúdo
    assert "túnel localhost" in caplog.text


def test_nome_que_resolve_para_rede_interna_e_recusado():
    # sem a rede de ensaio liberada, "localhost" (127.0.0.1) é endereço não público: recusado mesmo estando na lista
    res = _cenario(lambda pe: Politica(("localhost",), portas=(pe,)), [
        lambda pe: (f"CONNECT localhost:{pe} HTTP/1.1\r\n\r\n".encode(), b"x"),
    ])
    assert res[0][0].startswith(b"HTTP/1.1 403")


def test_politica():
    p = Politica(("api.receitafederal.gov.br", "*.serpro.gov.br"))
    assert p.host_permitido("api.receitafederal.gov.br") and p.host_permitido("API.receitafederal.gov.br.")
    assert p.host_permitido("arquivos.serpro.gov.br")
    for ruim in ("serpro.gov.br", "xserpro.gov.br", "receitafederal.gov.br", "api.receitafederal.gov.br.evil.com",
                 "evil.com", "189.9.61.23", "[2001:db8::1]"):
        assert not p.host_permitido(ruim), ruim
    for ip, ok in (("8.8.8.8", True), ("10.0.0.5", False), ("172.18.0.2", False), ("192.168.1.1", False),
                   ("127.0.0.1", False), ("169.254.169.254", False), ("100.64.0.1", False), ("::1", False),
                   ("fd00::1", False), ("224.0.0.1", False)):
        assert p.endereco_permitido(ip) is ok, ip
    assert Politica(("x.gov.br",), redes=("172.30.0.0/16",)).endereco_permitido("172.30.1.2")
    for ruim in ("*", "*.", "a*.gov.br", "x.gov.br:443", "http://x", "x/y", "*.*.gov.br", "", "*.br", "10.0.0.1", "-x.gov.br"):
        with pytest.raises(ValueError):
            Politica((ruim,))
