"""Integração CBS pelo workspace: identificação carregada do workspace, matriz e filial pela raiz (vínculo único por
raiz e ambiente), nada copiado entre workspaces, teste e ativação recusados quando a raiz está com outro workspace,
ativação independente por workspace e ambiente, permissões. Dados fictícios; nenhuma chamada oficial."""
from __future__ import annotations

from test_apuracao import (  # noqa: F401  (fixtures do stack completo)
    CID, P, SEGREDO, _ativar_real, _cfg, _credencial, _habilitar, _mod, _vinculo, ap, clock,
)


def _cred(ap, company, h, amb="mock", raiz=None):  # noqa: ANN001, ANN202
    return ap["stack"].core.put(f"{P}/companies/{company}/apuracao/modulos/CBS/{amb}/credencial", headers=h,
                                json={"client_id": CID, "client_secret": SEGREDO,
                                      "confirmation_cnpj_raiz": raiz or ap["raiz"]})


def _testar(ap, company, h, amb="mock"):  # noqa: ANN001, ANN202
    return ap["stack"].core.post(f"{P}/companies/{company}/apuracao/modulos/CBS/{amb}/credencial/testar", headers=h)


def _ativar(ap, company, h, amb="production"):  # noqa: ANN001, ANN202
    v = _mod(_cfg(ap, h, company), "CBS", amb)["version"]
    return ap["stack"].core.put(f"{P}/companies/{company}/apuracao/modulos/CBS/{amb}/conexao-real", headers=h,
                                json={"ativar": True, "version": v, "confirmation_cnpj_raiz": ap["raiz"],
                                      "confirmation_ambiente": amb})


def _codigos(m: dict) -> list[str]:
    return [b["code"] for b in m["bloqueios"]]


def test_identificacao_vem_do_workspace_selecionado(ap):
    from core_api.models import Workspace

    with ap["stack"].core_sessions() as s:
        s.query(Workspace).filter(Workspace.company_id == ap["a"]).one().name = "Fictícia Matriz (exibição)"
        s.commit()
    a = _cfg(ap)
    assert a["workspace"] == {"nome": "Fictícia Matriz (exibição)", "razao_social": "Matriz Fictícia",
                              "cnpj": ap["cnpj"], "cnpj_raiz": ap["raiz"], "estabelecimento": "MATRIZ"}
    f = _cfg(ap, ap["hf"], ap["f"])
    assert f["workspace"]["estabelecimento"] == "FILIAL" and f["workspace"]["cnpj_raiz"] == ap["raiz"]
    assert f["workspace"]["cnpj"] != ap["cnpj"] and f["workspace"]["razao_social"] == "Filial Fictícia"
    assert a["vinculos_de_outro_workspace"] == {"mock": None, "restricted": None, "production": None}
    # leitor vê a identificação e os estados; administrar a credencial e ativar continuam exigindo admin + config
    _credencial(ap, "mock")
    lido = _cfg(ap, ap["hl"])
    assert lido["workspace"]["cnpj"] == ap["cnpj"] and _mod(lido, "CBS", "mock")["credencial"]["presente"]
    assert CID not in str(lido) and SEGREDO not in str(lido) and "envelope" not in str(lido)
    assert _cred(ap, ap["a"], ap["hl"]).status_code == 403
    assert _testar(ap, ap["a"], ap["hl"]).status_code == 403
    assert _ativar(ap, ap["a"], ap["hl"]).status_code == 403
    # outro workspace não lê este (isolamento por workspace)
    assert ap["stack"].core.get(f"{P}/companies/{ap['a']}/apuracao/config", headers=ap["hb"]).status_code == 403


def test_raiz_da_matriz_vinculada_filial_ve_o_motivo_e_nada_e_copiado(ap):
    gov = ap["gov"]
    for amb in ("mock", "production"):
        _habilitar(ap, amb=amb)
        _vinculo(ap, amb)
    _credencial(ap, "mock")
    _credencial(ap, "production")
    # filial (mesma raiz): o motivo é a raiz com a matriz, não "vínculo não solicitado"
    _habilitar(ap, amb="mock", company=ap["f"], h=ap["hf"])
    f = _cfg(ap, ap["hf"], ap["f"])
    m = _mod(f, "CBS", "mock")
    assert "VINCULO_RAIZ_DE_OUTRO_WORKSPACE" in _codigos(m) and "VINCULO_RAIZ_AUSENTE" not in _codigos(m)
    msg = next(b["message"] for b in m["bloqueios"] if b["code"] == "VINCULO_RAIZ_DE_OUTRO_WORKSPACE")
    matriz_fmt = f"{ap['cnpj'][:2]}.{ap['cnpj'][2:5]}.{ap['cnpj'][5:8]}/{ap['cnpj'][8:12]}-{ap['cnpj'][12:]}"
    assert matriz_fmt in msg and "da matriz" in msg and "não é copiada" in msg and "Vínculos da apuração" in msg
    assert f["vinculos_de_outro_workspace"]["mock"] == {"cnpj": ap["cnpj"], "estabelecimento": "MATRIZ",
                                                        "status": "ATIVO"}
    assert f["vinculos_de_outro_workspace"]["restricted"] is None
    # nada da credencial da matriz aparece na filial
    assert m["credencial"]["presente"] is False and m["pronto_para_consultar"] is False
    assert _mod(f, "CBS", "production")["credencial"]["presente"] is False
    # a filial pode cadastrar a própria credencial (só guarda cifrada), mas não testa nem ativa: nada sai
    antes = dict(gov.chamadas)
    assert _cred(ap, ap["f"], ap["hf"]).status_code == 200
    r = _testar(ap, ap["f"], ap["hf"])
    assert r.status_code == 409 and r.json()["code"] == "VINCULO_RAIZ_DE_OUTRO_WORKSPACE", r.text
    assert "Nada foi enviado" in r.json()["detail"]
    r = _ativar(ap, ap["f"], ap["hf"])
    assert r.status_code == 409 and r.json()["code"] == "VINCULO_RAIZ_DE_OUTRO_WORKSPACE", r.text
    assert gov.chamadas == antes  # nem token nem consulta
    assert _mod(_cfg(ap, ap["hf"], ap["f"]), "CBS", "production")["conexao_real"]["ativa"] is False
    # o fluxo existente continua o único caminho: pedir vínculo da mesma raiz é recusado sem troca automática
    r = _vinculo(ap, "mock", company=ap["f"], h=ap["hf"], aprovar=False)
    assert r.status_code == 409 and r.json()["code"] == "VINCULO_RAIZ_EM_USO"
    # a matriz não é afetada: continua testando e sem bloqueio de raiz
    a = _mod(_cfg(ap), "CBS", "mock")
    assert "VINCULO_RAIZ_DE_OUTRO_WORKSPACE" not in _codigos(a)
    assert _testar(ap, ap["a"], ap["ha"]).status_code == 200
    # a credencial da matriz é a dela: a da filial é outro envelope (nada compartilhado)
    from core_api.models import ApuracaoModulo
    with ap["stack"].core_sessions() as s:
        envs = {x.company_id: x.credencial_envelope for x in s.query(ApuracaoModulo).filter(
            ApuracaoModulo.orgao == "CBS", ApuracaoModulo.ambiente == "mock")}
    assert envs[ap["a"]] and envs[ap["f"]] and envs[ap["a"]] != envs[ap["f"]]


def test_pedido_pendente_da_filial_e_explicado_na_matriz(ap):
    _habilitar(ap, amb="mock", company=ap["f"], h=ap["hf"])
    r = _vinculo(ap, "mock", company=ap["f"], h=ap["hf"], aprovar=False)
    assert r.status_code == 201
    a = _cfg(ap)
    assert a["vinculos_de_outro_workspace"]["mock"]["estabelecimento"] == "FILIAL"
    msg = next(b["message"] for b in _mod(a, "CBS", "mock")["bloqueios"] if b["code"] == "VINCULO_RAIZ_DE_OUTRO_WORKSPACE")
    assert "de uma filial" in msg and "aguardando o SUPER_ADMIN" in msg
    # outra raiz não é afetada por vínculos desta
    b = _cfg(ap, ap["hb"], ap["b"])
    assert b["vinculos_de_outro_workspace"]["mock"] is None
    assert "VINCULO_RAIZ_DE_OUTRO_WORKSPACE" not in _codigos(_mod(b, "CBS", "mock"))
    # encerrado o pedido da filial, a matriz volta a "não solicitado" (pode pedir o próprio)
    v = r.json()
    r = ap["stack"].core.post(f"{P}/companies/{ap['f']}/apuracao/vinculos/{v['id']}/encerrar", headers=ap["hf"],
                              json={"motivo": "a matriz consulta a raiz"})
    assert r.status_code == 200, r.text
    m = _mod(_cfg(ap), "CBS", "mock")
    assert "VINCULO_RAIZ_AUSENTE" in _codigos(m) and "VINCULO_RAIZ_DE_OUTRO_WORKSPACE" not in _codigos(m)


def test_cadastro_ativacao_e_teste_independentes_por_workspace_e_ambiente(ap):
    _habilitar(ap, amb="production")
    _vinculo(ap, "production")
    # salvar a credencial só guarda: não autentica nem ativa
    antes = dict(ap["gov"].chamadas)
    _credencial(ap, "production")
    m = _mod(_cfg(ap), "CBS", "production")
    assert m["credencial"]["presente"] and m["credencial"]["validacao"] is None
    assert m["conexao_real"]["ativa"] is False and ap["gov"].chamadas == antes
    # raiz divergente da do workspace: recusado sem alterar nada
    r = _cred(ap, ap["a"], ap["ha"], amb="restricted", raiz="66777888")
    assert r.status_code == 409 and r.json()["code"] == "RAIZ_CONFIRMATION_MISMATCH"
    assert _mod(_cfg(ap), "CBS", "restricted")["credencial"]["presente"] is False
    # ativar em produção não ativa restrita, nem outro workspace, nem habilita módulo de outro ambiente
    assert _ativar_real(ap).status_code == 200
    a = _cfg(ap)
    assert _mod(a, "CBS", "production")["conexao_real"]["ativa"] is True
    assert _mod(a, "CBS", "restricted")["conexao_real"]["ativa"] is False
    assert _mod(a, "CBS", "restricted")["habilitado"] is False
    b = _cfg(ap, ap["hb"], ap["b"])
    assert _mod(b, "CBS", "production")["conexao_real"]["ativa"] is False
    # desabilitar o módulo não apaga a credencial nem a ativação (estados separados)
    v = _mod(a, "CBS", "production")["version"]
    r = ap["stack"].core.put(f"{P}/companies/{ap['a']}/apuracao/modulos/CBS/production", headers=ap["ha"], json={
        "habilitado": False, "consulta_automatica": False, "terceiros_consomem": "NAO_CONSOMEM", "version": v})
    assert r.status_code == 200, r.text
    m = _mod(r.json(), "CBS", "production")
    assert m["habilitado"] is False and m["credencial"]["presente"] and m["conexao_real"]["ativa"]
    assert "MODULO_DESABILITADO" in _codigos(m)
