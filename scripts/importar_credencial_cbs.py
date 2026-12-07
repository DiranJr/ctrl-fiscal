#!/usr/bin/env python3
"""Importa a credencial da API CBS (Receita Integra) de um arquivo LOCAL temporário para o cofre cifrado do CTRL Fiscal.

Roda na máquina de quem administra (Windows ou Linux), só com a biblioteca padrão do Python 3.10+. Fala com o CTRL
pelo HTTPS do próprio site, como a tela "Configurações → Integrações fiscais": faz login (senha pedida sem eco), confere
workspace, CNPJ, raiz e ambiente, e chama a MESMA rota de cadastro da tela. O conector cifra a credencial (AAD =
empresa, órgão, ambiente e raiz) e o core guarda só o envelope; nada é gravado direto no banco e o arquivo de texto
nunca é o armazenamento definitivo.

Cadastrar NÃO autentica nem consulta a Receita Federal: a rota só cifra e guarda (o "Testar conexão" é outra ação,
explícita, na tela). Este programa nunca imprime client_id, client_secret, senha, token ou envelope, e não recebe
nenhum desses valores pela linha de comando.

Uso:
  python -I importar_credencial_cbs.py --criar-modelo <arquivo>                  cria o modelo vazio (só o dono lê)
  python -I importar_credencial_cbs.py <arquivo> --url https://<site>            prévia: confere tudo, NADA é enviado
  python -I importar_credencial_cbs.py <arquivo> --url https://<site> --aplicar  cadastra (pede a raiz de novo)
Opções: --email <login> (senão é perguntado), --substituir (troca uma credencial já cadastrada),
        --apagar-ao-concluir (apaga o arquivo depois do cadastro confirmado), --ca <arquivo.pem> (só para ensaio).

Formato do arquivo (UTF-8, uma "CHAVE=valor" por linha, sem aspas; o valor é tudo depois do primeiro "=", sem os
espaços das pontas; "#" no início da linha = comentário; cada chave exatamente uma vez; nenhuma outra chave):
  FORMATO=ctrl-fiscal-credencial-cbs/1
  WORKSPACE_CNPJ, WORKSPACE_NOME, CNPJ_RAIZ, AMBIENTE, CREDENCIAL_NOME (opcional), CREDENCIAL_VALIDADE (opcional,
  AAAA-MM-DD), CLIENT_ID, CLIENT_SECRET.
Saída: 0 = feito (ou prévia sem problemas); 2 = arquivo inválido; 3 = conferência recusou; 4 = o CTRL recusou ou
falhou; 1 = erro inesperado. Em qualquer saída diferente de 0, nada foi cadastrado.
"""
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import re
import ssl
import subprocess
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

FORMATO = "ctrl-fiscal-credencial-cbs/1"
API = "/api/core/v1"
CAMPOS = ("FORMATO", "WORKSPACE_CNPJ", "WORKSPACE_NOME", "CNPJ_RAIZ", "AMBIENTE", "CREDENCIAL_NOME",
          "CREDENCIAL_VALIDADE", "CLIENT_ID", "CLIENT_SECRET")
OPCIONAIS = ("CREDENCIAL_NOME", "CREDENCIAL_VALIDADE")
SECRETOS = ("CLIENT_ID", "CLIENT_SECRET")
AMBIENTES = {"production": "Produção", "restricted": "Produção restrita", "mock": "Simulação"}
PERMISSOES = ("admin", "apuracao_config")

MODELO = """\
# =====================================================================================================
# CTRL Fiscal - credencial da API CBS (Receita Integra) para o cofre cifrado do CTRL
# ARQUIVO TEMPORARIO: preencha, importe com scripts/importar_credencial_cbs.py e APAGUE em seguida.
# Nao envie este arquivo por chat, e-mail ou Git; nao copie para a VPS, para imagens ou para pacotes.
#
# Formato: CHAVE=valor, uma por linha, sem aspas. O valor e tudo depois do primeiro "=" (os espacos
# das pontas sao ignorados). Linhas iniciadas por # sao comentarios. NAO altere os nomes das chaves.
# =====================================================================================================
FORMATO=ctrl-fiscal-credencial-cbs/1

# --- Identificacao do workspace (o importador confere com o CTRL ANTES de enviar qualquer segredo)
# CNPJ completo do workspace, 14 digitos, so numeros (ex.: 12345678000199)
WORKSPACE_CNPJ=
# Nome do workspace como aparece no seletor do CTRL (nome de exibicao) ou a razao social
WORKSPACE_NOME=
# Raiz do CNPJ: os 8 primeiros digitos do CNPJ acima (a credencial e da matriz/raiz)
CNPJ_RAIZ=
# Ambiente do CTRL onde a credencial fica: production (Producao). A Receita Federal so publicou o
# endereco de PRODUCAO das APIs da CBS; "restricted" (Producao restrita) e aceito pelo cofre, mas nao
# tem endereco publicado.
AMBIENTE=

# --- Opcionais (so identificacao na tela; deixe vazio se nao souber)
# Nome dado a credencial no portal (ate 80 caracteres)
CREDENCIAL_NOME=
# Validade mostrada no portal, no formato AAAA-MM-DD
CREDENCIAL_VALIDADE=

# --- Credencial gerada no portal ("Gerar Credencial de Acesso para API")
CLIENT_ID=
CLIENT_SECRET=
"""


class Falha(Exception):
    """Erro já explicado ao usuário (sem valores secretos). `saida` = código de saída do programa."""

    def __init__(self, mensagem: str, saida: int) -> None:
        super().__init__(mensagem)
        self.saida = saida


@dataclass(frozen=True)
class Pedido:
    workspace_cnpj: str
    workspace_nome: str
    cnpj_raiz: str
    ambiente: str
    nome: str | None
    validade: date | None
    client_id: str
    client_secret: str

    def __repr__(self) -> str:  # nunca expor a credencial em tracebacks ou depuração
        return (f"Pedido(cnpj={self.workspace_cnpj}, raiz={self.cnpj_raiz}, ambiente={self.ambiente}, "
                "client_id=***, client_secret=***)")

    __str__ = __repr__


# ------------------------------------------------------------------------------------------- arquivo
def _normal(s: str) -> str:
    return " ".join(unicodedata.normalize("NFC", s).split()).casefold()


def local_proibido(arquivo: Path) -> str | None:
    """O arquivo não pode ficar dentro de um repositório Git nem numa pasta de pacotes."""
    p = arquivo.resolve()
    for pasta in [p.parent, *p.parent.parents]:
        if (pasta / ".git").exists():
            return f"o arquivo está dentro de um repositório Git ({pasta})"
        if pasta.name.lower() == "pacotes":
            return f"o arquivo está numa pasta de pacotes ({pasta})"
    return None


def ler_arquivo(arquivo: Path) -> Pedido:
    if not arquivo.is_file():
        raise Falha(f"Arquivo não encontrado: {arquivo}", 2)
    proibido = local_proibido(arquivo)
    if proibido:
        raise Falha(f"Local não permitido: {proibido}. Mova-o para uma pasta só sua, fora do repositório.", 2)
    if arquivo.stat().st_size > 16 * 1024:
        raise Falha("Arquivo grande demais para um modelo de credencial (limite 16 KiB).", 2)
    try:
        texto = arquivo.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Falha("O arquivo não está em UTF-8 (no Bloco de Notas: Salvar como → Codificação UTF-8).", 2) from None
    valores: dict[str, str] = {}
    for n, linha in enumerate(texto.splitlines(), start=1):
        if not linha.strip() or linha.lstrip().startswith("#"):
            continue
        if "=" not in linha:
            raise Falha(f"Linha {n}: esperado CHAVE=valor.", 2)
        chave, valor = linha.split("=", 1)
        chave = chave.strip()
        if chave not in CAMPOS:
            raise Falha(f"Linha {n}: chave desconhecida ({chave[:40]!r}). Use só as chaves do modelo.", 2)
        if chave in valores:
            raise Falha(f"Linha {n}: a chave {chave} aparece mais de uma vez.", 2)
        valores[chave] = valor.strip()
    faltam = [c for c in CAMPOS if c not in valores]
    if faltam:
        raise Falha("Chaves ausentes no arquivo: " + ", ".join(faltam) + ". Recrie a partir do modelo.", 2)
    vazias = [c for c in CAMPOS if c not in OPCIONAIS and not valores[c]]
    if vazias:
        raise Falha("Preencha: " + ", ".join(vazias) + ".", 2)
    v = valores
    if v["FORMATO"] != FORMATO:
        raise Falha(f"FORMATO deve ser {FORMATO}.", 2)
    if not re.fullmatch(r"[0-9]{14}", v["WORKSPACE_CNPJ"]):
        raise Falha("WORKSPACE_CNPJ: 14 dígitos, só números.", 2)
    if not re.fullmatch(r"[0-9]{8}", v["CNPJ_RAIZ"]):
        raise Falha("CNPJ_RAIZ: 8 dígitos, só números.", 2)
    if v["CNPJ_RAIZ"] != v["WORKSPACE_CNPJ"][:8]:
        raise Falha("CNPJ_RAIZ não é a raiz (8 primeiros dígitos) do WORKSPACE_CNPJ.", 2)
    if v["AMBIENTE"] not in AMBIENTES:
        raise Falha("AMBIENTE: use production (Produção) ou restricted (Produção restrita).", 2)
    if len(v["WORKSPACE_NOME"]) > 200:
        raise Falha("WORKSPACE_NOME longo demais.", 2)
    if len(v["CREDENCIAL_NOME"]) > 80:
        raise Falha("CREDENCIAL_NOME: até 80 caracteres.", 2)
    validade = None
    if v["CREDENCIAL_VALIDADE"]:
        try:
            validade = date.fromisoformat(v["CREDENCIAL_VALIDADE"])
        except ValueError:
            raise Falha("CREDENCIAL_VALIDADE: use AAAA-MM-DD (ou deixe vazio).", 2) from None
    # Limites da rota de cadastro. As mensagens nunca repetem o valor.
    for chave, limite in (("CLIENT_ID", 200), ("CLIENT_SECRET", 500)):
        if len(v[chave]) > limite:
            raise Falha(f"{chave}: mais de {limite} caracteres. Confira se colou só o valor.", 2)
        if any(ch.isspace() or not ch.isprintable() for ch in v[chave]):
            raise Falha(f"{chave}: contém espaço ou caractere invisível. Cole de novo só o valor.", 2)
    if v["CLIENT_ID"] == v["CLIENT_SECRET"]:
        raise Falha("CLIENT_ID e CLIENT_SECRET iguais: confira o que foi colado.", 2)
    return Pedido(v["WORKSPACE_CNPJ"], v["WORKSPACE_NOME"], v["CNPJ_RAIZ"], v["AMBIENTE"],
                  v["CREDENCIAL_NOME"] or None, validade, v["CLIENT_ID"], v["CLIENT_SECRET"])


def restringir_ao_dono(arquivo: Path) -> str:
    """Só o usuário atual lê e grava o arquivo. Windows: ACL sem herança; Linux/macOS: modo 600."""
    if os.name == "nt":
        usuario = os.environ.get("USERNAME") or getpass.getuser()
        r = subprocess.run(["icacls", str(arquivo), "/inheritance:r", "/grant:r", f"{usuario}:(F)"],
                           capture_output=True, text=True)
        return "ACL restrita ao usuário " + usuario if r.returncode == 0 else "ATENÇÃO: não consegui restringir a ACL"
    os.chmod(arquivo, 0o600)
    return "modo 600 (só o dono)"


def criar_modelo(arquivo: Path) -> str:
    proibido = local_proibido(arquivo)
    if proibido:
        raise Falha(f"Local não permitido: {proibido}.", 2)
    if arquivo.exists():
        raise Falha(f"{arquivo} já existe: não sobrescrevo (pode já ter uma credencial preenchida).", 2)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    with open(arquivo, "x", encoding="utf-8", newline="\r\n" if os.name == "nt" else "\n") as f:
        f.write(MODELO)
    return restringir_ao_dono(arquivo)


# ------------------------------------------------------------------------------------------- HTTP
class _SemRedirecionar(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        return None  # um 3xx vira erro: a senha e a credencial nunca seguem para outro endereço


class Http:
    """Cliente HTTP mínimo (urllib) com cookies da sessão. Nunca registra corpos de requisição."""

    def __init__(self, url: str, ca: str | None = None, timeout: float = 30.0) -> None:
        u = urllib.parse.urlsplit(url.rstrip("/"))
        local = u.hostname in ("127.0.0.1", "localhost", "::1")
        if u.scheme != "https" and not (u.scheme == "http" and local):
            raise Falha("--url deve ser https:// (http só para 127.0.0.1 em teste).", 2)
        if u.path not in ("", "/") or u.query or u.fragment or u.username or u.password:
            raise Falha("--url deve ser só o endereço do site (ex.: https://fiscal.exemplo.com.br).", 2)
        self.origem = f"{u.scheme}://{u.netloc}"
        ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
        self._abrir = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(context=ctx), _SemRedirecionar()).open
        self.timeout = timeout

    def __call__(self, metodo: str, caminho: str, corpo: dict | None = None, token: str | None = None,
                 cabecalhos: dict | None = None) -> tuple[int, dict]:
        h = {"Accept": "application/json", "Origin": self.origem, **(cabecalhos or {})}
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo).encode()
            h["Content-Type"] = "application/json"
        if token:
            h["Authorization"] = "Bearer " + token
        req = urllib.request.Request(self.origem + caminho, data=dados, headers=h, method=metodo)
        try:
            with self._abrir(req, timeout=self.timeout) as r:
                return r.status, _json(r.read())
        except urllib.error.HTTPError as e:
            return e.code, _json(e.read())
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            motivo = getattr(e, "reason", None) or type(e).__name__
            raise Falha(f"Sem resposta do CTRL em {self.origem} ({str(motivo)[:120]}). Nada foi cadastrado.", 4) \
                from None


def _json(b: bytes) -> dict:
    try:
        d = json.loads(b or b"{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _problema(status: int, d: dict) -> str:
    """Só código e texto do problema (nunca o campo `input` de erros de validação, que poderia repetir valores)."""
    partes = [f"HTTP {status}", str(d.get("code") or ""), str(d.get("detail") or d.get("title") or "")[:300]]
    for e in (d.get("errors") or [])[:5]:
        if isinstance(e, dict):
            partes.append(f"[{str(e.get('field') or '')[:40]} {str(e.get('code') or '')[:40]}]")
    return " ".join(p for p in partes if p)


# ------------------------------------------------------------------------------------------- importação
Requisicao = Callable[..., tuple[int, dict]]


def _sair(http: Requisicao, token: str | None) -> None:
    """Encerra a sessão aberta pelo login (revoga o refresh). Falha aqui não muda o resultado."""
    if not token:
        return
    try:
        st, d = http("GET", API + "/auth/csrf", token=token)
        if st == 200 and d.get("csrf_token"):
            http("POST", API + "/auth/logout", token=token, cabecalhos={"X-CSRF-Token": d["csrf_token"]})
    except Falha:
        pass


def importar(http: Requisicao, pedido: Pedido, email: str, senha: str, *, aplicar: bool, substituir: bool,
             confirmar: Callable[[str], str], saida: Callable[[str], None] = print) -> dict:
    """Confere e (com aplicar) cadastra. Devolve os metadados da credencial cadastrada (ou da prévia)."""
    st, d = http("POST", API + "/auth/login", {"email": email, "password": senha})
    if st != 200 or not d.get("access_token"):
        if st == 401:
            raise Falha("Login recusado: e-mail ou senha inválidos.", 4)
        if st == 403 and d.get("code") == "ORIGIN_NOT_ALLOWED":
            raise Falha("O CTRL recusou a origem: confira se --url é exatamente o endereço do site.", 4)
        raise Falha("Login falhou: " + _problema(st, d), 4)
    token = d["access_token"]
    try:
        return _importar(http, token, pedido, aplicar=aplicar, substituir=substituir, confirmar=confirmar,
                         saida=saida)
    finally:
        _sair(http, token)


def _importar(http: Requisicao, token: str, pedido: Pedido, *, aplicar: bool, substituir: bool,
              confirmar: Callable[[str], str], saida: Callable[[str], None]) -> dict:
    st, me = http("GET", API + "/auth/me", token=token)
    if st != 200:
        raise Falha("Não consegui ler o usuário: " + _problema(st, me), 4)
    empresa = next((c for c in me.get("companies") or [] if c.get("cnpj") == pedido.workspace_cnpj), None)
    if empresa is None:
        raise Falha("Seu usuário não tem acesso a nenhum workspace com o CNPJ do arquivo. Nada foi enviado.", 3)
    nomes = {_normal(empresa.get("display_name") or ""), _normal(empresa.get("name") or "")} - {""}
    if _normal(pedido.workspace_nome) not in nomes:
        raise Falha("WORKSPACE_NOME não confere com o workspace desse CNPJ no CTRL (nome de exibição: "
                    f"{empresa.get('display_name') or '-'!s}; razão social: {empresa.get('name') or '-'!s}). "
                    "Nada foi enviado.", 3)
    faltam = [p for p in PERMISSOES if p not in (empresa.get("permissions") or [])]
    if faltam:
        raise Falha("Seu usuário precisa de " + " e ".join(faltam) + " neste workspace (o SUPER_ADMIN concede em "
                    "Administração → Usuários). Nada foi enviado.", 3)
    cid = empresa["id"]
    st, cfg = http("GET", f"{API}/companies/{cid}/apuracao/config", token=token)
    if st != 200:
        raise Falha("Não consegui ler a configuração da apuração: " + _problema(st, cfg), 4)
    if cfg.get("cnpj_raiz") != pedido.cnpj_raiz or cfg.get("cnpj") != pedido.workspace_cnpj:
        raise Falha("A raiz do CNPJ no CTRL não é a do arquivo. Nada foi enviado.", 3)
    mod = next((m for m in cfg.get("modulos") or [] if m.get("orgao") == "CBS"
                and m.get("ambiente") == pedido.ambiente), None)
    if mod is None:
        raise Falha("Este CTRL não oferece a apuração CBS nesse ambiente. Nada foi enviado.", 3)
    conector = cfg.get("conector") or {}
    if not conector.get("configurado") or not conector.get("disponivel"):
        raise Falha("Conector da apuração não configurado ou fora do ar no CTRL: o cofre não pode cifrar agora. "
                    "Nada foi enviado.", 3)
    if not conector.get("cofre_disponivel"):
        raise Falha("Cofre do conector sem chave (o administrador da instalação precisa instalá-la). "
                    "Nada foi enviado.", 3)
    atual = mod.get("credencial") or {}
    saida("Conferido no CTRL:")
    saida(f"  workspace ........ {empresa.get('display_name') or empresa.get('name')} (CNPJ {pedido.workspace_cnpj})")
    saida(f"  raiz do CNPJ ..... {pedido.cnpj_raiz}")
    saida(f"  ambiente ......... {AMBIENTES[pedido.ambiente]} ({pedido.ambiente})")
    saida(f"  nome / validade .. {pedido.nome or '-'} / {pedido.validade.isoformat() if pedido.validade else '-'}")
    if atual.get("presente"):
        saida(f"  credencial atual . CADASTRADA (impressão {atual.get('impressao')}, desde {atual.get('atualizada_em')})"
              " → seria SUBSTITUÍDA")
        if not substituir:
            raise Falha("Já existe credencial neste ambiente. Para trocá-la, repita com --substituir. "
                        "Nada foi enviado.", 3)
    else:
        saida("  credencial atual . nenhuma")
    if not aplicar:
        saida("PRÉVIA: tudo confere e NADA foi enviado. Para cadastrar, repita com --aplicar.")
        return {"previa": True, "company_id": cid}
    digitado = confirmar("Para confirmar, digite a raiz do CNPJ (8 dígitos): ").strip()
    if digitado != pedido.cnpj_raiz:
        raise Falha("Confirmação diferente da raiz. Nada foi enviado.", 3)
    corpo = {"client_id": pedido.client_id, "client_secret": pedido.client_secret,
             "confirmation_cnpj_raiz": pedido.cnpj_raiz}
    if pedido.nome:
        corpo["nome"] = pedido.nome
    if pedido.validade:
        corpo["validade"] = pedido.validade.isoformat()
    st, r = http("PUT", f"{API}/companies/{cid}/apuracao/modulos/CBS/{pedido.ambiente}/credencial", corpo,
                 token=token)
    del corpo
    if st != 200:
        raise Falha("O CTRL não cadastrou: " + _problema(st, r) + ". Nada foi alterado.", 4)
    novo = next((m for m in r.get("modulos") or [] if m.get("orgao") == "CBS"
                 and m.get("ambiente") == pedido.ambiente), {}).get("credencial") or {}
    if not novo.get("presente") or novo.get("raiz") != pedido.cnpj_raiz:
        raise Falha("Resposta inesperada do CTRL depois do cadastro: confira na tela.", 4)
    saida("CADASTRADA no cofre cifrado do CTRL:")
    saida(f"  impressão ........ {novo.get('impressao')}   (hash curto do client_id; identifica, não revela)")
    saida(f"  chave do cofre ... {novo.get('kid')}")
    saida(f"  registrada em .... {novo.get('atualizada_em')}")
    saida("  autenticação ..... não validada (cadastrar não chama a Receita Federal; nenhuma consulta foi feita)")
    return {"previa": False, "company_id": cid, "impressao": novo.get("impressao"), "kid": novo.get("kid")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Importa a credencial CBS de um arquivo local para o cofre do CTRL.")
    ap.add_argument("arquivo", type=Path)
    ap.add_argument("--criar-modelo", action="store_true", help="cria o modelo vazio no caminho dado e sai")
    ap.add_argument("--url", help="endereço do site do CTRL (https://...)")
    ap.add_argument("--email", help="login no CTRL (senão é perguntado)")
    ap.add_argument("--aplicar", action="store_true", help="cadastra de fato (sem isto: prévia)")
    ap.add_argument("--substituir", action="store_true", help="troca uma credencial já cadastrada")
    ap.add_argument("--apagar-ao-concluir", action="store_true", help="apaga o arquivo depois do cadastro confirmado")
    ap.add_argument("--ca", help="certificado da AC em PEM (só ensaio com certificado próprio)")
    a = ap.parse_args(argv)
    try:
        if a.criar_modelo:
            acl = criar_modelo(a.arquivo)
            print(f"Modelo criado: {a.arquivo.resolve()}  ({acl})")
            print("Preencha no Bloco de Notas, salve (UTF-8) e feche a aba antes de importar.")
            return 0
        if not a.url:
            raise Falha("Informe --url com o endereço do site do CTRL.", 2)
        pedido = ler_arquivo(a.arquivo)
        http = Http(a.url, ca=a.ca)
        email = (a.email or input("E-mail de login no CTRL: ")).strip()
        senha = getpass.getpass("Senha do CTRL (não aparece na tela): ")
        if not email or not senha:
            raise Falha("Login e senha são obrigatórios.", 2)
        r = importar(http, pedido, email, senha, aplicar=a.aplicar, substituir=a.substituir, confirmar=input)
        del senha, pedido
        if not r["previa"]:
            if a.apagar_ao_concluir:
                a.arquivo.unlink()
                print(f"Arquivo apagado: {a.arquivo.resolve()}")
            else:
                print(f"AGORA apague o arquivo temporário: {a.arquivo.resolve()}")
        return 0
    except Falha as f:
        print("RECUSADO: " + str(f), file=sys.stderr)
        return f.saida
    except KeyboardInterrupt:
        print("Interrompido: nada foi cadastrado.", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - só o tipo: a mensagem poderia carregar dados
        print(f"Erro inesperado ({type(e).__name__}). Confira na tela se a credencial foi cadastrada antes de "
              "repetir.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
