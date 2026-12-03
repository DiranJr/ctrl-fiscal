"""Contrato da Apuração Assistida da CBS (Receita Federal), como publicado — levantado em 03/12/2026.

Só o que está escrito nos documentos abaixo. O que eles não dizem fica como None/False e BLOQUEIA o conector real:
nada é adivinhado (formato do /token, endereço da produção restrita, operação de pagamentos/recolhimentos/DARF).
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
)
CONTRATO = "RFB apuracao-cbs v2 (docs v1.3 de 13/11/2026)"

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
BASE_PRODUCAO = "https://api.receitafederal.gov.br/apuracao-cbs/v2"

# O que NÃO está publicado (bloqueia o conector real).
TOKEN_URL = "https://api.receitafederal.gov.br/token"
TOKEN_FORMATO_CONFIRMADO = False  # o documento só diz "via POST" (grant/corpo/escopo não publicados)
BASE_PRODUCAO_RESTRITA = None  # a produção restrita existe (notícia de 09/11/2026), sem endereço publicado


def bloqueios_reais(ambiente: str, api: str | None = None) -> list[str]:
    """Motivos pelos quais o conector REAL não opera. Lista vazia nunca acontece nesta versão."""
    motivos = []
    if not TOKEN_FORMATO_CONFIRMADO:
        motivos.append("Formato do pedido de token (/token) não publicado pela Receita Federal.")
    if ambiente == "restricted" and BASE_PRODUCAO_RESTRITA is None:
        motivos.append("Endereço da produção restrita (testes) não publicado pela Receita Federal.")
    if ambiente == "production":
        motivos.append("Ativação real em produção não autorizada nesta versão.")
    if api is not None and api not in APIS_LIBERADAS:
        motivos.append(f"Operação de '{api}' não confirmada pela Receita Federal (só documentada).")
    motivos.append("Pendente: confirmar se ERP ou contador já consomem a API com a mesma credencial ou CNPJ "
                   "(o cursor incremental é do servidor).")
    return motivos
