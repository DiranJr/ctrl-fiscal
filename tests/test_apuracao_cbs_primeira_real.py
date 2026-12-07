"""Falhas da primeira consulta CBS real, reproduzidas com a Receita SIMULADA por HTTP e dados FICTÍCIOS.

1. Débitos "de outra raiz": o campo `ni` (contrato: texto de 8 dígitos) era comparado como texto exato com a raiz do
   workspace; um `ni` da MESMA raiz em outra forma (CNPJ completo, número sem zeros à esquerda, texto pontuado) era
   rejeitado. Raiz diferente continua rejeitada; `niConsumidor` (titular da credencial) nunca decide.
2. O arquivo já guardado é RELIDO (mesmo bruto, mesmo sha256), sem nova consulta e sem gastar cota.
3. Créditos "Aguardando o órgão": falha na SITUAÇÃO do tíquete; o status HTTP do órgão não era guardado. Agora a
   mensagem mostra o HTTP e o código, o acompanhamento segue no MESMO tíquete e nenhuma solicitação é reenviada.
4. Conferência somente leitura (diagnosticar_apuracao) sem raiz, CNPJ, tíquete, token ou URL na saída.
"""
from __future__ import annotations

import gzip
import json
import logging

import pytest

from test_apuracao import ap, clock  # noqa: F401  (fixtures do stack completo)
from test_apuracao_cbs_real import apr  # noqa: F401
from test_apuracao_conector import CID, SEGREDO

RAIZ_ZERO = "01234567"


# ------------------------------------------------------------------------------------------- regra do campo ni
@pytest.mark.parametrize("ni, raiz, esperado", [
    ("01234567", RAIZ_ZERO, True),            # forma do contrato
    (1234567, RAIZ_ZERO, True),               # número: zeros à esquerda perdidos
    ("01234567000189", RAIZ_ZERO, True),      # CNPJ completo do mesmo contribuinte
    (1234567000189, RAIZ_ZERO, True),         # CNPJ completo como número
    ("01.234.567/0001-89", RAIZ_ZERO, True),  # texto pontuado
    ("01.234.567", RAIZ_ZERO, True),
    ("99999999", RAIZ_ZERO, False),           # outra raiz
    ("99999999000199", RAIZ_ZERO, False),     # CNPJ de outra raiz
    (99999999, RAIZ_ZERO, False),
    ("1234567", RAIZ_ZERO, False),            # texto curto: ambíguo, não completa
    ("12345678901", RAIZ_ZERO, False),        # 11 dígitos (CPF)
    ("0123456700018", RAIZ_ZERO, False),      # 13 dígitos
    (" 01234567\n", RAIZ_ZERO, True),         # espaços nas pontas
    ("0123 4567", RAIZ_ZERO, False),          # espaço no meio: fora do aceito
    ("0123456a", RAIZ_ZERO, False),
    ("01234567 99", RAIZ_ZERO, False),
    ("", RAIZ_ZERO, False), (None, RAIZ_ZERO, False), (True, RAIZ_ZERO, False), (1234567.0, RAIZ_ZERO, False),
    ({"ni": "01234567"}, RAIZ_ZERO, False), (["01234567"], RAIZ_ZERO, False), (-1234567, RAIZ_ZERO, False),
    (10**14, RAIZ_ZERO, False),
])
def test_raiz_do_ni_aceita_a_mesma_raiz_em_qualquer_forma_sem_ambiguidade(ni, raiz, esperado):
    from ctrl_fiscal import diagnosticar_apuracao as diag
    from ctrl_fiscal.domain.apuracao import cbs

    assert (cbs.raiz_do_ni(ni) == raiz) is esperado
    assert diag.raiz_designada(ni) == cbs.raiz_do_ni(ni)  # a cópia da conferência segue a regra do sistema


def _arquivo(tiq: str, **topo) -> bytes:
    corpo = {"tiqueteSolicitacao": tiq, "niConsumidor": "1", "geradoEm": "2027-01-10T10:00:00Z",
             "apuracao": [{"pa": "12/2026", "debitos": [
                 {"origem": 0, "documento": 91, "chave": f"K-{tiq}", "emissao": "2027-01-05T10:00:00Z",
                  "registro": "2027-01-06T10:00:00Z", "atualizacao": "2027-01-08T10:00:00Z",
                  "cbs": {"apurado": 5, "saldoDevedor": 5}}]}]}
    corpo.update(topo)
    return json.dumps({k: v for k, v in corpo.items() if v is not ...}).encode()


def test_integrar_aceita_a_mesma_raiz_e_rejeita_outra_sem_mostrar_valores(ap):
    from ctrl_fiscal.domain.apuracao import cbs

    st, raiz = ap["stack"], ap["raiz"]
    with st.fiscal_sessions() as s:
        def integrar(tiq: str, **topo):  # noqa: ANN202
            return cbs.integrar(s, company_id=ap["a"], ambiente="mock", raiz=raiz, api="debitos",
                                now=st.clock.now(), dados=_arquivo(tiq, **topo))

        for i, ni in enumerate((raiz, int(raiz), raiz + "000199", f"{raiz[:2]}.{raiz[2:5]}.{raiz[5:]}/0001-99")):
            a = integrar(f"ok{i}", ni=ni)
            assert a.status == "PROCESSADO" and a.resumo["novo"] == 1, (ni, a.erros)
        # outra raiz, mesmo com o niConsumidor da raiz do workspace: rejeitado, nada tratado
        for i, (ni, designa) in enumerate((("99999999", True), ("99999999000199", True), (raiz[:7], False),
                                           (raiz + "000", False), (None, False))):
            topo = {"ni": ni} if ni is not None else {"ni": ...}
            a = integrar(f"x{i}", niConsumidor=raiz + "000199", **topo)
            if ni is None:  # sem o campo: o cabeçalho já é inválido
                assert a.status == "REJEITADO" and a.erros[0]["code"] != "NI_DIVERGENTE"
                continue
            (e,) = a.erros
            assert a.status == "REJEITADO" and e["code"] == "NI_DIVERGENTE", ni
            assert e["message"].startswith("O arquivo é de outra raiz de CNPJ: nada foi tratado.")
            assert e["detalhe"]["ni_designa_raiz"] is designa
            texto = json.dumps(e, ensure_ascii=False)
            assert raiz[:7] not in texto and "9999" not in texto  # forma e contagens, nunca o valor
        from ctrl_fiscal.models import ApuracaoObservacao

        assert s.query(ApuracaoObservacao).filter(ApuracaoObservacao.arquivo_id == a.id).count() == 0
        s.rollback()


# ------------------------------------------------------------------------------------------- fluxo pelo worker
def _preparar(apr, api="debitos"):  # noqa: ANN001, ANN202
    from test_apuracao import _ativar_real, _consultar, _credencial, _deb, _habilitar, _vinculo

    if api == "debitos":
        apr["gov"].incluir(apr["raiz"], "debitos", "12/2026", _deb("K-PRIMEIRA", "2027-01-08T10:00:00Z", 70, 40))
    _habilitar(apr, amb="production")
    _vinculo(apr, "production")
    _credencial(apr, "production")
    assert _ativar_real(apr).status_code == 200
    assert _consultar(apr, api=api, amb="production").status_code == 202
    return apr["worker"]()


def _rodar(apr, w, vezes=4, passo=61):  # noqa: ANN001, ANN202
    for _ in range(vezes):
        w.run_apuracao()
        apr["stack"].clock.advance(seconds=passo)


def _sol(apr, api="debitos"):  # noqa: ANN001, ANN202
    from ctrl_fiscal.models import ApuracaoSolicitacao

    with apr["stack"].fiscal_sessions() as s:
        (sol,) = s.query(ApuracaoSolicitacao).filter_by(company_id=apr["a"], ambiente="production", api=api).all()
        s.expunge(sol)
        return sol


def _arq(apr, arquivo_id):  # noqa: ANN001, ANN202
    from ctrl_fiscal.models import ApuracaoArquivo

    with apr["stack"].fiscal_sessions() as s:
        a = s.get(ApuracaoArquivo, arquivo_id)
        s.expunge(a)
        return a


def _registros(apr) -> str:  # noqa: ANN001
    from test_apuracao import F

    r = apr["stack"].fiscal.get(f"{F}/companies/{apr['a']}/apuracao/cbs/registros",
                                params={"ambiente": "production", "api": "debitos"}, headers=apr["ha"])
    assert r.status_code == 200, r.text
    return r.text


@pytest.mark.parametrize("forma", ["cnpj", "numero", "pontuado"])
def test_ni_da_mesma_raiz_em_outra_forma_conclui(apr, forma):
    raiz = apr["raiz"]
    novo = {"cnpj": raiz + "000199", "numero": int(raiz), "pontuado": f"{raiz[:2]}.{raiz[2:5]}.{raiz[5:]}"}[forma]
    apr["rfb"].transformar_arquivo = lambda d: {**d, "ni": novo}
    _rodar(apr, _preparar(apr))
    sol = _sol(apr)
    assert sol.status == "CONCLUIDA" and _arq(apr, sol.arquivo_id).status == "PROCESSADO"
    assert "K-PRIMEIRA" in _registros(apr)


def test_ni_de_outra_raiz_continua_rejeitado_e_nao_se_reprocessa(apr, capsys):
    from ctrl_fiscal import reprocessar_apuracao

    apr["rfb"].transformar_arquivo = lambda d: {**d, "ni": "99999999", "niConsumidor": apr["raiz"] + "000199"}
    _rodar(apr, _preparar(apr))
    sol = _sol(apr)
    a = _arq(apr, sol.arquivo_id)
    assert sol.status == "ERRO" and sol.codigo == "NI_DIVERGENTE" and a.status == "REJEITADO"
    assert sol.mensagem.startswith("Arquivo guardado, mas rejeitado: O arquivo é de outra raiz de CNPJ")
    assert "K-PRIMEIRA" not in _registros(apr)
    st = apr["stack"]
    capsys.readouterr()
    assert reprocessar_apuracao.main(["--arquivo", a.id, "--aplicar"], sessions=st.fiscal_sessions,
                                     clock=st.clock) == 1
    saida = capsys.readouterr().out
    assert "continua rejeitado: NI_DIVERGENTE" in saida and "nada foi gravado" in saida
    assert "99999999" not in saida and apr["raiz"] not in saida
    assert _arq(apr, a.id).status == "REJEITADO" and _sol(apr).status == "ERRO"


def _rejeitado_pela_regra_antiga(apr, monkeypatch):  # noqa: ANN001, ANN202
    """O que aconteceu na f046: `ni` com o CNPJ completo da MESMA raiz, comparado como texto exato."""
    from ctrl_fiscal.domain.apuracao import cbs

    with monkeypatch.context() as m:
        m.setattr(cbs, "raiz_do_ni", lambda v: v if isinstance(v, str) else None)
        apr["rfb"].transformar_arquivo = lambda d: {**d, "ni": apr["raiz"] + "000199"}
        _rodar(apr, _preparar(apr))
    sol = _sol(apr)
    assert sol.status == "ERRO" and sol.codigo == "NI_DIVERGENTE"
    a = _arq(apr, sol.arquivo_id)
    assert a.status == "REJEITADO" and a.erros[0]["detalhe"]["ni_forma"] == "texto de 14 dígitos"
    return sol, a


def test_reprocessa_o_mesmo_arquivo_sem_nova_consulta(apr, monkeypatch, capsys):
    from ctrl_fiscal import reprocessar_apuracao
    from ctrl_fiscal.models import AuditEvent, StoredBlob

    st, rfb, gov = apr["stack"], apr["rfb"], apr["gov"]
    sol, a = _rejeitado_pela_regra_antiga(apr, monkeypatch)
    with st.fiscal_sessions() as s:
        bruto_antes = s.get(StoredBlob, a.blob_id).content_gz
    chamadas, cota = len(rfb.requisicoes), gov.chamadas["solicitar"]

    def rodar(*args):  # noqa: ANN002, ANN202
        capsys.readouterr()
        rc = reprocessar_apuracao.main(["--arquivo", a.id, *args], sessions=st.fiscal_sessions, clock=st.clock)
        return rc, capsys.readouterr().out

    # simulação: mostra o resultado e não grava nada
    rc, saida = rodar()
    assert rc == 0 and "REJEITADO (NI_DIVERGENTE) -> PROCESSADO" in saida and "simulação: nada foi gravado" in saida
    assert _arq(apr, a.id).status == "REJEITADO" and _sol(apr).status == "ERRO"
    assert "K-PRIMEIRA" not in _registros(apr)
    # aplicar
    rc, saida = rodar("--aplicar")
    assert rc == 0 and "gravado: arquivo PROCESSADO" in saida
    for proibido in (apr["raiz"], sol.tiquete, "K-PRIMEIRA", CID, SEGREDO):
        assert proibido not in saida
    novo = _arq(apr, a.id)
    assert novo.status == "PROCESSADO" and novo.erros is None and novo.resumo["novo"] == 1
    assert novo.sha256 == a.sha256 and novo.blob_id == a.blob_id
    sol2 = _sol(apr)
    assert sol2.status == "CONCLUIDA" and sol2.codigo is None and sol2.mensagem is None and sol2.tiquete == sol.tiquete
    assert "K-PRIMEIRA" in _registros(apr)
    with st.fiscal_sessions() as s:
        assert s.get(StoredBlob, a.blob_id).content_gz == bruto_antes  # o bruto não muda
        (ev,) = s.query(AuditEvent).filter_by(action="apuracao.arquivo_reprocessado").all()
        assert ev.target_id == a.id and ev.details["erros_anteriores"] == ["NI_DIVERGENTE"]
        assert ev.details["sha256"] == a.sha256 and apr["raiz"] not in json.dumps(ev.details)
    # nenhuma chamada à Receita, cota intacta
    assert len(rfb.requisicoes) == chamadas and gov.chamadas["solicitar"] == cota == 1
    # idempotente
    rc, saida = rodar("--aplicar")
    assert rc == 0 and "nada a fazer: o arquivo já está PROCESSADO" in saida
    with st.fiscal_sessions() as s:
        assert s.query(AuditEvent).filter_by(action="apuracao.arquivo_reprocessado").count() == 1


def test_reprocessar_recusa_bruto_alterado_e_arquivo_inexistente(apr, monkeypatch, capsys):
    from ctrl_fiscal import reprocessar_apuracao
    from ctrl_fiscal.models import StoredBlob

    st = apr["stack"]
    _, a = _rejeitado_pela_regra_antiga(apr, monkeypatch)
    with st.fiscal_sessions() as s:
        b = s.get(StoredBlob, a.blob_id)
        b.content_gz = gzip.compress(gzip.decompress(b.content_gz).replace(b'"pa"', b'"pa" '))
        s.commit()
    capsys.readouterr()
    rc = reprocessar_apuracao.main(["--arquivo", a.id, "--aplicar"], sessions=st.fiscal_sessions, clock=st.clock)
    assert rc == 2 and "BRUTO_DIVERGENTE" in capsys.readouterr().out
    assert _arq(apr, a.id).status == "REJEITADO" and _sol(apr).status == "ERRO"
    rc = reprocessar_apuracao.main(["--arquivo", "nao-existe"], sessions=st.fiscal_sessions, clock=st.clock)
    assert rc == 2 and "ARQUIVO_INEXISTENTE" in capsys.readouterr().out


# ------------------------------------------------------------------------------------------- créditos: situação
@pytest.mark.parametrize("status, corpo, codigo", [
    (500, b"", "HTTP_500"),
    (502, b"<html>Bad Gateway</html>", "HTTP_502"),
    (403, b"", "HTTP_403"),
    (429, {}, "HTTP_429"),
    (500, {"situacao": "ERRO", "codigoErro": "ERRO_INTERNO"}, "ERRO_INTERNO"),
])
def test_falha_na_situacao_segue_no_mesmo_tiquete_com_o_http(apr, caplog, status, corpo, codigo):
    caplog.set_level(logging.INFO)
    st, rfb, gov = apr["stack"], apr["rfb"], apr["gov"]
    w = _preparar(apr, api="creditos")
    w.run_apuracao()  # a solicitação sai: tíquete emitido
    sol = _sol(apr, "creditos")
    assert sol.status == "AGUARDANDO" and sol.tiquete and gov.chamadas["solicitar"] == 1
    rfb.situacao_forcada = [(status, corpo)]
    st.clock.advance(seconds=61)
    w.run_apuracao()
    assert rfb.situacao_forcada == []  # a situação foi consultada e falhou
    sol = _sol(apr, "creditos")
    assert sol.status == "AGUARDANDO" and sol.codigo == codigo
    assert sol.mensagem.startswith(f"[HTTP {status}] {codigo}: O órgão recusou ou falhou ao atender o pedido.")
    assert "Nova tentativa (situação do mesmo tíquete, sem nova solicitação) às " in sol.mensagem
    assert sol.tiquete not in sol.mensagem
    assert f"cbs situação: HTTP {status} {codigo}" in caplog.text
    for segredo in (sol.tiquete, *rfb.tokens_emitidos, CID, SEGREDO, "https://"):
        assert segredo not in caplog.text, segredo
    # recuperação: o MESMO tíquete conclui; nenhuma solicitação nova
    for _ in range(6):
        st.clock.advance(minutes=31)
        w.run_apuracao()
        if _sol(apr, "creditos").status == "CONCLUIDA":
            break
    sol2 = _sol(apr, "creditos")
    assert sol2.status == "CONCLUIDA" and sol2.tiquete == sol.tiquete and sol2.codigo is None
    assert gov.chamadas["solicitar"] == 1


@pytest.mark.parametrize("status", [400, 404])
def test_tiquete_recusado_pelo_orgao_encerra_sem_reenviar(apr, status):
    st, rfb, gov = apr["stack"], apr["rfb"], apr["gov"]
    w = _preparar(apr, api="creditos")
    w.run_apuracao()
    rfb.situacao_forcada = [(status, {"situacao": "ERRO", "codigoErro": "TIQUETE_INVALIDO",
                                      "mensagemErro": "Tíquete não encontrado."})]
    st.clock.advance(seconds=61)
    w.run_apuracao()
    sol = _sol(apr, "creditos")
    assert sol.status == "ERRO" and sol.codigo == "TIQUETE_INVALIDO"
    assert sol.mensagem.startswith(f"[HTTP {status}] ") and "Tíquete não encontrado." in sol.mensagem
    for _ in range(3):
        st.clock.advance(minutes=31)
        w.run_apuracao()
    assert gov.chamadas["solicitar"] == 1  # nada é reenviado automaticamente


# ------------------------------------------------------------------------------------------- conferência
def test_conferencia_somente_leitura_mostra_formas_e_nada_de_valores(apr, monkeypatch, capsys):
    from ctrl_fiscal import diagnosticar_apuracao as diag
    from ctrl_fiscal.models import ApuracaoArquivo, ApuracaoSolicitacao

    st = apr["stack"]
    sol, a = _rejeitado_pela_regra_antiga(apr, monkeypatch)

    def foto():  # noqa: ANN202
        with st.fiscal_sessions() as s:
            return ([(x.id, x.status, x.codigo, x.mensagem, x.proxima_em) for x in s.query(ApuracaoSolicitacao)],
                    [(x.id, x.status, x.erros) for x in s.query(ApuracaoArquivo)])

    antes = foto()
    monkeypatch.setenv("DIAG_DB_URL", st.urls["fiscal"])
    capsys.readouterr()
    assert diag.main(["3650"]) == 0
    saida = capsys.readouterr().out
    assert foto() == antes
    assert f"arquivo {a.id}: REJEITADO | sha256 {a.sha256}" in saida
    assert "sha256 confere com o registro: sim" in saida
    assert "ni: texto de 14 caracteres, só dígitos" in saida
    assert "na forma do contrato (texto de 8 dígitos): não" in saida
    assert "pela regra que reprocessa (mesma raiz em qualquer forma sem ambiguidade): sim" in saida
    assert "14 dígitos (CNPJ completo): 8 primeiros = raiz: sim" in saida
    assert "tíquete do arquivo = tíquete da solicitação: sim" in saida
    assert "arquivo da mesma solicitação/workspace/ambiente/raiz/API: sim" in saida
    assert "chaves com CNPJ do emitente na mesma raiz: 0 | de outra raiz: 0 | formato não reconhecido: 1" in saida
    for proibido in (apr["raiz"], sol.tiquete, "K-PRIMEIRA", *apr["rfb"].tokens_emitidos, CID, SEGREDO, "https://"):
        assert proibido not in saida, proibido
    assert "sessão somente leitura confirmada pelo banco" in saida


def test_conferencia_abre_a_transacao_ja_somente_leitura_e_o_banco_recusa_escrita(ap):
    """Regressão (VPS, f046 + SQLAlchemy 2.1): o comando que põe a sessão em somente leitura abre a transação
    implícita do SQLAlchemy; o begin() seguinte falhava ("already initialized a SQLAlchemy Transaction")."""
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError

    from ctrl_fiscal import diagnosticar_apuracao as diag

    eng = create_engine(ap["stack"].urls["fiscal"])
    try:
        with eng.connect() as conn:
            diag.somente_leitura(conn)
            assert not conn.in_transaction()  # a transação implícita foi encerrada, sem nada a desfazer
            with conn.begin():
                assert conn.execute(text("SELECT COUNT(*) FROM apuracao_solicitacoes")).scalar() == 0
                with pytest.raises(DBAPIError):  # o PRÓPRIO banco recusa qualquer escrita nesta sessão
                    conn.execute(text("UPDATE apuracao_solicitacoes SET codigo = 'x'"))
    finally:
        eng.dispose()
