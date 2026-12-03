#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — calculadora RTC (conferência IBS/CBS): verificar, habilitar, desabilitar. Manual.
#
# Uso:  sudo deploy/rtc.sh estado
#       sudo deploy/rtc.sh verificar   [ETIQUETA] [--fiscal-api <imagem>]
#       sudo deploy/rtc.sh habilitar   [ETIQUETA] [--confirmar]
#       sudo deploy/rtc.sh desabilitar [--confirmar]
#
#   ETIQUETA   da imagem ctrlfiscal/rtc-calculator (padrão: VERSAO_RTC_CALCULATOR ou VERSAO do .env).
#
#   verificar  NÃO altera os serviços em execução. Confere (1) a imagem carregada e, se o manifesto do pacote
#              estiver em $PACOTES_DIR, a mesma configuração (id=: o ID no armazenamento clássico do Docker; no
#              armazenamento containerd o ID é o digest do manifesto OCI, e a configuração que ele aponta é lida
#              do próprio daemon); (2) a arquitetura da VPS; (3) a revisão: rótulo OCI igual ao do
#              fiscal-api que vai usá-la (mesmo commit) e rótulo da Receita igual a $RTC_REVISAO_OFICIAL;
#              (4) a prontidão: sobe a imagem num container TEMPORÁRIO, numa rede interna temporária, com as
#              mesmas restrições do Compose, e chama a calculadora a partir da imagem do fiscal-api, com o mesmo
#              cliente do fiscal-api (deploy/rtc-sonda.py: indicadores + base 14.152,50). Remove o temporário.
#   habilitar  Faz o "verificar" e, só se passar: grava RTC_CALCULATOR_ENABLED=true, sobe o rtc-calculator e
#              recria SOMENTE o fiscal-api com a sobreposição; confere a variável no fiscal-api, a rede interna,
#              a ausência de porta publicada e a sonda de DENTRO do fiscal-api. Se algo falhar depois da troca,
#              desabilita sozinho (volta à indisponibilidade explícita) e sai com erro.
#   desabilitar  RTC_CALCULATOR_ENABLED=false, recria o fiscal-api sem a sobreposição, remove o container e a
#              rede da calculadora e confere, com a mesma função do fiscal-api (env_bool), que ela está desligada.
#              A tela "Conferir IBS/CBS" passa a responder "Calculadora indisponível — não habilitada" (503
#              RTC_DISABLED) e não mostra resultado anterior. Nenhum dado fiscal depende da calculadora.
#
# O fiscal-api fica alguns segundos indisponível ao ser recriado (habilitar/desabilitar). Registros de versão são
# gravados antes e depois (deploy/versoes.sh). Resultado de cada verificação: $ESTADO_DIR/rtc-verificacoes.tsv.
# =============================================================================================================
set -euo pipefail
# shellcheck source=deploy/comum.sh
source "$(dirname "${BASH_SOURCE[0]}")/comum.sh"

SONDA="$RAIZ/deploy/rtc-sonda.py"
URL_INTERNA="http://rtc-calculator:8080/api/calculadora"
FISCAL_API="${PROJETO}-fiscal-api-1"
RTC_CONTAINER="${PROJETO}-rtc-calculator-1"

uso() { sed -n '2,32p' "$0"; exit "${1:-0}"; }
exigir_root() { [[ "$(id -u)" -eq 0 || -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "execute como root (sudo)"; }
etiqueta_padrao() { env_valor VERSAO_RTC_CALCULATOR "$(env_valor VERSAO)"; }

registrar_verificacao() {
  install -d -m 700 "$ESTADO_DIR"
  printf '%s\t%s\t%s\t%s\n' "$(date -Is)" "$1" "$2" "$3" >> "$ESTADO_DIR/rtc-verificacoes.tsv"
}

# Digest da configuração apontada pelo manifesto OCI cujo digest é o ID ($2) da imagem $1, lido do próprio daemon
# (docker save). No armazenamento containerd (padrão nas instalações novas do Docker 29) o ID de uma imagem é o
# digest do seu manifesto, não o da configuração gravado em id= pelo empacotar-imagens.sh. Só aceita um blob cujo
# sha256 é o próprio ID e que seja um manifesto de imagem (config + layers, sem "manifests" de índice).
configuracao_do_manifesto() {
  local img="$1" id="$2" hex tmp blob cfg
  [[ "$id" =~ ^sha256:([0-9a-f]{64})$ ]] || return 1
  hex="${BASH_REMATCH[1]}"
  tmp="$(mktemp)"
  if ! docker save "$img" | tar -xOf - "blobs/sha256/$hex" > "$tmp" 2>/dev/null \
     || [[ "$(sha256sum < "$tmp" | cut -d' ' -f1)" != "$hex" ]]; then
    rm -f "$tmp"; return 1
  fi
  blob="$(tr -d ' \t\r\n' < "$tmp")"; rm -f "$tmp"
  [[ "$blob" == *'"config":{'* && "$blob" == *'"layers":['* && "$blob" != *'"manifests":['* ]] || return 1
  cfg="$(printf '%s' "$blob" | grep -oE '"config":\{[^}]*\}' | grep -oE 'sha256:[0-9a-f]{64}' | head -n 1)"
  [[ -n "$cfg" ]] || return 1
  printf '%s\n' "$cfg"
}

# Se a calculadora está ligada para o fiscal-api, avaliado DENTRO do container com a mesma função da aplicação.
rtc_ligada_no_fiscal_api() {
  docker exec "$FISCAL_API" python -c \
    "import sys; from ctrl_common.config import env_bool; sys.exit(0 if env_bool('RTC_CALCULATOR_ENABLED', False) else 1)"
}

verificar() {
  local tag="" fiscal_img="" a
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --fiscal-api) fiscal_img="${2:?informe a imagem do fiscal-api}"; shift 2 ;;
      -*) morrer "opção desconhecida: $1" ;;
      *) tag="$1"; shift ;;
    esac
  done
  tag="${tag:-$(etiqueta_padrao)}"
  [[ -n "$tag" ]] || morrer "sem etiqueta: informe-a ou defina VERSAO no .env"
  local img="ctrlfiscal/rtc-calculator:$tag" id arq rev oficial manif esperado cfg
  msg "verificando $img"

  # 1. imagem
  id="$(docker image inspect -f '{{.Id}}' "$img" 2>/dev/null)" || morrer "imagem ausente: $img (carregue o pacote gerado com INCLUDE_RTC=true)"
  manif="$PACOTES_DIR/ctrlfiscal-imagens-$tag.txt"
  if [[ -f "$manif" ]]; then
    esperado="$(grep -E "^imagem=$img " "$manif" | sed -E 's/.* id=([^ ]+).*/\1/' || true)"
    [[ -n "$esperado" ]] || morrer "o manifesto $manif não lista $img"
    if [[ "$esperado" == "$id" ]]; then
      msg "  imagem: $id (confere com $manif)"
    else
      cfg="$(configuracao_do_manifesto "$img" "$id")" || \
        morrer "ID de $img ($id) difere do manifesto do pacote ($esperado) e não é um manifesto OCI de imagem"
      [[ "$cfg" == "$esperado" ]] || morrer "configuração de $img ($cfg, manifesto OCI $id) difere do manifesto do pacote ($esperado)"
      msg "  imagem: configuração $cfg (confere com $manif); ID $id = digest do manifesto OCI dessa configuração"
    fi
  else
    msg "  imagem: $id (manifesto $manif não encontrado: ID não comparado)"
  fi
  # 2. arquitetura
  arq="$(docker image inspect -f '{{.Architecture}}' "$img")"
  [[ "$arq" == "$(arquitetura_vps)" ]] || morrer "arquitetura da imagem ($arq) difere da VPS ($(arquitetura_vps))"
  msg "  arquitetura: $arq"
  # 3. revisões
  if [[ -z "$fiscal_img" ]]; then
    fiscal_img="$(imagem_do_container "$FISCAL_API")"
    [[ -n "$fiscal_img" ]] || morrer "fiscal-api não está em execução; informe --fiscal-api <imagem>"
  fi
  docker image inspect "$fiscal_img" >/dev/null 2>&1 || morrer "imagem do fiscal-api ausente: $fiscal_img"
  rev="$(rotulo_imagem "$img" org.opencontainers.image.revision)"
  oficial="$(rotulo_imagem "$img" br.gov.receitafederal.rtc.revision)"
  [[ -n "$rev" ]] || morrer "imagem sem rótulo org.opencontainers.image.revision (não veio do empacotar-imagens.sh)"
  if [[ "$tag" =~ ^[0-9a-f]{7,40}$ ]]; then [[ "$rev" == "$tag"* ]] || morrer "revisão da imagem ($rev) não corresponde à etiqueta $tag"; fi
  [[ "$rev" == "$(rotulo_imagem "$fiscal_img" org.opencontainers.image.revision)" ]] || \
    morrer "calculadora (rev ${rev:0:12}) e fiscal-api $fiscal_img (rev $(rotulo_imagem "$fiscal_img" org.opencontainers.image.revision | cut -c1-12)) são de commits diferentes"
  [[ "$oficial" == "$RTC_REVISAO_OFICIAL" ]] || morrer "revisão oficial da calculadora '$oficial' difere da fixada ($RTC_REVISAO_OFICIAL)"
  msg "  revisão: $rev (igual à do fiscal-api); código da Receita: $oficial"

  # 4. prontidão, isolada dos serviços em execução
  local rede="${PROJETO}_rtc-verificacao" tmpc="${PROJETO}-rtc-verificacao" ok=0
  docker rm -f "$tmpc" >/dev/null 2>&1 || true
  docker network rm "$rede" >/dev/null 2>&1 || true
  docker network create --internal "$rede" >/dev/null
  # Mesmas restrições de deploy/compose.rtc.yaml (manter em sincronia).
  docker run -d --name "$tmpc" --network "$rede" --network-alias rtc-calculator --read-only --tmpfs /tmp \
    --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges:true --memory 1024m --cpus 1.0 "$img" >/dev/null
  msg "  prontidão: aguardando a calculadora temporária (a JVM leva cerca de 40 s)"
  if docker run --rm -i --network "$rede" --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true \
      -e RTC_CALCULATOR_URL="$URL_INTERNA" -e RTC_SONDA_PRAZO=240 -e PYTHONDONTWRITEBYTECODE=1 \
      --entrypoint python "$fiscal_img" - < "$SONDA"; then
    ok=1
  else
    docker logs --tail 30 "$tmpc" >&2 2>&1 || true
  fi
  docker rm -f "$tmpc" >/dev/null 2>&1 || true
  docker network rm "$rede" >/dev/null 2>&1 || true
  if [[ $ok -ne 1 ]]; then
    registrar_verificacao "$img" "$id" "FALHA-prontidao"
    morrer "a calculadora $img não respondeu corretamente: NÃO habilite"
  fi
  registrar_verificacao "$img" "$id" "ok"
  msg "verificação aprovada: $img ($id)"
}

desabilitar() {
  local confirmar=false a falhou=0
  for a in "$@"; do case "$a" in --confirmar) confirmar=true ;; *) morrer "opção desconhecida: $a" ;; esac; done
  if ! $confirmar; then
    read -r -p "Desligar a calculadora RTC (fiscal-api será recriado)? Digite DESABILITAR: " resp
    [[ "$resp" == "DESABILITAR" ]] || morrer "cancelado pelo operador"
  fi
  "$RAIZ/deploy/versoes.sh" registrar antes-rtc-desabilitar >/dev/null 2>&1 || aviso "não foi possível registrar as versões antes"
  env_definir RTC_CALCULATOR_ENABLED false
  dc up -d --no-deps --no-build --force-recreate fiscal-api
  CTRL_FORCAR_RTC=1 dc rm -s -f rtc-calculator >/dev/null 2>&1 || true
  docker rm -f "$RTC_CONTAINER" >/dev/null 2>&1 || true
  docker network rm "$RTC_REDE" >/dev/null 2>&1 || true
  esperar_saudavel "$FISCAL_API" 240 || falhou=1
  if rtc_ligada_no_fiscal_api; then erro "o fiscal-api ainda vê RTC_CALCULATOR_ENABLED ligada"; falhou=1; fi
  if docker inspect "$RTC_CONTAINER" >/dev/null 2>&1; then erro "o container $RTC_CONTAINER ainda existe"; falhou=1; fi
  "$RAIZ/deploy/versoes.sh" registrar depois-rtc-desabilitar >/dev/null 2>&1 || true
  registrar_verificacao "-" "-" "$([[ $falhou -eq 0 ]] && echo desabilitada || echo FALHA-desabilitar)"
  [[ $falhou -eq 0 ]] || morrer "desligamento com falha; confira: docker compose -p $PROJETO ps"
  msg "calculadora RTC DESLIGADA: o fiscal-api responde 503 RTC_DISABLED na conferência IBS/CBS"
}

habilitar() {
  local confirmar=false tag="" a
  for a in "$@"; do
    case "$a" in --confirmar) confirmar=true ;; -*) morrer "opção desconhecida: $a" ;; *) tag="$a" ;; esac
  done
  tag="${tag:-$(etiqueta_padrao)}"
  container_rodando "$FISCAL_API" || morrer "fiscal-api não está em execução"
  verificar "$tag"
  if ! $confirmar; then
    read -r -p "Ligar a calculadora ctrlfiscal/rtc-calculator:$tag para o fiscal-api? Digite HABILITAR: " resp
    [[ "$resp" == "HABILITAR" ]] || morrer "cancelado pelo operador"
  fi
  "$RAIZ/deploy/versoes.sh" registrar antes-rtc-habilitar >/dev/null 2>&1 || aviso "não foi possível registrar as versões antes"
  if [[ "$tag" == "$(env_valor VERSAO)" ]]; then env_remover VERSAO_RTC_CALCULATOR; else env_definir VERSAO_RTC_CALCULATOR "$tag"; fi
  unset VERSAO_RTC_CALCULATOR VERSAO
  env_definir RTC_CALCULATOR_ENABLED true

  local falhou=0 id_esperado id
  id_esperado="$(docker image inspect -f '{{.Id}}' "ctrlfiscal/rtc-calculator:$tag")"
  dc up -d --no-deps --no-build rtc-calculator || falhou=1
  [[ $falhou -eq 0 ]] && { dc up -d --no-deps --no-build fiscal-api || falhou=1; }
  [[ $falhou -eq 0 ]] && { esperar_saudavel "$FISCAL_API" 240 || falhou=1; }
  if [[ $falhou -eq 0 ]]; then
    id="$(imagem_do_container "$RTC_CONTAINER")"
    [[ "$id" == "$id_esperado" ]] || { erro "rtc-calculator com imagem $id, esperada $id_esperado"; falhou=1; }
    [[ "$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$RTC_CONTAINER")" =~ ^(\{\}|null)$ ]] || \
      { erro "rtc-calculator com porta publicada"; falhou=1; }
    [[ "$(docker network inspect -f '{{.Internal}}' "$RTC_REDE" 2>/dev/null)" == "true" ]] || { erro "rede $RTC_REDE não é interna"; falhou=1; }
    rtc_ligada_no_fiscal_api || { erro "o fiscal-api não vê RTC_CALCULATOR_ENABLED ligada"; falhou=1; }
  fi
  if [[ $falhou -eq 0 ]]; then
    msg "sonda de dentro do fiscal-api (mesma rede e URL configurada)"
    docker exec -i -e RTC_SONDA_PRAZO=240 -e PYTHONDONTWRITEBYTECODE=1 "$FISCAL_API" python - < "$SONDA" || falhou=1
  fi
  if [[ $falhou -ne 0 ]]; then
    erro "falha depois da troca: desligando a calculadora para voltar à indisponibilidade explícita"
    desabilitar --confirmar || true
    registrar_verificacao "ctrlfiscal/rtc-calculator:$tag" "$id_esperado" "FALHA-habilitar"
    exit 1
  fi
  "$RAIZ/deploy/versoes.sh" registrar depois-rtc-habilitar >/dev/null 2>&1 || true
  registrar_verificacao "ctrlfiscal/rtc-calculator:$tag" "$id_esperado" "habilitada"
  msg "calculadora RTC LIGADA: ctrlfiscal/rtc-calculator:$tag ($id_esperado)"
}

estado() {
  msg ".env: RTC_CALCULATOR_ENABLED=$(env_valor RTC_CALCULATOR_ENABLED '(ausente = false)') VERSAO_RTC_CALCULATOR=$(env_valor VERSAO_RTC_CALCULATOR '(ausente)')"
  if container_rodando "$FISCAL_API"; then
    if rtc_ligada_no_fiscal_api; then msg "fiscal-api: calculadora LIGADA"; else msg "fiscal-api: calculadora desligada (503 RTC_DISABLED)"; fi
  else
    msg "fiscal-api: parado"
  fi
  if docker inspect "$RTC_CONTAINER" >/dev/null 2>&1; then
    local id; id="$(imagem_do_container "$RTC_CONTAINER")"
    msg "rtc-calculator: $(docker inspect -f '{{.State.Status}} {{.Config.Image}}' "$RTC_CONTAINER") id $id rev $(rotulo_imagem "$id" org.opencontainers.image.revision | cut -c1-12)"
  else
    msg "rtc-calculator: sem container"
  fi
  [[ -s "$ESTADO_DIR/rtc-verificacoes.tsv" ]] && msg "última verificação: $(tail -n 1 "$ESTADO_DIR/rtc-verificacoes.tsv")"
  return 0
}

cmd="${1:-}"; [[ $# -gt 0 ]] && shift
case "$cmd" in
  estado) estado ;;
  verificar) exigir_root; exigir_comando docker; verificar "$@" ;;
  habilitar) exigir_root; exigir_comando docker; [[ -f "$ENV_FILE" ]] || morrer "$ENV_FILE ausente"; habilitar "$@" ;;
  desabilitar) exigir_root; exigir_comando docker; [[ -f "$ENV_FILE" ]] || morrer "$ENV_FILE ausente"; desabilitar "$@" ;;
  -h|--help|"") uso ;;
  *) erro "comando desconhecido: $cmd"; uso 1 ;;
esac
