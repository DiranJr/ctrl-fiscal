"""Contrato da Apuração Assistida da CBS (Receita Federal), como publicado — conferido em 07/12/2026.

Só o que está escrito nos documentos abaixo. O que eles não dizem continua BLOQUEANDO o conector real: o endereço
da produção restrita das APIs da CBS não foi publicado (a produção restrita da DeRE, /prr-dere, é outro sistema e
NÃO é reaproveitada); pagamentos, recolhimentos e guias não foram liberados (só débitos e créditos).

Autenticação (Receita Integra), confirmada por dois documentos oficiais:
- "Receita Integra — Documentação Técnica — Prod — v1.4" (17/07/2026, Serpro, pasta Documentos/Técnicos/Receita
  Integra do arquivos.receitafederal.gov.br; o guia das APIs assíncronas da CBS remete a ela): OAuth 2.0 (RFC 6749)
  fluxo Client Credentials, POST exclusivamente, Authorization Server de PRODUÇÃO https://api.receitafederal.gov.br/token,
  token de 1 hora, limite de 2 tokens por hora (cache obrigatório), Bearer em todas as chamadas;
- "DeRE — Manual do Desenvolvedor v1.0.1" (22/06/2026, CGIBS/RFB), p. 12, "Obtenção do Token de Acesso" — o exemplo
  do MESMO Receita Integra: Content-Type application/x-www-form-urlencoded, HTTP Basic (curl --user
  "CLIENT_ID:CLIENT_SECRET"), corpo grant_type=client_credentials; resposta {"expires_in": 3600, "token_type":
  "bearer", "access_token": ...}. Só o /token vem desse manual: os endpoints da DeRE não são usados aqui.
"""
from __future__ import annotations

DOCS = "https://docs.receitafederal.gov.br/apuracao-cbs/"
DOCUMENTOS = (
    {"titulo": "Regras comuns das APIs assíncronas", "versao": "1.1", "data": "2026-10-14",
     "url": DOCS + "guiaapiassincrona.html"},
    {"titulo": "Consultar débitos", "versao": "1.3", "data": "2026-11-13", "url": DOCS + "debito.html"},
    {"titulo": "Consultar créditos", "versao": "1.3", "data": "2026-11-13", "url": DOCS + "credito.html"},
    {"titulo": "Consultar pagamentos", "versao": "1.3", "data": "2026-11-13", "url": DOCS + "pagamentos.html"},
    {"titulo": "Consultar recolhimentos", "versao": "1.3", "data": "2026-11-13", "url": DOCS + "recolhimentos.html"},
    {"titulo": "Situação da solicitação", "versao": "1.2", "data": "2026-10-14", "url": DOCS + "situacao-solicitacao.html"},
    {"titulo": "Link para download", "versao": "1.0", "data": "2026-10-13", "url": DOCS + "download.html"},
    {"titulo": "Receita Integra — documentação técnica (autenticação)", "versao": "1.4", "data": "2026-07-17",
     "url": "https://arquivos.receitafederal.gov.br (Documentos/Técnicos/Receita Integra)"},
    {"titulo": "DeRE — Manual do Desenvolvedor (exemplo do /token do Receita Integra, p. 12)", "versao": "1.0.1",
     "data": "2026-06-22",
     "url": "https://www.cgibs.gov.br/upload/arquivos/202606/22141451-07-manual-do-desenvolvedor-v-1-0-1.pdf"},
)
CONTRATO = "RFB apuracao-cbs v2 (docs v1.3 de 13/11/2026; Receita Integra v1.4)"

# Fatos publicados.
APIS = ("debitos", "creditos", "pagamentos", "recolhimentos")
APIS_LIBERADAS = ("debitos", "creditos")  # notícia RFB de 09/11/2026: liberadas em 28/10/2026
COTA_POR_API_DIA = 4  # "Até 4 chamadas por API, por dia e por credencial" (FAQ, item 12)
VALIDADE_ARQUIVO_HORAS = 48  # "48 horas após o aviso de pronto"
LIMITE_PROCESSAMENTO_MIN = 240
JANELA_INCREMENTAL_DIAS = 8  # "limitada aos últimos 8 dias"
HISTORICO_MESES = 3  # sem consulta concluída em 3 meses: começa no 1º dia do mês corrente
TOKEN_VALIDADE_MIN = 60
TOKENS_POR_HORA = 2
SITUACOES = ("PENDENTE", "EM_PROCESSAMENTO", "CONCLUIDA", "ERRO", "EXPIRADA")

# Endereços publicados. A URL assinada do download vem na resposta do /download (S3 pre-signed): o host dela não é
# publicado e só é aceito se estiver na lista da instalação (APURACAO_CBS_HOSTS_DOWNLOAD).
TOKEN_URL = "https://api.receitafederal.gov.br/token"
TOKEN_FORMATO_CONFIRMADO = True  # Receita Integra v1.4 + exemplo oficial do manual da DeRE (ver acima)
HOST_API = "api.receitafederal.gov.br"
BASES = {"production": "https://api.receitafederal.gov.br/apuracao-cbs/v2"}
BASE_PRODUCAO = BASES["production"]
BASE_PRODUCAO_RESTRITA = None  # a produção restrita existe (notícia de 09/11/2026), sem endereço publicado
CORPO_SOLICITACAO = {"urlRetorno": ""}  # sem webhook: "enviar urlRetorno como "" (string vazia)"


def bloqueios_reais(ambiente: str, api: str | None = None, habilitados: frozenset[str] | set[str] = frozenset(),
                    saida: bool = False) -> list[tuple[str, str]]:
    """(código, motivo) pelos quais o conector REAL não opera neste ambiente. Lista vazia = liberado NA INSTALAÇÃO;
    cada workspace ainda precisa ativar a conexão real (core) e ter vínculo, credencial e cota."""
    motivos: list[tuple[str, str]] = []
    if ambiente == "mock":
        motivos.append(("SO_SIMULADO", "O ambiente Simulação nunca fala com a Receita Federal."))
    elif ambiente == "restricted" or ambiente not in BASES:
        motivos.append(("CONTRATO_NAO_CONFIRMADO", "Endereço da produção restrita (testes) das APIs da CBS não "
                                                   "publicado pela Receita Federal."))
    else:
        if ambiente not in habilitados:
            motivos.append(("REAL_DESLIGADO_NA_INSTALACAO",
                            "Conexão real com a Receita Federal desligada nesta instalação (o administrador da "
                            "instalação liga com APURACAO_CBS_REAL_AMBIENTES=production no .env)."))
        if not saida:
            motivos.append(("SAIDA_NAO_CONFIGURADA", "Saída de rede para a Receita Federal não configurada (serviço "
                                                     "apuracao-saida)."))
    if api is not None and api not in APIS_LIBERADAS:
        motivos.append(("API_NAO_LIBERADA", f"Operação de '{api}' não liberada pela Receita Federal (só documentada)."))
    return motivos
