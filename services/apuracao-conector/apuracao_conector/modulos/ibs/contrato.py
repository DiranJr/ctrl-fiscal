"""Contrato da Apuração Assistida do IBS (CGIBS), como publicado — levantado em 03/12/2026.

Independente da CBS: outro órgão, outra credencial (ClientID/ClientSecret gerados no portal do CGIBS, enviados em
cada chamada), outro modelo de dados (lançamentos imutáveis por operação; saldo = soma das linhas).
"""
from __future__ import annotations

DOCUMENTOS = (
    {"titulo": "MOC API Apuração Assistida do IBS", "versao": "1.10", "data": "2026-09-23",
     "url": "https://www.cgibs.gov.br/upload/arquivos/202609/23171119-moc-api-apuracao-assistida-ibs-v1-10-23092026.pdf"},
    {"titulo": "Cartilha da Apuração do IBS — Volume 2 (piloto)", "versao": "1.00", "data": "2026-01-05",
     "url": "https://www.cgibs.gov.br/upload/arquivos/202601/26155056-cartilha-apurac-a-o-do-ibs-vol-2-v1-00-20260105-docx.pdf"},
)
CONTRATO = "CGIBS MOC API Apuração Assistida IBS v1.10 (23/09/2026)"

# Fatos publicados (MOC v1.10).
SOLICITACOES_POR_DIA = 2
CAMPOS_VALOR = ("RECURSO_FINANCEIRO_DISPONIVEL_PARA_TRANSFERENCIA", "RECURSO_FINANCEIRO_A_TRANSFERIR",
                "CREDITO_A_PROPRIAR", "CREDITO_NAO_UTILIZADO", "CREDITO_UTILIZADO", "DEBITO_EM_ABERTO",
                "DEBITO_EXTINTO")  # Anexo I: "Vazio na origem = preencher com 0"

# O que NÃO está publicado (bloqueia o conector real).
BASE_URL = None  # nenhuma URL base (teste ou produção) publicada
OBTER_ARQUIVO_ESPECIFICADO = False  # §5.3 só remete aos anexos: sem método nem rota
PRODUCAO = "Implementação Futura"  # cronograma do MOC v1.10 para todas as etapas


def bloqueios_reais(ambiente: str) -> list[str]:
    motivos = ["URL base da API do IBS não publicada pelo CGIBS.",
               "\"Obter Arquivo\" sem método nem rota no MOC v1.10.",
               "Produção marcada como \"Implementação Futura\" no MOC v1.10; acesso hoje só pelo piloto (convite)."]
    if ambiente == "production":
        motivos.append("Ativação real em produção não autorizada nesta versão.")
    return motivos
