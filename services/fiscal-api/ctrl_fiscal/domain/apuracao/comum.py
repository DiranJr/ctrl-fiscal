"""Regras comuns da apuração assistida (CBS e IBS): identidade candidata, valores e datas dos contratos.

Fatos dos contratos (RFB apuracao-cbs docs v1.3 de 13/11/2026; CGIBS MOC v1.10 de 23/09/2026):
- CBS: até 4 chamadas por API, por dia e por credencial; arquivo disponível por 48 h após o aviso de pronto; recorte
  incremental limitado aos últimos 8 dias; sem consulta concluída em 3 meses, começa no dia 1º do mês corrente.
- CBS: "Com exceção dos campos apurado e saldoDevedor/saldoCredor, os demais campos de valor não serão exibidos se o
  resultado for igual a zero" => omitido DENTRO de registro recebido = 0 por regra do contrato (marcado).
- IBS: "Vazio na origem = preencher com 0" (Anexo I) => ausente = 0 por regra do contrato (marcado).
Registro, API ou período NÃO carregado não vira 0: fica sem linha (e a tela diz "não carregado").
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

SP = ZoneInfo("America/Sao_Paulo")
AMBIENTES = ("mock", "restricted", "production")
APIS_CBS = ("debitos", "creditos")  # liberadas pela RFB (consulta real e automática)
# Documentadas, liberação NÃO confirmada: só o governo SIMULADO (ambiente "mock") as atende nesta versão.
APIS_SO_SIMULADAS = ("pagamentos", "recolhimentos")
APIS_CONSULTA = APIS_CBS + APIS_SO_SIMULADAS
COTA_POR_API_DIA = 4
VALIDADE_ARQUIVO_HORAS = 48
JANELA_INCREMENTAL_DIAS = 8
HISTORICO_MESES = 3
LIMITE_PROCESSAMENTO_MIN = 240
CENT = Decimal("0.01")
MAX_VALOR = Decimal("10") ** 16  # number(18,2)
CONTRATO_CBS = "RFB apuracao-cbs v2 (docs v1.3 de 13/11/2026)"
CONTRATO_IBS = "CGIBS MOC API Apuração Assistida IBS v1.10 (23/09/2026), Anexo I"
DOCUMENTOS = {55: "NF-e", 57: "CT-e", 62: "NFCOM", 63: "BP-e", 64: "GTV-e", 65: "NFC-e", 66: "NF3-e", 67: "CT-e OS",
              91: "NFS-e", 92: "NFS-e Via", 93: "BP-e TM", 94: "DERE", 97: "CT-e Simplificado"}
DOCUMENTO_NFSE = 91
ORIGENS = {0: "NORMAL", 20: "DEVOLUCAO_POR_PCONT", 21: "DEVOLUCAO_POR_RAD", 22: "DEVOLUCAO_POR_CREDITO",
           30: "CANCELAMENTO_CREDITO", 31: "CANCELAMENTO_RAD", 32: "CANCELAMENTO_PCONT",
           50: "PERECIMENTO_TRANSPORTE_FOB", 51: "PERECIMENTO_TRANSPORTE_CIF",
           52: "DEVOLUCAO_PERECIMENTO_TRANSPORTE_CIF_POR_PCONT", 53: "DEVOLUCAO_PERECIMENTO_TRANSPORTE_CIF_POR_RAD",
           54: "DEVOLUCAO_PERECIMENTO_TRANSPORTE_CIF_POR_CREDITO", 55: "NOTA_CREDITO_MULTA_JUROS"}


class RegistroInvalido(ValueError):
    """Registro fora do contrato: vira observação INVALIDO (guardada), nunca entra nos totais."""


class ArquivoInvalido(ValueError):
    """Arquivo inteiro fora do contrato (ou de outra raiz): guardado como REJEITADO, nada é tratado."""

    def __init__(self, codigo: str, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo
        self.mensagem = mensagem


def ler_json(dados: bytes) -> object:
    """JSON com decimais exatos (parse_float=Decimal). Recusa BOM inválido, constantes NaN/Infinity e lixo."""
    def constante(nome: str) -> object:
        raise ArquivoInvalido("JSON_INVALIDO", f"Constante {nome} não é permitida.")

    try:
        texto = dados.decode("utf-8-sig")
        return json.loads(texto, parse_float=Decimal, parse_constant=constante)
    except UnicodeDecodeError:
        raise ArquivoInvalido("JSON_INVALIDO", "Arquivo não está em UTF-8.") from None
    except json.JSONDecodeError as exc:
        raise ArquivoInvalido("JSON_INVALIDO", f"JSON inválido (linha {exc.lineno}, coluna {exc.colno}).") from None


def jsonavel(o: object) -> object:
    """Converte Decimal em texto (exato) para guardar o registro como veio."""
    if isinstance(o, Decimal):
        return format(o, "f")
    if isinstance(o, dict):
        return {k: jsonavel(v) for k, v in o.items()}
    if isinstance(o, list):
        return [jsonavel(v) for v in o]
    return o


def valor(v: object, campo: str) -> Decimal:
    if isinstance(v, bool) or not isinstance(v, (int, Decimal)):
        raise RegistroInvalido(f"{campo}: valor numérico esperado.")
    try:
        d = Decimal(v)
    except InvalidOperation:
        raise RegistroInvalido(f"{campo}: valor numérico inválido.") from None
    if not d.is_finite() or abs(d) >= MAX_VALOR or d != d.quantize(CENT):
        raise RegistroInvalido(f"{campo}: fora de number(18,2).")
    return d.quantize(CENT)


def opcional(grupo: dict, nome: str, campo: str, zeros: list[str]) -> Decimal:
    """Campo de valor opcional: ausente = 0 por regra do contrato (registrado em `zeros`)."""
    if nome not in grupo or grupo[nome] is None:
        zeros.append(campo)
        return Decimal("0.00")
    return valor(grupo[nome], campo)


def obrigatorio(grupo: object, nome: str, campo: str) -> object:
    if not isinstance(grupo, dict) or nome not in grupo or grupo[nome] is None:
        raise RegistroInvalido(f"{campo}: obrigatório e ausente.")
    return grupo[nome]


def data_iso(v: object, campo: str) -> datetime:
    if not isinstance(v, str) or len(v) > 40:
        raise RegistroInvalido(f"{campo}: data/hora ISO 8601 esperada.")
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise RegistroInvalido(f"{campo}: data/hora ISO 8601 inválida.") from None
    if d.tzinfo is None:
        raise RegistroInvalido(f"{campo}: data/hora sem fuso.")
    return d.astimezone(timezone.utc)


def identidade(*partes: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in partes).encode()).hexdigest()


def hash_conteudo(obj: object) -> str:
    data = json.dumps(jsonavel(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()


def dia_sp(d: datetime):  # noqa: ANN201
    return d.astimezone(SP).date()


def texto(v: object, campo: str, maximo: int, obrigatorio_: bool = True) -> str | None:
    if v is None and not obrigatorio_:
        return None
    if not isinstance(v, str) or not v.strip() or len(v) > maximo:
        raise RegistroInvalido(f"{campo}: texto de até {maximo} caracteres esperado.")
    return v.strip()


def inteiro(v: object, campo: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v >= 2 ** 63:
        raise RegistroInvalido(f"{campo}: inteiro não negativo esperado.")
    return v
