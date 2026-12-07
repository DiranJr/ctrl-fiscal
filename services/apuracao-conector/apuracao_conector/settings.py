from __future__ import annotations

from dataclasses import dataclass, field

from ctrl_common.cofre import ler_chaves
from ctrl_common.config import ConfigError, env, env_bool, env_list, secret

from .saida import padrao_de_host_valido

# Escopos de cada chamador. O core cifra credenciais (nunca lê de volta); o worker consulta os órgãos.
ESCOPOS_CORE = {"modulos:read", "credenciais:write", "credenciais:testar"}
ESCOPOS_WORKER = {"modulos:read", "cbs:consultar", "ibs:consultar"}
# Host da urlAssinada (S3 pre-signed) não publicado: por padrão, só domínios oficiais da Receita e do Serpro. Outro
# host é recusado com o nome dele na mensagem (sem a assinatura), para o administrador decidir incluí-lo.
HOSTS_DOWNLOAD_PADRAO = ("*.receitafederal.gov.br", "*.serpro.gov.br")


@dataclass
class ConectorSettings:
    """Conector da apuração assistida (CBS/RFB e IBS/CGIBS). Sem banco: guarda só as chaves do cofre.

    simulado_habilitado: governo SIMULADO para o ambiente "mock" (testes e desenvolvimento). Em produção não inicia.
    cbs_real_ambientes: ambientes em que a INSTALAÇÃO permite o conector real da CBS (só "production": a produção
    restrita não tem endereço publicado). É uma das travas, não a única: cada workspace ainda ativa a conexão real
    no core (com confirmação e auditoria), e o IBS real continua bloqueado em código (contrato incompleto).
    saida_url: proxy CONNECT do serviço apuracao-saida (a única saída de rede do conector).
    hosts_download: hosts aceitos na urlAssinada do download (nomes exatos ou "*.dominio")."""

    chaves_cofre: dict[str, bytes]
    chave_atual: str | None = None
    app_env: str = "production"
    internal_clients: dict[str, tuple[str, set[str]]] = field(default_factory=dict)
    simulado_habilitado: bool = False
    cbs_real_ambientes: frozenset[str] = frozenset()
    saida_url: str | None = None
    hosts_download: tuple[str, ...] = HOSTS_DOWNLOAD_PADRAO

    def validate(self) -> None:
        if self.app_env not in ("development", "test", "production"):
            raise ConfigError("APP_ENV inválido")
        if not self.internal_clients:
            raise ConfigError("Nenhum cliente interno configurado para o conector da apuração")
        if self.simulado_habilitado and self.app_env == "production":
            raise ConfigError("Governo simulado não é permitido com APP_ENV=production")
        if self.chaves_cofre and self.chave_atual not in self.chaves_cofre and len(self.chaves_cofre) != 1:
            raise ConfigError("APURACAO_COFRE_CHAVE_ATUAL deve indicar uma das chaves configuradas")
        if not self.cbs_real_ambientes <= {"production"}:
            raise ConfigError("APURACAO_CBS_REAL_AMBIENTES aceita só 'production' (a produção restrita da CBS não tem "
                              "endereço publicado)")
        if self.saida_url is not None and not self.saida_url.startswith("http://"):
            raise ConfigError("APURACAO_SAIDA_URL deve ser o proxy interno http://apuracao-saida:3128")
        for h in self.hosts_download:
            if not padrao_de_host_valido(h):
                raise ConfigError(f"APURACAO_CBS_HOSTS_DOWNLOAD: host inválido {h!r}")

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
            cbs_real_ambientes=frozenset(a.lower() for a in env_list("APURACAO_CBS_REAL_AMBIENTES")),
            saida_url=env("APURACAO_SAIDA_URL") or None,
            hosts_download=tuple(h.lower() for h in env_list("APURACAO_CBS_HOSTS_DOWNLOAD"))
            or HOSTS_DOWNLOAD_PADRAO,
        )
        s.validate()
        return s
