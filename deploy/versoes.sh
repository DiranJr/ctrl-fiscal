#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — registro das versões EFETIVAMENTE instaladas e restauração de cada serviço à sua própria versão.
#
# Uso:  sudo deploy/versoes.sh registrar [rotulo]
#       sudo deploy/versoes.sh listar
#       sudo deploy/versoes.sh mostrar [registro]
#       sudo deploy/versoes.sh migracoes [VERSAO_NOVA]
#       sudo deploy/versoes.sh restaurar <registro> [serviço ...] [--aceitar-banco-a-frente] [--confirmar]
#
#   registrar  Somente leitura (mais etiquetas de preservação): grava, para cada container do projeto, a imagem
#              configurada, o ID da imagem em uso, a revisão (rótulo OCI) e a arquitetura; a revisão Alembic de
#              cada banco; e VERSAO*, RTC_CALCULATOR_ENABLED e COMPOSE_PROFILES do .env. Nunca sobrescreve um
#              registro: $ESTADO_DIR/versoes/<AAAAMMDDTHHMMSSZ>-<rotulo>.tsv (modo 400), soma em SHA256SUMS.
#   migracoes  Nada é alterado. Para cada banco: revisão gravada, o que a imagem em execução conhece e, com
#              VERSAO_NOVA, as migrações que a versão nova aplicaria. Sai com 1 se a versão nova não conhece a
#              revisão do banco (banco à frente dela): nesse caso não implante.
#   restaurar  Volta cada serviço escolhido (padrão: todos os do registro) à imagem registrada, pelo ID.
#              Recusa tudo se faltar uma imagem ou se um banco não for compatível (veja "Guarda" abaixo).
#
# Por que pelo ID: a VPS recebeu atualizações parciais (serviços recriados com uma VERSAO diferente da do .env;
# etiquetas podem ter sido reaproveitadas). A etiqueta ctrlfiscal/<svc>:<VERSAO> não prova qual imagem roda; o
# ID da imagem do container prova. O "registrar" fixa cada ID numa etiqueta própria ctrlfiscal/<svc>:id-<12 hex>,
# para que a imagem não fique sem nome se outra for carregada com a mesma etiqueta. Ainda assim, NÃO execute
# "docker image prune -a" enquanto um registro puder ser usado para restaurar: ele apaga imagens sem container.
#
# Guarda de migrações (por serviço com banco): a restauração só é aceita se (a) a revisão do banco é a cabeça
# conhecida pela imagem, ou (b) o banco está exatamente na revisão em que estava quando o registro foi feito, com
# essa mesma imagem em execução (volta a um estado que já funcionava). Fora disso, é recusada: código antigo sobre
# esquema novo pode falhar. Com --aceitar-banco-a-frente (decisão do operador, para migrações documentadas como
# compatíveis com a versão anterior, ex.: core 0007 e fiscal 0012 no README), aceita o banco À FRENTE da imagem
# somente se a revisão do banco descende da cabeça da imagem; as migrações à frente são listadas antes da
# confirmação. Migrações nunca são desfeitas e nenhum backup é restaurado por este script.
# O fiscal-worker não traz o Alembic: usa as cabeças da imagem do fiscal-api de mesma revisão.
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

DIR_REG="$ESTADO_DIR/versoes"

uso() { sed -n '2,35p' "$0"; exit "${1:-0}"; }
exigir_root() { [[ "$(id -u)" -eq 0 || -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "execute como root (sudo)"; }

curto() { local i="${1#sha256:}"; printf '%s' "${i:0:12}"; }

# Caminho de um registro: caminho completo, nome do arquivo, prefixo único ou "ultimo".
resolver_registro() {
  local r="$1" achados
  [[ -n "$r" ]] || morrer "informe o registro (deploy/versoes.sh listar)"
  if [[ -f "$r" ]]; then printf '%s' "$r"; return; fi
  [[ -d "$DIR_REG" ]] || morrer "nenhum registro em $DIR_REG"
  if [[ "$r" == "ultimo" ]]; then
    achados="$(find "$DIR_REG" -maxdepth 1 -name '*.tsv' -printf '%f\n' | LC_ALL=C sort | tail -n 1)"
  else
    achados="$(find "$DIR_REG" -maxdepth 1 -name "${r%.tsv}*.tsv" -printf '%f\n' | LC_ALL=C sort)"
  fi
  [[ -n "$achados" ]] || morrer "registro não encontrado: $r"
  [[ "$(printf '%s\n' "$achados" | wc -l)" -eq 1 ]] || morrer "mais de um registro começa com '$r': $(printf '%s ' $achados)"
  printf '%s' "$DIR_REG/$achados"
}

# Confere a soma do registro (arquivo alterado depois de gravado não é usado para restaurar).
conferir_soma() {
  local arq="$1" nome linha
  nome="$(basename "$arq")"
  linha="$(grep -E "  ${nome}\$" "$DIR_REG/SHA256SUMS" 2>/dev/null | tail -n 1 || true)"
  [[ -n "$linha" ]] || morrer "$nome não consta de $DIR_REG/SHA256SUMS"
  (cd "$DIR_REG" && printf '%s\n' "$linha" | sha256sum --quiet -c -) || morrer "$nome foi alterado depois de gravado (soma não confere)"
}

registrar() {
  local rotulo="${1:-manual}" ts arq tmp c svc oneoff nome estado ref id rev arqimg fixa repo b n=0
  [[ "$rotulo" =~ ^[A-Za-z0-9._-]{1,60}$ ]] || morrer "rótulo inválido: '$rotulo' (letras, números, . _ -)"
  install -d -m 700 "$ESTADO_DIR" "$DIR_REG"
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  arq="$DIR_REG/$ts-$rotulo.tsv"
  [[ ! -e "$arq" ]] || morrer "registro já existe: $arq"
  tmp="$(mktemp "$DIR_REG/.registro.XXXXXX")"
  {
    printf '# CTRL Fiscal — registro de versões instaladas (deploy/versoes.sh)\n'
    printf '# criado_em=%s projeto=%s host=%s rotulo=%s\n' "$(date -Is)" "$PROJETO" "$(hostname)" "$rotulo"
    printf '# tipo\tservico\tcontainer\testado\timagem_configurada\timagem_id\tetiqueta_fixa\trevisao\tarquitetura\n'
    for c in $(docker ps -a --filter "label=com.docker.compose.project=$PROJETO" --format '{{.Names}}' | LC_ALL=C sort); do
      IFS='|' read -r svc oneoff nome estado ref id < <(docker inspect -f \
        '{{index .Config.Labels "com.docker.compose.service"}}|{{index .Config.Labels "com.docker.compose.oneoff"}}|{{.Name}}|{{.State.Status}}|{{.Config.Image}}|{{.Image}}' "$c")
      [[ "$oneoff" == "True" ]] && continue
      rev="$(rotulo_imagem "$id" org.opencontainers.image.revision)"
      arqimg="$(docker image inspect -f '{{.Architecture}}' "$id" 2>/dev/null || echo '?')"
      fixa="-"
      if [[ "$ref" == ctrlfiscal/* ]]; then
        repo="${ref%:*}"
        fixa="$repo:id-$(curto "$id")"
        docker tag "$id" "$fixa" || morrer "não foi possível fixar $id em $fixa"
      fi
      printf 'servico\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$svc" "${nome#/}" "$estado" "$ref" "$id" "$fixa" "${rev:--}" "$arqimg"
      n=$((n + 1))
    done
    if container_rodando "$MYSQL_CONTAINER"; then
      for b in "${BANCOS[@]}"; do printf 'banco\t%s\t%s\n' "$b" "$(revisao_no_banco "$b" | sed 's/^$/-/')"; done
    else
      for b in "${BANCOS[@]}"; do printf 'banco\t%s\t?\n' "$b"; done
    fi
    if [[ -f "$ENV_FILE" ]]; then
      grep -E '^(VERSAO[A-Z_]*|RTC_CALCULATOR_ENABLED|COMPOSE_PROFILES)=' "$ENV_FILE" | tr -d '\r' \
        | awk -F= '{k=$1; sub(/^[^=]*=/, ""); printf "env\t%s\t%s\n", k, $0}' || true
    fi
  } > "$tmp"
  container_rodando "$MYSQL_CONTAINER" || aviso "MySQL parado: revisões dos bancos registradas como '?'"
  chmod 400 "$tmp"
  (set -o noclobber; cat "$tmp" > "$arq") || morrer "não foi possível gravar $arq"
  rm -f "$tmp"; chmod 400 "$arq"
  (cd "$DIR_REG" && sha256sum "$(basename "$arq")" >> SHA256SUMS && chmod 600 SHA256SUMS)
  msg "registro gravado: $arq ($n containers)" >&2
  mostrar_arquivo "$arq" >&2
  printf '%s\n' "$arq"
}

mostrar_arquivo() {
  local arq="$1"
  awk -F'\t' '
    /^#/ && NR == 2 { print }
    $1 == "servico" { printf "  %-15s %-8s %-48s id %s  rev %s  %s\n", $2, $4, $5, substr($6, 8, 12), substr($8, 1, 12), $9 }
    $1 == "banco"   { printf "  banco %-11s alembic %s\n", $2, $3 }
    $1 == "env"     { printf "  .env  %s=%s\n", $2, $3 }' "$arq"
}

listar() {
  [[ -d "$DIR_REG" ]] || { msg "nenhum registro em $DIR_REG"; return 0; }
  find "$DIR_REG" -maxdepth 1 -name '*.tsv' -printf '%f\n' | LC_ALL=C sort
}

# ---------------------------------------------------------------------------------------------- migrações
migracoes() {
  local nova="${1:-}" svc banco no_banco img_exec cab_exec img_nova cab_nova pend rc=0 rw ra
  container_rodando "$MYSQL_CONTAINER" || { aviso "MySQL ($MYSQL_CONTAINER) parado: não há revisão para conferir"; [[ -z "$nova" ]] && return 0; }
  [[ -z "$nova" || "$nova" =~ ^[0-9a-f]{7,40}$ ]] || morrer "VERSAO_NOVA inválida: $nova"
  for svc in core-api fiscal-api nfse-api; do
    banco="${BANCO_DO_SERVICO[$svc]}"
    no_banco="$(container_rodando "$MYSQL_CONTAINER" && revisao_no_banco "$banco" || true)"
    img_exec="$(imagem_do_container "${PROJETO}-${svc}-1")"
    msg "$banco: revisão no banco '${no_banco:-nenhuma}'"
    if [[ -n "$img_exec" ]]; then
      cab_exec="$(cabecas_da_imagem "$img_exec")"
      msg "    em execução: $svc id $(curto "$img_exec") rev $(rotulo_imagem "$img_exec" org.opencontainers.image.revision | cut -c1-12) conhece até '${cab_exec:-?}'"
      if [[ -n "$no_banco" && "$no_banco" != "$cab_exec" ]]; then
        if migracoes_pendentes "$img_exec" "$no_banco" >/dev/null; then
          aviso "    a imagem em execução de $svc espera migrações que o banco ainda não tem"
        else
          aviso "    o banco está À FRENTE da imagem em execução de $svc (atualização parcial anterior?)"
        fi
      fi
    else
      msg "    em execução: nenhum container $svc"
    fi
    [[ -n "$nova" ]] || continue
    img_nova="ctrlfiscal/$svc:$nova"
    docker image inspect "$img_nova" >/dev/null 2>&1 || { erro "    imagem $img_nova não carregada (carregue o pacote antes)"; rc=1; continue; }
    cab_nova="$(cabecas_da_imagem "$img_nova")"
    if [[ -z "$no_banco" ]]; then
      msg "    versão $nova: banco sem alembic_version (instalação nova): todas as migrações até '$cab_nova'"
    elif pend="$(migracoes_pendentes "$img_nova" "$no_banco")"; then
      if [[ -z "$pend" ]]; then msg "    versão $nova: nenhuma migração a aplicar (cabeça '$cab_nova')"
      else msg "    versão $nova aplicaria:"; printf '%s\n' "$pend" | sed 's/^/        /'; fi
    else
      erro "    versão $nova NÃO conhece a revisão '$no_banco' de $banco (banco à frente dela): não implante"
      rc=1
    fi
  done
  # fiscal-worker e fiscal-api usam o mesmo banco e o mesmo código: avisa se estão em revisões diferentes.
  rw="$(rotulo_imagem "$(imagem_do_container "${PROJETO}-fiscal-worker-1")" org.opencontainers.image.revision)"
  ra="$(rotulo_imagem "$(imagem_do_container "${PROJETO}-fiscal-api-1")" org.opencontainers.image.revision)"
  if [[ -n "$rw" && -n "$ra" && "$rw" != "$ra" ]]; then
    aviso "fiscal-worker (rev ${rw:0:12}) e fiscal-api (rev ${ra:0:12}) estão em revisões diferentes"
  fi
  return $rc
}

# ---------------------------------------------------------------------------------------------- restaurar
# Cabeças para a guarda de um serviço restaurado: a própria imagem; para o worker, a imagem do fiscal-api de mesma
# revisão (do próprio registro ou, se não houver, entre as imagens locais).
cabecas_para() {
  local svc="$1" id="$2" reg="$3" rev par
  if [[ "$svc" != "fiscal-worker" ]]; then cabecas_da_imagem "$id"; return; fi
  rev="$(rotulo_imagem "$id" org.opencontainers.image.revision)"
  [[ -n "$rev" ]] || return 0
  par="$(awk -F'\t' -v r="$rev" '$1 == "servico" && $2 == "fiscal-api" && $8 == r {print $6; exit}' "$reg")"
  if [[ -z "$par" ]]; then
    par="$(docker images --no-trunc --filter "label=org.opencontainers.image.revision=$rev" --format '{{.Repository}} {{.ID}}' \
      | awk '$1 == "ctrlfiscal/fiscal-api" {print $2; exit}')"
  fi
  [[ -n "$par" ]] && cabecas_da_imagem "$par"
}

restaurar() {
  local reg="" confirmar=false frente_ok=false escolhidos=() a
  for a in "$@"; do
    case "$a" in
      --confirmar) confirmar=true ;;
      --aceitar-banco-a-frente) frente_ok=true ;;
      -*) morrer "opção desconhecida: $a" ;;
      *) if [[ -z "$reg" ]]; then reg="$a"; else escolhidos+=("$a"); fi ;;
    esac
  done
  reg="$(resolver_registro "$reg")"
  conferir_soma "$reg"
  msg "registro: $reg"
  mostrar_arquivo "$reg"

  # Linhas "servico" com imagem ctrlfiscal/* (mysql e gateway são fixados por digest e não mudam).
  local -A ID=() FIXA=() ESTADO=()
  local svc estado ref id fixa tipo
  while IFS=$'\t' read -r tipo svc _ estado ref id fixa _; do
    [[ "$tipo" == "servico" && "$fixa" != "-" ]] || continue
    # core-migrate/fiscal-migrate/nfse-migrate não ficam em execução e usam a imagem do próprio serviço.
    [[ "$svc" == *-migrate ]] && continue
    ID[$svc]="$id"; FIXA[$svc]="$fixa"; ESTADO[$svc]="$estado"
  done < "$reg"
  # Ex.: o registro "antes" da PRIMEIRA instalação (nada instalado ainda). Sem isto, o printf abaixo daria uma
  # linha vazia como serviço e o bash pararia com "bad array subscript".
  [[ ${#ID[@]} -gt 0 ]] || morrer "o registro $(basename "$reg") não tem serviços ctrlfiscal/* para restaurar (registro de antes da primeira instalação?)"
  if [[ ${#escolhidos[@]} -eq 0 ]]; then
    mapfile -t escolhidos < <(printf '%s\n' "${!ID[@]}" | LC_ALL=C sort)
  fi
  [[ ${#escolhidos[@]} -gt 0 ]] || morrer "o registro não tem serviços ctrlfiscal/* para restaurar"

  container_rodando "$MYSQL_CONTAINER" || morrer "MySQL parado: não há como conferir as migrações"
  local problemas=0 banco no_banco no_reg cab atual s img_dono frente
  local -A DONO=([ctrl_core]=core-api [ctrl_fiscal]=fiscal-api [ctrl_nfse]=nfse-api)
  printf '\n%-15s %-14s %-14s %s\n' "serviço" "atual" "restaurar" "conferência"
  for s in "${escolhidos[@]}"; do
    [[ -n "${ID[$s]:-}" ]] || { erro "$s não consta do registro com imagem ctrlfiscal/*"; problemas=1; continue; }
    [[ "${FIXA[$s]}" == "ctrlfiscal/$s:id-"* ]] || { erro "$s: etiqueta inesperada ${FIXA[$s]}"; problemas=1; continue; }
    atual="$(imagem_do_container "${PROJETO}-${s}-1")"
    if ! docker image inspect "${ID[$s]}" >/dev/null 2>&1; then
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" "IMAGEM AUSENTE (carregue o pacote daquela versão)"
      problemas=1; continue
    fi
    banco="${BANCO_DO_SERVICO[$s]:-}"
    if [[ -z "$banco" ]]; then
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" "sem banco"
      continue
    fi
    no_banco="$(revisao_no_banco "$banco")"
    no_reg="$(awk -F'\t' -v b="$banco" '$1 == "banco" && $2 == b {print $3}' "$reg")"
    cab="$(cabecas_para "$s" "${ID[$s]}" "$reg")"
    if [[ -n "$cab" && "$no_banco" == "$cab" ]]; then
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" "$banco em '$no_banco' = cabeça da imagem"
    elif [[ -n "$no_banco" && "$no_banco" == "$no_reg" && "${ESTADO[$s]}" == "running" ]]; then
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" \
        "$banco em '$no_banco', igual ao registro, com esta imagem em execução (imagem conhece até '${cab:-?}')"
    elif $frente_ok && [[ -n "$cab" && -n "$no_banco" && "$cab" != *,* ]] \
        && img_dono="$(imagem_do_container "${PROJETO}-${DONO[$banco]}-1")" && [[ -n "$img_dono" ]] \
        && frente="$(migracoes_pendentes "$img_dono" "$cab" "$no_banco")" && [[ -n "$frente" ]]; then
      # O banco descende da cabeça da imagem (conferido pelo Alembic da imagem que hoje usa esse banco).
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" \
        "ACEITO (--aceitar-banco-a-frente): $banco em '$no_banco', imagem conhece até '$cab'; à frente dela:"
      printf '%s\n' "$frente" | sed 's/^/        /'
    else
      printf '%-15s %-14s %-14s %s\n' "$s" "$(curto "$atual")" "$(curto "${ID[$s]}")" \
        "RECUSADO: $banco em '${no_banco:-?}'; imagem conhece até '${cab:-?}'; no registro '${no_reg:-?}'"
      problemas=1
    fi
  done
  echo
  if [[ $problemas -ne 0 ]]; then
    erro "restauração RECUSADA (nada foi alterado). Escolha só os serviços aceitos ou corrija para frente."
    erro "Migrações não são desfeitas e backup não é restaurado sobre documentos fiscais novos."
    exit 1
  fi

  # Calculadora: o registro guarda se estava ligada. Restaurar tudo a partir de um registro com ela desligada
  # desliga-a antes (indisponibilidade explícita: 503 RTC_DISABLED). Religar exige deploy/rtc.sh habilitar.
  local rtc_reg rtc_agora desligar_rtc=false
  rtc_reg="$(awk -F'\t' '$1 == "env" && $2 == "RTC_CALCULATOR_ENABLED" {v = $3} END {print v}' "$reg")"
  rtc_agora="$(env_valor RTC_CALCULATOR_ENABLED false)"
  if [[ "$rtc_agora" == "true" && "$rtc_reg" != "true" ]]; then
    desligar_rtc=true
    msg "a calculadora RTC estava desligada no registro e será DESLIGADA (deploy/rtc.sh desabilitar)"
  elif [[ "$rtc_agora" != "true" && "$rtc_reg" == "true" ]]; then
    aviso "a calculadora RTC estava ligada no registro; ela continua desligada (para religar: deploy/rtc.sh habilitar)"
  fi
  if ! perfil_ativo; then msg "ambiente EM ESPERA: o fiscal-worker recebe a versão, mas continua parado"; fi

  if ! $confirmar; then
    read -r -p "Restaurar os serviços acima às imagens do registro? Digite RESTAURAR: " resp
    [[ "$resp" == "RESTAURAR" ]] || morrer "cancelado pelo operador"
  fi

  local antes subir=()
  antes="$(registrar antes-restaurar 2>/dev/null)"
  msg "estado atual registrado antes da restauração: $antes"
  if $desligar_rtc; then "$RAIZ/deploy/rtc.sh" desabilitar --confirmar || morrer "falha ao desligar a calculadora RTC"; fi

  for s in "${escolhidos[@]}"; do
    docker tag "${ID[$s]}" "${FIXA[$s]}"
    env_definir "$(var_versao "$s")" "${FIXA[$s]##*:}"
    case "$s" in
      fiscal-worker) perfil_ativo && subir+=("$s") ;;
      rtc-calculator) [[ "$(env_valor RTC_CALCULATOR_ENABLED false)" == "true" ]] && subir+=("$s") ;;
      *) [[ "${ESTADO[$s]}" == "running" ]] && subir+=("$s") ;;
    esac
  done
  # Variáveis do ambiente do operador teriam precedência sobre o .env.
  for s in "${SERVICOS_VERSIONADOS[@]}"; do unset "$(var_versao "$s")"; done
  unset VERSAO
  if [[ ${#subir[@]} -gt 0 ]]; then dc up -d --no-deps --no-build "${subir[@]}"; fi
  perfil_ativo || dc stop fiscal-worker >/dev/null 2>&1 || true

  local falhou=0
  for s in "${subir[@]}"; do
    esperar_saudavel "${PROJETO}-${s}-1" 240 || falhou=1
    atual="$(imagem_do_container "${PROJETO}-${s}-1")"
    if [[ "$atual" != "${ID[$s]}" ]]; then erro "$s em execução com $(curto "$atual"), esperado $(curto "${ID[$s]}")"; falhou=1
    else msg "$s em execução com a imagem registrada $(curto "${ID[$s]}")"; fi
  done
  local depois
  depois="$(registrar depois-restaurar 2>/dev/null)"
  printf '%s\t%s\t%s\t%s\n' "$(date -Is)" "restaurar:$(basename "$reg")" "$(printf '%s,' "${escolhidos[@]}" | sed 's/,$//')" \
    "$([[ $falhou -eq 0 ]] && echo ok || echo FALHA)" >> "$ESTADO_DIR/historico-implantacoes.tsv"
  msg "estado depois da restauração: $depois"
  [[ $falhou -eq 0 ]] || morrer "restauração concluída com falha; veja docker compose -p $PROJETO logs --tail 200 <serviço>"
  msg "restauração concluída"
}

# ---------------------------------------------------------------------------------------------- principal
cmd="${1:-}"; [[ $# -gt 0 ]] && shift
case "$cmd" in
  registrar) exigir_root; exigir_comando docker sha256sum; registrar "$@" ;;
  listar) listar ;;
  mostrar) mostrar_arquivo "$(resolver_registro "${1:-ultimo}")" ;;
  migracoes) exigir_root; exigir_comando docker; migracoes "$@" ;;
  restaurar) exigir_root; exigir_comando docker sha256sum; [[ -f "$ENV_FILE" ]] || morrer "$ENV_FILE ausente"; restaurar "$@" ;;
  -h|--help|"") uso ;;
  *) erro "comando desconhecido: $cmd"; uso 1 ;;
esac
