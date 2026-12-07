#!/usr/bin/env bash
# shellcheck disable=SC2034,SC2016  # variáveis usadas pelos scripts que carregam este arquivo; $(...) avaliado no container
# CTRL Fiscal — funções comuns dos scripts de deploy/ (carregado com "source"; não executar diretamente).
#
# Convenções:
#   - RAIZ: raiz do repositório (pai de deploy/). ENV_FILE: .env da raiz (copiado de deploy/env.producao.exemplo).
#   - Projeto Compose "ctrlfiscal": containers ctrlfiscal-<serviço>-1, volumes ctrlfiscal_<volume>.
#   - Nenhuma função imprime valor de segredo. Senhas do MySQL são lidas DENTRO do container (/run/secrets).

if [[ -n "${CTRL_COMUM_CARREGADO:-}" ]]; then return 0; fi
CTRL_COMUM_CARREGADO=1
# Git Bash (Windows) converte argumentos que parecem caminhos POSIX (ex.: /run/secrets); desliga isso.
# Sem efeito no Linux.
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

# "pwd -W" só existe no Git Bash (Windows): devolve C:/... para que git.exe/docker.exe entendam o caminho, já
# que a conversão automática de caminhos está desligada abaixo. No Linux cai no "pwd" comum.
RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && { pwd -W 2>/dev/null || pwd; })"
ENV_FILE="${CTRL_ENV_FILE:-$RAIZ/.env}"
PROJETO="${CTRL_PROJETO:-ctrlfiscal}"   # outro nome só para validação isolada dos scripts
MYSQL_CONTAINER="${CTRL_MYSQL_CONTAINER:-${PROJETO}-mysql-1}"
ESTADO_DIR="${CTRL_ESTADO_DIR:-/opt/ctrlfiscal/estado}"
BANCOS=(ctrl_core ctrl_fiscal ctrl_nfse)
# Mesma imagem fixada do compose.yaml (restauração de teste usa a mesma versão do servidor).
IMAGEM_MYSQL="mysql:8.4@sha256:6ea90827b1100f8f2ae306a539f86d2c264a26ed435a2a9f75551dd5c3aeb242"
IMAGEM_GATEWAY="nginxinc/nginx-unprivileged:1.28-alpine@sha256:7377697a821c131a924a7105fafbe7414db4e9fcc77a6f08f776f33f141ec3f8"
SERVICOS_IMAGEM=(core-api fiscal-api fiscal-worker nfse-api web painel-fiscal apuracao-conector apuracao-saida)
# Cada serviço pode estar numa versão própria: VERSAO_<SERVIÇO> no .env (ex.: VERSAO_FISCAL_API), senão VERSAO.
# As variáveis por serviço são gravadas só por deploy/versoes.sh restaurar e removidas pelo implantar.sh.
SERVICOS_VERSIONADOS=("${SERVICOS_IMAGEM[@]}" rtc-calculator)
# Banco de cada serviço (guarda de migrações). web, painel-fiscal, apuracao-conector, apuracao-saida e rtc-calculator
# não usam banco.
declare -A BANCO_DO_SERVICO=([core-api]=ctrl_core [fiscal-api]=ctrl_fiscal [fiscal-worker]=ctrl_fiscal [nfse-api]=ctrl_nfse)
# Calculadora RTC: revisão do código oficial da Receita fixada no build (rótulo da imagem; deploy/rtc/Dockerfile).
RTC_REVISAO_OFICIAL="0d4b073da96db8d015e50736d1552bbc7623224e"
RTC_REDE="${PROJETO}_rtc-internal"
PACOTES_DIR="${CTRL_PACOTES_DIR:-/opt/ctrlfiscal/pacotes}"

# Expressões de senha avaliadas DENTRO do container MySQL (nunca no host).
PW_SEGREDO='"$(cat /run/secrets/mysql_root_password)"'
PW_AMBIENTE='"$MYSQL_ROOT_PASSWORD"'

msg()   { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
aviso() { printf '[%s] AVISO: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }
erro()  { printf '[%s] ERRO: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }
morrer() { erro "$*"; exit 1; }

exigir_comando() {
  local c
  for c in "$@"; do command -v "$c" >/dev/null 2>&1 || morrer "comando obrigatório ausente: $c"; done
}

# Lê KEY do .env sem executar o arquivo (última ocorrência vence; aspas simples/duplas externas removidas).
env_valor() {
  local chave="$1" padrao="${2:-}" linha
  [[ -f "$ENV_FILE" ]] || { printf '%s' "$padrao"; return 0; }
  linha="$(grep -E "^${chave}=" "$ENV_FILE" | tail -n 1 || true)"
  if [[ -z "$linha" ]]; then printf '%s' "$padrao"; return 0; fi
  linha="${linha#*=}"; linha="${linha%$'\r'}"
  linha="${linha#\"}"; linha="${linha%\"}"; linha="${linha#\'}"; linha="${linha%\'}"
  printf '%s' "${linha:-$padrao}"
}

# Grava/atualiza KEY=valor no .env (arquivo temporário + mv, preservando modo 600).
env_definir() {
  local chave="$1" valor="$2" tmp
  tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
  if grep -qE "^${chave}=" "$ENV_FILE"; then
    awk -v k="$chave" -v v="$valor" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' "$ENV_FILE" > "$tmp"
  else
    cat "$ENV_FILE" > "$tmp"; printf '%s=%s\n' "$chave" "$valor" >> "$tmp"
  fi
  chmod 600 "$tmp"; mv "$tmp" "$ENV_FILE"
}

# Remove KEY do .env (mesmo cuidado do env_definir). Sem efeito se não existir.
env_remover() {
  local chave="$1" tmp
  [[ -f "$ENV_FILE" ]] && grep -qE "^${chave}=" "$ENV_FILE" || return 0
  tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
  grep -vE "^${chave}=" "$ENV_FILE" > "$tmp" || true
  chmod 600 "$tmp"; mv "$tmp" "$ENV_FILE"
}

# Nome da variável de versão de um serviço: fiscal-api -> VERSAO_FISCAL_API.
var_versao() { local s="${1^^}"; printf 'VERSAO_%s' "${s//-/_}"; }

# docker compose com os dois arquivos (base + produção) e o .env da VPS. A sobreposição RTC entra quando o .env
# tem RTC_CALCULATOR_ENABLED=true. CTRL_FORCAR_RTC=1 a inclui sem ligar nada: use SÓ em comandos que nomeiam
# apenas o rtc-calculator (deploy/rtc.sh); um "up" do fiscal-api com ela ligaria a calculadora.
dc() {
  local rtc_args=()
  if [[ "${CTRL_FORCAR_RTC:-0}" == "1" || "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]]; then
    rtc_args=(-f "$RAIZ/deploy/compose.rtc.yaml")
  fi
  docker compose --project-name "$PROJETO" --project-directory "$RAIZ" --env-file "$ENV_FILE" \
    -f "$RAIZ/compose.yaml" -f "$RAIZ/deploy/compose.prod.yaml" "${rtc_args[@]}" "$@"
}

perfil_ativo() { [[ ",$(env_valor COMPOSE_PROFILES)," == *",ativo,"* ]]; }

container_rodando() { [[ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null || true)" == "true" ]]; }

# Arquitetura da VPS no vocabulário do Docker (amd64/arm64).
arquitetura_vps() {
  local a; a="$(dpkg --print-architecture 2>/dev/null || uname -m)"
  case "$a" in x86_64) a=amd64 ;; aarch64) a=arm64 ;; esac
  printf '%s' "$a"
}

# Id (sha256:...) da imagem em uso por um container; vazio se não existir.
imagem_do_container() { docker inspect -f '{{.Image}}' "$1" 2>/dev/null || true; }

# Rótulo de uma imagem; vazio se não houver.
rotulo_imagem() { docker image inspect -f "{{index .Config.Labels \"$2\"}}" "$1" 2>/dev/null || true; }

# Cabeça(s) Alembic conhecidas por uma imagem (sem rede e sem banco), separadas por vírgula.
cabecas_da_imagem() {
  docker run --rm --network none --entrypoint alembic "$1" heads 2>/dev/null | awk '{print $1}' | LC_ALL=C sort | paste -sd, -
}

# Revisão(ões) gravadas no banco (alembic_version), separadas por vírgula; vazio se não houver tabela.
revisao_no_banco() {
  printf 'SELECT version_num FROM %s.alembic_version;\n' "$1" | mysql_exec "$MYSQL_CONTAINER" "$PW_SEGREDO" 2>/dev/null \
    | LC_ALL=C sort | paste -sd, - || true
}

# Migrações entre a revisão "rev" (exclusive) e "ate" (padrão: heads), segundo a imagem ("" = nenhuma). Falha (1)
# se a imagem não conhece as revisões ou se "rev" não é anterior a "ate" (ex.: banco à frente da imagem).
migracoes_pendentes() {
  local img="$1" rev="$2" ate="${3:-heads}" saida
  saida="$(docker run --rm --network none --entrypoint alembic "$img" history -r "${rev}:${ate}" 2>/dev/null)" || return 1
  printf '%s\n' "$saida" | awk -v r="$rev" '$2 == "->" { alvo = $3; sub(/,$/, "", alvo); if (alvo != r) print }'
}

# SQL pela entrada padrão; a senha de root é resolvida dentro do container.
#   mysql_exec <container> <expressão-de-senha> [opções extras do cliente mysql]
mysql_exec() {
  local c="$1" pw="$2"; shift 2
  docker exec -i "$c" sh -c "MYSQL_PWD=$pw exec mysql -uroot -N -B --default-character-set=utf8mb4 $*"
}

# Contagem de linhas de TODAS as tabelas dos 3 bancos: "banco.tabela<TAB>linhas", ordenado.
contagens() {
  local c="$1" pw="$2" tabelas t sql=""
  tabelas="$(printf '%s\n' "SELECT CONCAT(table_schema,'.',table_name) FROM information_schema.tables
    WHERE table_schema IN ('ctrl_core','ctrl_fiscal','ctrl_nfse') AND table_type='BASE TABLE' ORDER BY 1;" \
    | mysql_exec "$c" "$pw")" || return 1
  [[ -n "$tabelas" ]] || { erro "nenhuma tabela encontrada em $c"; return 1; }
  for t in $tabelas; do sql+="SELECT '${t}', COUNT(*) FROM ${t};"$'\n'; done
  printf '%s' "$sql" | mysql_exec "$c" "$pw" | LC_ALL=C sort
}

# CHECKSUM TABLE de todas as tabelas (mesma versão do MySQL dos dois lados): "banco.tabela<TAB>checksum".
checksums() {
  local c="$1" pw="$2" tabelas lista
  tabelas="$(printf '%s\n' "SELECT CONCAT(table_schema,'.',table_name) FROM information_schema.tables
    WHERE table_schema IN ('ctrl_core','ctrl_fiscal','ctrl_nfse') AND table_type='BASE TABLE' ORDER BY 1;" \
    | mysql_exec "$c" "$pw")" || return 1
  lista="$(printf '%s' "$tabelas" | paste -sd, -)"
  printf 'CHECKSUM TABLE %s EXTENDED;\n' "$lista" | mysql_exec "$c" "$pw" | LC_ALL=C sort
}

# Espera um container ficar "healthy" (ou só "running", se não tiver healthcheck).
esperar_saudavel() {
  local c="$1" limite="${2:-180}" i estado
  for ((i = 0; i < limite; i += 3)); do
    estado="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$c" 2>/dev/null || true)"
    case "$estado" in
      healthy|running) return 0 ;;
      # "unhealthy" não é definitivo: o Docker segue checando e volta a "healthy" na primeira checagem boa
      # (partida lenta com pouca CPU). Só desiste no prazo; parado ou morto é definitivo.
      exited|dead) erro "$c: estado $estado"; return 1 ;;
    esac
    sleep 3
  done
  erro "$c: não ficou saudável em ${limite}s (estado: ${estado:-desconhecido})"
  return 1
}
