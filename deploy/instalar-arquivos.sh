#!/usr/bin/env bash
# =============================================================================================================
# CTRL Fiscal — instala na VPS os arquivos de implantação de um pacote gerado por deploy/empacotar-arquivos.sh.
# Roda de DENTRO da pasta extraída do pacote (ctrlfiscal-deploy-<V>/).
#
# Uso:  sudo ./instalar-arquivos.sh [--app /opt/ctrlfiscal/app] [--estado /opt/ctrlfiscal/estado]
#                                   (padrão: só CONFERE e mostra o plano; nada é alterado)
#       sudo ./instalar-arquivos.sh --aplicar [...]           instala, com cópia dos arquivos substituídos
#       sudo ./instalar-arquivos.sh --desfazer <pasta-de-copia> [...]   volta os arquivos daquela cópia
#
# Para cada arquivo do MANIFESTO.tsv:
#   IGUAL       já está na versão do pacote                       -> nada a fazer
#   NOVO        não existe na instalação                          -> criado
#   SUBSTITUIR  existe e é uma versão publicada antes (CONHECIDOS.tsv) -> copiado para a pasta de cópia e trocado
#   DIVERGENTE  existe e não é nenhuma versão publicada (alteração local) -> NADA é instalado; compare com
#               diff -u <app>/<arquivo> arquivos/<arquivo>, decida e repita
# Nunca toca em .env, segredos, certificados, dados, backups ou pacotes: só nos caminhos do manifesto, que precisam
# estar em deploy/ (ou ser compose.yaml, LICENSE, README.md). Não reinicia nada: os serviços continuam como estão
# até o implantar.sh / rtc.sh / rollback.sh.
# =============================================================================================================
set -euo pipefail

APP=/opt/ctrlfiscal/app; ESTADO=/opt/ctrlfiscal/estado; MODO=conferir; DESFAZER=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --app) APP="${2:?}"; shift 2 ;;
    --estado) ESTADO="${2:?}"; shift 2 ;;
    --aplicar) MODO=aplicar; shift ;;
    --desfazer) MODO=desfazer; DESFAZER="${2:?informe a pasta de cópia}"; shift 2 ;;
    -h|--help) sed -n '2,21p' "$0"; exit 0 ;;
    *) echo "opção desconhecida: $1" >&2; exit 1 ;;
  esac
done
msg() { printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"; }
morrer() { printf '[%s] ERRO: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; exit 1; }
[[ "$(id -u)" -eq 0 || -n "${CTRL_VALIDACAO_ISOLADA:-}" ]] || morrer "execute como root (sudo)"
for c in sha256sum awk install; do command -v "$c" >/dev/null || morrer "comando ausente: $c"; done
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PKG"
[[ -f MANIFESTO.tsv && -f CONHECIDOS.tsv && -f SHA256SUMS && -d arquivos ]] || morrer "rode de dentro da pasta extraída do pacote"
[[ -d "$APP/deploy" && -f "$APP/compose.yaml" ]] || morrer "$APP não parece a instalação do CTRL Fiscal (falta deploy/ ou compose.yaml)"

caminho_permitido() {
  local f="$1" b
  b="$(basename "$f")"
  [[ "$f" != *..* && "$f" != /* && "$b" != .env* ]] || return 1
  # Arquivo de segredo nunca. Única exceção: o script que GERA os segredos (código, não dado; nunca os lê).
  if [[ "$f" == *segredo* || "$f" == *secret* ]]; then [[ "$f" == deploy/gerar-segredos.sh ]] || return 1; fi
  [[ "$f" =~ ^deploy/[A-Za-z0-9._/-]+$ || "$f" == compose.yaml || "$f" == LICENSE || "$f" == README.md ]]
}

# ---------------------------------------------------------------------------------------------- desfazer
if [[ "$MODO" == desfazer ]]; then
  [[ -f "$DESFAZER/ORIGINAIS.tsv" ]] || morrer "$DESFAZER não é uma pasta de cópia deste instalador"
  (cd "$DESFAZER" && sha256sum --quiet -c SHA256SUMS) || morrer "a cópia em $DESFAZER não confere (SHA256SUMS)"
  while IFS=$'\t' read -r acao f modo; do
    caminho_permitido "$f" || morrer "caminho recusado: $f"
    case "$acao" in
      SUBSTITUIR) install -m "$modo" "$DESFAZER/arquivos/$f" "$APP/$f"; msg "restaurado: $f" ;;
      NOVO) rm -f -- "$APP/$f"; msg "removido (era novo): $f" ;;
    esac
  done < "$DESFAZER/ORIGINAIS.tsv"
  msg "arquivos de $DESFAZER restaurados em $APP"
  exit 0
fi

# ---------------------------------------------------------------------------------------------- conferir
sha256sum --quiet -c SHA256SUMS || morrer "o conteúdo do pacote não confere com SHA256SUMS"
msg "pacote $(grep '^commit=' VERSAO.txt | cut -d= -f2) conferido; instalação: $APP"
declare -A ACAO=() MODO_DE=()
divergentes=0
printf '\n%-11s %-34s %s\n' "ação" "arquivo" "detalhe"
while IFS=$'\t' read -r f novo modo; do
  caminho_permitido "$f" || morrer "caminho recusado no manifesto: $f"
  [[ "$(sha256sum < "arquivos/$f" | cut -d' ' -f1)" == "$novo" ]] || morrer "arquivos/$f não confere com o manifesto"
  MODO_DE[$f]="$modo"
  if [[ ! -e "$APP/$f" ]]; then
    ACAO[$f]=NOVO; printf '%-11s %-34s %s\n' NOVO "$f" "modo $modo"
    continue
  fi
  atual="$(sha256sum < "$APP/$f" | cut -d' ' -f1)"
  if [[ "$atual" == "$novo" ]]; then
    ACAO[$f]=IGUAL; printf '%-11s %-34s %s\n' IGUAL "$f" ""
  elif conhecido="$(awk -F'\t' -v f="$f" -v h="$atual" '$1 == f && $2 == h {print $3; exit}' CONHECIDOS.tsv)" && [[ -n "$conhecido" ]]; then
    ACAO[$f]=SUBSTITUIR; printf '%-11s %-34s %s\n' SUBSTITUIR "$f" "instalado = versão de $conhecido"
  else
    ACAO[$f]=DIVERGENTE; divergentes=1
    printf '%-11s %-34s %s\n' DIVERGENTE "$f" "alteração local (sha256 ${atual:0:12}): diff -u $APP/$f $PKG/arquivos/$f"
  fi
done < MANIFESTO.tsv
echo
if [[ $divergentes -ne 0 ]]; then
  morrer "há arquivos DIVERGENTES: nada foi instalado. Compare (diff -u acima), preserve o que for local e repita."
fi
[[ "$MODO" == aplicar ]] || { msg "somente conferência: nada foi alterado. Para instalar: $0 --aplicar"; exit 0; }

# ---------------------------------------------------------------------------------------------- aplicar
COPIA="$ESTADO/arquivos-$(date -u +%Y%m%dT%H%M%SZ)"
install -d -m 700 "$ESTADO" "$COPIA" "$COPIA/arquivos"
: > "$COPIA/ORIGINAIS.tsv"
for f in "${!ACAO[@]}"; do
  case "${ACAO[$f]}" in
    SUBSTITUIR)
      install -d "$COPIA/arquivos/$(dirname "$f")"
      cp -p -- "$APP/$f" "$COPIA/arquivos/$f"
      printf 'SUBSTITUIR\t%s\t%s\n' "$f" "$(stat -c %a "$APP/$f")" >> "$COPIA/ORIGINAIS.tsv" ;;
    NOVO) printf 'NOVO\t%s\t-\n' "$f" >> "$COPIA/ORIGINAIS.tsv" ;;
  esac
done
cp MANIFESTO.tsv VERSAO.txt "$COPIA/"
( cd "$COPIA" && find . -type f ! -name SHA256SUMS -printf '%P\n' | LC_ALL=C sort | xargs -r -d '\n' sha256sum > SHA256SUMS )
for f in "${!ACAO[@]}"; do
  [[ "${ACAO[$f]}" == NOVO || "${ACAO[$f]}" == SUBSTITUIR ]] || continue
  install -d "$APP/$(dirname "$f")"
  tmp="$(mktemp "$APP/$(dirname "$f")/.instalar.XXXXXX")"
  cp -- "arquivos/$f" "$tmp"; chmod "${MODO_DE[$f]}" "$tmp"; mv -f -- "$tmp" "$APP/$f"
done
falhou=0
while IFS=$'\t' read -r f novo modo; do
  [[ "$(sha256sum < "$APP/$f" | cut -d' ' -f1)" == "$novo" ]] || { echo "não confere após instalar: $f" >&2; falhou=1; }
done < MANIFESTO.tsv
[[ $falhou -eq 0 ]] || morrer "instalação incompleta; desfaça com: $0 --app $APP --estado $ESTADO --desfazer $COPIA"
msg "arquivos instalados em $APP; originais em $COPIA"
msg "para desfazer: $0 --app $APP --estado $ESTADO --desfazer $COPIA"
