from __future__ import annotations

from dataclasses import dataclass, field

from ctrl_common.cofre import ler_chaves
from ctrl_common.config import ConfigError, env, env_bool, secret

# Escopos de cada chamador. O core cifra credenciais (nunca lê de volta); o worker consulta os órgãos.
ESCOPOS_CORE = {"modulos:read", "credenciais:write", "credenciais:testar"}
ESCOPOS_WORKER = {"modulos:read", "cbs:consultar", "ibs:consultar"}


@dataclass
class ConectorSettings:
    """Conector da apuração assistida (CBS/RFB e IBS/CGIBS). Sem banco: guarda só as chaves do cofre.

    simulado_habilitado: governo SIMULADO para o ambiente "mock" (testes e desenvolvimento). Em produção não inicia.
    O conector REAL de cada órgão está bloqueado em código nesta versão (contratos não confirmados): não há flag que
    o ligue."""

    chaves_cofre: dict[str, bytes]
    chave_atual: str | None = None
    app_env: str = "production"
    internal_clients: dict[str, tuple[str, set[str]]] = field(default_factory=dict)
    simulado_habilitado: bool = False

    def validate(self) -> None:
        if self.app_env not in ("development", "test", "production"):
            raise ConfigError("APP_ENV inválido")
        if not self.internal_clients:
            raise ConfigError("Nenhum cliente interno configurado para o conector da apuração")
        if self.simulado_habilitado and self.app_env == "production":
            raise ConfigError("Governo simulado não é permitido com APP_ENV=production")
        if self.chaves_cofre and self.chave_atual not in self.chaves_cofre and len(self.chaves_cofre) != 1:
            raise ConfigError("APURACAO_COFRE_CHAVE_ATUAL deve indicar uma das chaves configuradas")

    @staticmethod
    def from_env() -> "ConectorSettings":
        clients: dict[str, tuple[str, set[str]]] = {}
        k = secret("INTERNAL_KEY_CORE_TO_APURACAO", required=False)
        if k:
            clients["core-api"] = (k, set(ESCOPOS_CORE))
        k = secret("INTERNAL_KEY_FISCAL_WORKER_TO_APURACAO", required=False)
        if k:
            clients["fiscal-worker"] = (k, set(ESCOPOS_WORKER))
        try:
            chaves = ler_chaves(secret("APURACAO_COFRE_CHAVES", required=False))
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        # Chave atual (a que cifra): APURACAO_COFRE_CHAVE_ATUAL, se definida; senão a PRIMEIRA do arquivo. Assim a
        # troca de chave (deploy/apuracao-cofre.sh) só mexe no arquivo do segredo, nunca no .env.
        s = ConectorSettings(
            chaves_cofre=chaves,
            chave_atual=env("APURACAO_COFRE_CHAVE_ATUAL") or next(iter(chaves), None),
            app_env=env("APP_ENV", "production"),
            internal_clients=clients,
            simulado_habilitado=env_bool("APURACAO_SIMULADO_ENABLED", False),
        )
        s.validate()
        return s
