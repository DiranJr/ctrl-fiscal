"""Erros comuns dos módulos de órgão. Cada órgão tem seu módulo isolado (contrato, provedor real e simulado)."""
from __future__ import annotations


class ModuloBloqueado(Exception):
    """O provedor não pode operar: contrato não confirmado, ambiente sem endereço publicado, simulação desligada.

    Nada foi enviado ao órgão. `motivos` explica o que falta, em texto para o usuário."""

    def __init__(self, codigo: str, motivos: list[str]) -> None:
        super().__init__(codigo)
        self.codigo = codigo
        self.motivos = list(motivos)


class ErroOrgao(Exception):
    """Resposta de erro do órgão (HTTP e código oficial). A mensagem vem do órgão e não carrega segredos."""

    def __init__(self, status: int, codigo: str, mensagem: str) -> None:
        super().__init__(codigo)
        self.status = status
        self.codigo = codigo
        self.mensagem = mensagem


class NaoEnviado(Exception):
    """O pedido NÃO chegou ao órgão (sem conexão, saída de rede recusada, token não obtido): a cota da solicitação não
    foi consumida e quem chama pode registrar "nada enviado". `status` é o HTTP do órgão quando ele respondeu ao /token
    (ex.: 401 credencial recusada); None quando nada respondeu."""

    def __init__(self, codigo: str, mensagem: str, status: int | None = None) -> None:
        super().__init__(codigo)
        self.codigo = codigo
        self.mensagem = mensagem
        self.status = status


class ResultadoIncerto(Exception):
    """O pedido pode ter sido aceito pelo órgão sem que a resposta chegasse (timeout depois do envio).

    Para a CBS isso significa: um tíquete pode existir sem que saibamos o número, a cota foi consumida e o cursor do
    servidor pode avançar quando ele concluir. Quem chama deve registrar possível lacuna, nunca repetir às cegas."""
